"""Captura de áudio do sistema Windows via WASAPI Loopback (PyAudioWPatch)."""

from __future__ import annotations

import asyncio
import array
import logging
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from src.config import AudioConfig, SampleFormat

logger = logging.getLogger(__name__)

ChunkCallback = Callable[[bytes], None]


@dataclass(frozen=True)
class AudioDeviceInfo:
    """Metadados essenciais de um dispositivo WASAPI Loopback."""

    index: int
    name: str
    sample_rate: int
    channels: int
    is_default: bool = False


@dataclass(frozen=True)
class AudioStreamMetadata:
    """Metadados enviados ao cliente no handshake inicial do WebSocket."""

    sample_rate: int
    channels: int
    sample_format: SampleFormat
    chunk_ms: int
    chunk_frames: int
    device_name: str
    device_index: int

    def to_handshake_payload(self) -> dict[str, Any]:
        """Serializa os metadados no formato JSON esperado pelo cliente Web."""
        return {
            "type": "handshake",
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "sample_format": self.sample_format,
            "chunk_ms": self.chunk_ms,
            "chunk_frames": self.chunk_frames,
            "device_name": self.device_name,
        }


def _import_pyaudio() -> Any:
    """Importa ``pyaudiowpatch`` sob demanda com mensagem clara em caso de erro."""
    try:
        import pyaudiowpatch as pyaudio  # type: ignore[import-not-found]
    except ImportError as exc:
        if sys.platform != "win32":
            raise RuntimeError(
                "A captura WASAPI Loopback requer Windows e o pacote PyAudioWPatch."
            ) from exc
        raise RuntimeError(
            "PyAudioWPatch não está instalado. Execute: pip install -r requirements.txt"
        ) from exc
    return pyaudio


def _downmix_to_stereo(
    in_data: bytes,
    capture_channels: int,
    sample_format: SampleFormat,
) -> bytes:
    """Reduz áudio multicanal (ex.: 5.1 / 7.1) para estéreo interleaved (FL/FR).

    Usa fatiamento strided de ``array.array`` (executado em C) e buffer
    pré-alocado para reduzir latência e jitter no callback de alta prioridade.
    """
    if capture_channels <= 2:
        return in_data

    is_int16 = sample_format == "int16"
    typecode = "h" if is_int16 else "f"
    src = array.array(typecode)
    src.frombytes(in_data)
    if len(src) < capture_channels:
        return b""

    fl = src[0::capture_channels]
    fr = src[1::capture_channels]
    frame_count = len(fl)

    if capture_channels < 3:
        dst = array.array(typecode, [0]) * (frame_count * 2)
        dst[0::2] = fl
        dst[1::2] = fr
        return dst.tobytes()

    fc = src[2::capture_channels]
    out: list[int] | list[float]
    if is_int16:
        out_i = [0] * (frame_count * 2)
        idx = 0
        for left, right, center in zip(fl, fr, fc):
            ct = int(center * 0.7071)
            lv = left + ct
            rv = right + ct
            out_i[idx] = -32768 if lv < -32768 else (32767 if lv > 32767 else lv)
            out_i[idx + 1] = -32768 if rv < -32768 else (32767 if rv > 32767 else rv)
            idx += 2
        out = out_i
    else:
        out_f = [0.0] * (frame_count * 2)
        idx = 0
        for left, right, center in zip(fl, fr, fc):
            ct = center * 0.7071
            lv = left + ct
            rv = right + ct
            out_f[idx] = -1.0 if lv < -1.0 else (1.0 if lv > 1.0 else lv)
            out_f[idx + 1] = -1.0 if rv < -1.0 else (1.0 if rv > 1.0 else rv)
            idx += 2
        out = out_f

    return array.array(typecode, out).tobytes()


def _sample_format_to_pa_constant(pyaudio_mod: Any, sample_format: SampleFormat) -> int:
    if sample_format == "int16":
        return int(pyaudio_mod.paInt16)
    if sample_format == "float32":
        return int(pyaudio_mod.paFloat32)
    raise ValueError(f"Formato de amostra não suportado: {sample_format!r}")


