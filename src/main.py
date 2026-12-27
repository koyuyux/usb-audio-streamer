"""Ponto de entrada CLI do PC-to-Phone USB Audio Streamer."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence

import uvicorn

from src.audio_capture import list_loopback_devices
from src.config import (
    SUPPORTED_SAMPLE_FORMATS,
    AdbConfig,
    AppConfig,
    AudioConfig,
    SampleFormat,
    ServerConfig,
)
from src.server import create_app

logger = logging.getLogger(__name__)


def configure_logging(level: str) -> None:
    """Configura logging estruturado para toda a aplicação."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def build_parser() -> argparse.ArgumentParser:
    """Constrói o parser de argumentos de linha de comando."""
    parser = argparse.ArgumentParser(
        prog="usb-audio-streamer",
        description=(
            "Transmite o áudio do sistema Windows (WASAPI Loopback) para um smartphone "
            "Android via cabo USB (adb reverse + WebSocket + Web Audio API)."
        ),
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Endereço de bind do servidor (padrão: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Porta HTTP/WebSocket do servidor (padrão: 8080).",
    )
    parser.add_argument(
        "--device",
        default=None,
        help="Índice numérico ou trecho do nome do dispositivo WASAPI Loopback.",
    )
    parser.add_argument(
        "--list-devices",
        action="store_true",
        help="Lista os dispositivos WASAPI Loopback disponíveis e encerra.",
    )
    parser.add_argument(
        "--format",
        dest="sample_format",
        choices=SUPPORTED_SAMPLE_FORMATS,
        default="int16",
        help="Formato PCM enviado via WebSocket (padrão: int16).",
    )
    parser.add_argument(
        "--chunk-ms",
        type=int,
        default=15,
        help="Tamanho de cada bloco de captura em ms, de 5 a 100 (padrão: 15).",
    )
    parser.add_argument(
        "--queue-size",
        type=int,
        default=8,
        help="Tamanho máximo da fila por cliente antes de drop-oldest (padrão: 8).",
    )
    parser.add_argument(
        "--no-adb",
        action="store_true",
        help="Desativa a execução automática do túnel `adb reverse`.",
    )
    parser.add_argument(
        "--adb-serial",
        default=None,
        help="Serial do dispositivo Android caso haja mais de um conectado.",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
        help="Nível de verbosidade dos logs (padrão: INFO).",
    )
    return parser


def _print_loopback_devices() -> int:
    """Exibe os dispositivos WASAPI Loopback detectados no log."""
    try:
        devices = list_loopback_devices()
    except RuntimeError as exc:
        logger.error("%s", exc)
        return 1

    if not devices:
        logger.warning("Nenhum dispositivo WASAPI Loopback encontrado.")
        return 0

    logger.info("Dispositivos WASAPI Loopback disponíveis (%d):", len(devices))
    for dev in devices:
        marker = " [PADRÃO]" if dev.is_default else ""
        logger.info(
            "  [%d] %s | %d Hz | %d ch%s",
            dev.index,
            dev.name,
            dev.sample_rate,
            dev.channels,
            marker,
        )
    return 0


def build_config(args: argparse.Namespace) -> AppConfig:
    """Converte argumentos de CLI em :class:`AppConfig` validada."""
    sample_format: SampleFormat = args.sample_format
    return AppConfig(
        audio=AudioConfig(
            device_query=args.device,
            sample_format=sample_format,
            chunk_ms=args.chunk_ms,
            queue_maxsize=args.queue_size,
        ),
        server=ServerConfig(
            host=args.host,
            port=args.port,
        ),
        adb=AdbConfig(
            enabled=not args.no_adb,
            serial=args.adb_serial,
        ),
        log_level=args.log_level,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Executa a CLI e inicia o servidor uvicorn."""
    parser = build_parser()
    args = parser.parse_args(argv)
    configure_logging(args.log_level)

    if args.list_devices:
        return _print_loopback_devices()

    try:
        config = build_config(args)
    except ValueError as exc:
        logger.error("Configuração inválida: %s", exc)
        return 2

    app = create_app(config)
    uv_config = uvicorn.Config(
        app=app,
        host=config.server.host,
        port=config.server.port,
        log_level=config.log_level.lower(),
        ws_ping_interval=20.0,
        ws_ping_timeout=20.0,
    )
    server = uvicorn.Server(uv_config)

    try:
        server.run()
    except KeyboardInterrupt:
        logger.info("Interrupção recebida (SIGINT). Encerrando...")
    except Exception as exc:  # noqa: BLE001
        logger.error("Erro fatal ao executar servidor: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
