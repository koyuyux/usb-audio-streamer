"""Servidor HTTP/WebSocket assíncrono para streaming PCM em tempo real."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from src.adb_manager import AdbManager, AdbResult, AdbStatus
from src.audio_capture import AudioCapture, AudioStreamMetadata
from src.config import AppConfig

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@dataclass
class ClientSubscription:
    """Estado de fila individual de um cliente WebSocket conectado."""

    client_id: str
    queue: asyncio.Queue[bytes]
    dropped_chunks: int = 0
    sent_chunks: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


class AudioBroadcaster:
    """Distribui blocos PCM para múltiplos clientes usando filas com *drop oldest*.

    Cada cliente possui uma ``asyncio.Queue`` com ``maxsize`` limitado. Caso a fila
    encha (ex.: oscilação momentânea de leitura no celular), o pacote mais antigo é
    descartado antes de inserir o novo, evitando acúmulo progressivo de latência.
    """

    def __init__(self, queue_maxsize: int) -> None:
        if queue_maxsize < 1:
            raise ValueError("queue_maxsize deve ser >= 1.")
        self._queue_maxsize = queue_maxsize
        self._clients: dict[int, ClientSubscription] = {}
        self._total_dropped = 0
        self._total_published = 0

    @property
    def client_count(self) -> int:
        """Quantidade atual de clientes WebSocket conectados."""
        return len(self._clients)

    @property
    def total_dropped(self) -> int:
        """Total acumulado de chunks descartados por pressão de fila."""
        return self._total_dropped

    @property
    def total_published(self) -> int:
        """Total acumulado de chunks recebidos da captura."""
        return self._total_published

    def subscribe(self, client_id: str) -> tuple[int, ClientSubscription]:
        """Registra um novo cliente e retorna sua chave e assinatura."""
        subscription = ClientSubscription(
            client_id=client_id,
            queue=asyncio.Queue(maxsize=self._queue_maxsize),
        )
        key = id(subscription)
        self._clients[key] = subscription
        logger.info("Cliente conectado: %s (ativos: %d)", client_id, len(self._clients))
        return key, subscription

    def unsubscribe(self, key: int) -> None:
        """Remove a assinatura de um cliente desconectado."""
        subscription = self._clients.pop(key, None)
        if subscription is not None:
            logger.info(
                "Cliente desconectado: %s (enviados=%d, descartados=%d, ativos=%d)",
                subscription.client_id,
                subscription.sent_chunks,
                subscription.dropped_chunks,
                len(self._clients),
            )

    def publish(self, chunk: bytes) -> None:
        """Publica um chunk binário PCM nas filas dos clientes sem bloquear.

        Deve ser chamado a partir da thread do *event loop* (ex.: via
        ``loop.call_soon_threadsafe``).
        """
        self._total_published += 1
        if not self._clients:
            return

        for subscription in tuple(self._clients.values()):
            queue = subscription.queue
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                else:
                    subscription.dropped_chunks += 1
                    self._total_dropped += 1
            try:
                queue.put_nowait(chunk)
            except asyncio.QueueFull:
                subscription.dropped_chunks += 1
                self._total_dropped += 1

    def stats(self) -> dict[str, Any]:
        """Retorna métricas resumidas do broadcaster."""
        return {
            "active_clients": len(self._clients),
            "queue_maxsize": self._queue_maxsize,
            "total_published_chunks": self._total_published,
            "total_dropped_chunks": self._total_dropped,
        }


def create_app(
    config: AppConfig,
    audio_capture: AudioCapture | None = None,
    adb_manager: AdbManager | None = None,
) -> FastAPI:
    """Cria e configura a aplicação FastAPI com ciclo de vida completo."""
    broadcaster = AudioBroadcaster(queue_maxsize=config.audio.queue_maxsize)
    capture = audio_capture or AudioCapture(config.audio)
    adb = adb_manager or AdbManager(timeout_seconds=config.adb.timeout_seconds)

    stream_metadata: dict[str, AudioStreamMetadata | None] = {"current": None}
    adb_status: dict[str, AdbResult] = {
        "current": AdbResult(
            status=AdbStatus.DISABLED,
            message="Automação ADB desativada via configuração.",
        )
    }

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()

        if config.adb.enabled:
            adb_status["current"] = await asyncio.to_thread(
                adb.setup_reverse,
                config.server.port,
                config.adb.serial,
            )
        else:
            logger.info("Automação ADB desativada (--no-adb).")

        metadata = capture.start(loop=loop, on_chunk=broadcaster.publish)
        stream_metadata["current"] = metadata

        logger.info(
            "Servidor pronto em %s | WebSocket: ws://localhost:%d/ws/audio",
            config.server.local_url,
            config.server.port,
        )

        try:
            yield
        finally:
            logger.info("Encerrando recursos do servidor...")
            capture.stop()
            if config.adb.enabled:
                await asyncio.to_thread(adb.remove_reverse)
            logger.info("Encerramento concluído com sucesso.")

    app = FastAPI(
        title="PC-to-Phone USB Audio Streamer",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.config = config
    app.state.broadcaster = broadcaster
    app.state.audio_capture = capture
    app.state.adb_manager = adb

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=FileResponse)
    async def serve_index() -> FileResponse:
        """Entrega a interface web responsiva do cliente."""
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/status", response_class=JSONResponse)
    async def api_status() -> JSONResponse:
        """Retorna estado atual da captura, ADB e clientes conectados."""
        meta = stream_metadata["current"]
        adb_result = adb_status["current"]
        return JSONResponse(
            {
                "status": "running" if capture.is_running else "stopped",
                "audio": meta.to_handshake_payload() if meta else None,
                "adb": {
                    "status": adb_result.status.value,
                    "message": adb_result.message,
                    "serial": adb_result.serial,
                    "reverse_active": adb_result.reverse_active,
                },
                "broadcaster": broadcaster.stats(),
            }
        )

    @app.websocket("/ws/audio")
    async def websocket_audio(websocket: WebSocket) -> None:
        """Endpoint WebSocket que envia handshake JSON seguido de PCM binário."""
        await websocket.accept()
        client = websocket.client
        client_id = f"{client.host}:{client.port}" if client else "unknown"

        meta = stream_metadata["current"]
        if meta is None:
            await websocket.close(code=1011, reason="Audio capture unavailable")
            return

        sub_key, subscription = broadcaster.subscribe(client_id)

        async def _send_loop() -> None:
            await websocket.send_json(meta.to_handshake_payload())
            while True:
                chunk = await subscription.queue.get()
                await websocket.send_bytes(chunk)
                subscription.sent_chunks += 1

        async def _receive_loop() -> None:
            while True:
                message = await websocket.receive_text()
                if message == "ping":
                    await websocket.send_json({"type": "pong"})

        send_task = asyncio.create_task(_send_loop(), name=f"ws-send-{client_id}")
        recv_task = asyncio.create_task(_receive_loop(), name=f"ws-recv-{client_id}")

        try:
            done, pending = await asyncio.wait(
                {send_task, recv_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

            for task in done:
                exc = task.exception()
                if exc is not None and not isinstance(
                    exc, (WebSocketDisconnect, asyncio.CancelledError, RuntimeError)
                ):
                    logger.debug("Conexão WebSocket %s encerrada com erro: %s", client_id, exc)
        except (WebSocketDisconnect, asyncio.CancelledError):
            logger.debug("Cliente WebSocket %s desconectou.", client_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Erro inesperado na sessão WebSocket %s: %s", client_id, exc)
        finally:
            for task in (send_task, recv_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(send_task, recv_task, return_exceptions=True)
            broadcaster.unsubscribe(sub_key)

    return app