def _find_default_loopback(pa: Any, loopback_devices: list[dict[str, Any]]) -> dict[str, Any]:
    """Localiza o dispositivo loopback correspondente à saída padrão WASAPI."""
    try:
        default_loopback = pa.get_default_wasapi_loopback()
        if default_loopback:
            return dict(default_loopback)
    except Exception as exc:  # noqa: BLE001
        logger.debug("get_default_wasapi_loopback() indisponível: %s", exc)

    try:
        pyaudio_mod = _import_pyaudio()
        wasapi_info = pa.get_host_api_info_by_type(pyaudio_mod.paWASAPI)
        default_speakers = pa.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
        default_name = str(default_speakers.get("name", ""))
        for dev in loopback_devices:
            if default_name and default_name in str(dev.get("name", "")):
                return dev
    except Exception as exc:  # noqa: BLE001
        logger.debug("Fallback por nome da saída padrão falhou: %s", exc)

    if loopback_devices:
        return loopback_devices[0]
    raise RuntimeError("Nenhum dispositivo WASAPI Loopback encontrado neste sistema.")


def _raw_loopback_devices(pa: Any) -> list[dict[str, Any]]:
    return [dict(dev) for dev in pa.get_loopback_device_info_generator()]


def list_loopback_devices() -> list[AudioDeviceInfo]:
    """Lista todos os dispositivos WASAPI Loopback disponíveis no Windows."""
    pyaudio_mod = _import_pyaudio()
    pa = pyaudio_mod.PyAudio()
    try:
        raw_devices = _raw_loopback_devices(pa)
        if not raw_devices:
            return []
        default_dev = _find_default_loopback(pa, raw_devices)
        default_index = int(default_dev["index"])
        return [
            AudioDeviceInfo(
                index=int(dev["index"]),
                name=str(dev["name"]),
                sample_rate=int(round(float(dev["defaultSampleRate"]))),
                channels=max(1, min(2, int(dev["maxInputChannels"]))),
                is_default=(int(dev["index"]) == default_index),
            )
            for dev in raw_devices
        ]
    finally:
        pa.terminate()


def resolve_loopback_device(
    pa: Any,
    device_query: str | None = None,
) -> dict[str, Any]:
    """Seleciona o dispositivo loopback por índice, trecho de nome ou padrão."""
    raw_devices = _raw_loopback_devices(pa)
    if not raw_devices:
        raise RuntimeError(
            "Nenhum dispositivo WASAPI Loopback disponível. "
            "Verifique se há uma saída de áudio ativa no Windows."
        )

    if device_query is None or not device_query.strip():
        return _find_default_loopback(pa, raw_devices)

    query = device_query.strip()
    if query.isdigit():
        target_index = int(query)
        for dev in raw_devices:
            if int(dev["index"]) == target_index:
                return dev
        raise ValueError(
            f"Dispositivo loopback com índice {target_index} não encontrado. "
            "Use --list-devices para ver os índices disponíveis."
        )

    query_lower = query.lower()
    matches = [dev for dev in raw_devices if query_lower in str(dev["name"]).lower()]
    if not matches:
        raise ValueError(
            f"Nenhum dispositivo loopback corresponde a {query!r}. "
            "Use --list-devices para ver os nomes disponíveis."
        )
    if len(matches) > 1:
        logger.warning(
            "Múltiplos dispositivos correspondem a %r; usando o primeiro: %s",
            query,
            matches[0]["name"],
        )
    return matches[0]


class AudioCapture:
    """Abstração thread-safe de captura WASAPI Loopback integrada ao ``asyncio``.

    O callback do PortAudio roda em uma thread nativa de alta prioridade e
    publica cada bloco PCM no *event loop* usando ``loop.call_soon_threadsafe()``,
    sem nunca bloquear a thread de áudio.
    """

    def __init__(self, config: AudioConfig) -> None:
        self._config = config
        self._lock = threading.Lock()
        self._pa: Any | None = None
        self._stream: Any | None = None
        self._metadata: AudioStreamMetadata | None = None
        self._running = False
        self._callback_errors = 0

    @property
    def is_running(self) -> bool:
        """Indica se a captura está ativa."""
        return self._running

    @property
    def metadata(self) -> AudioStreamMetadata:
        """Retorna os metadados da stream ativa."""
        if self._metadata is None:
            raise RuntimeError("A captura de áudio ainda não foi iniciada.")
        return self._metadata

    def start(
        self,
        loop: asyncio.AbstractEventLoop,
        on_chunk: ChunkCallback,
    ) -> AudioStreamMetadata:
        """Inicia a captura WASAPI Loopback em modo callback não-bloqueante.

        Args:
            loop: Event loop ``asyncio`` que receberá os blocos de áudio.
            on_chunk: Função leve executada *dentro* do event loop para cada chunk.

        Returns:
            Metadados da stream efetivamente aberta.
        """
        with self._lock:
            if self._running:
                return self.metadata

            pyaudio_mod = _import_pyaudio()
            pa = pyaudio_mod.PyAudio()
            try:
                device = resolve_loopback_device(pa, self._config.device_query)
                sample_rate = int(round(float(device["defaultSampleRate"])))
                capture_channels = max(1, int(device["maxInputChannels"]))
                output_channels = 2 if capture_channels > 2 else capture_channels
                chunk_frames = self._config.frames_per_buffer(sample_rate)
                pa_format = _sample_format_to_pa_constant(
                    pyaudio_mod, self._config.sample_format
                )

                metadata = AudioStreamMetadata(
                    sample_rate=sample_rate,
                    channels=output_channels,
                    sample_format=self._config.sample_format,
                    chunk_ms=self._config.chunk_ms,
                    chunk_frames=chunk_frames,
                    device_name=str(device["name"]),
                    device_index=int(device["index"]),
                )

                pa_continue = int(pyaudio_mod.paContinue)
                needs_downmix = capture_channels > 2
                sample_format = self._config.sample_format

                def _stream_callback(
                    in_data: bytes | None,
                    frame_count: int,  # noqa: ARG001
                    time_info: dict[str, float],  # noqa: ARG001
                    status_flags: int,
                ) -> tuple[None, int]:
                    if status_flags:
                        self._callback_errors += 1
                    if in_data and not loop.is_closed():
                        payload = (
                            _downmix_to_stereo(in_data, capture_channels, sample_format)
                            if needs_downmix
                            else in_data
                        )
                        if payload:
                            loop.call_soon_threadsafe(on_chunk, payload)
                    return (None, pa_continue)

                stream = pa.open(
                    format=pa_format,
                    channels=capture_channels,
                    rate=sample_rate,
                    frames_per_buffer=chunk_frames,
                    input=True,
                    input_device_index=metadata.device_index,
                    stream_callback=_stream_callback,
                    start=True,
                )

                self._pa = pa
                self._stream = stream
                self._metadata = metadata
                self._running = True

                if needs_downmix:
                    logger.info(
                        "Downmix multicanal ativo: %d ch -> %d ch (estéreo).",
                        capture_channels,
                        output_channels,
                    )
                logger.info(
                    "Captura WASAPI Loopback iniciada: '%s' | %d Hz | %d ch | %s | %d frames (%d ms)",
                    metadata.device_name,
                    metadata.sample_rate,
                    metadata.channels,
                    metadata.sample_format,
                    metadata.chunk_frames,
                    metadata.chunk_ms,
                )
                return metadata
            except Exception:
                pa.terminate()
                raise

    def stop(self) -> None:
        """Encerra a stream de áudio e libera os recursos do PortAudio."""
        with self._lock:
            stream = self._stream
            pa = self._pa
            self._stream = None
            self._pa = None
            self._running = False

        if stream is not None:
            try:
                if stream.is_active():
                    stream.stop_stream()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Erro ao parar stream de áudio: %s", exc)
            try:
                stream.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Erro ao fechar stream de áudio: %s", exc)

        if pa is not None:
            try:
                pa.terminate()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Erro ao encerrar instância PyAudio: %s", exc)

        if stream is not None or pa is not None:
            logger.info(
                "Captura de áudio encerrada (avisos de status do callback: %d).",
                self._callback_errors,
            )

    def __enter__(self) -> AudioCapture:
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()
