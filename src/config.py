"""Configurações da aplicação PC-to-Phone USB Audio Streamer."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

SampleFormat = Literal["int16", "float32"]

SUPPORTED_SAMPLE_FORMATS: tuple[SampleFormat, ...] = ("int16", "float32")


@dataclass(frozen=True)
class AudioConfig:
    """Parâmetros de captura e bufferização de áudio PCM.

    Attributes:
        device_query: Índice numérico ou trecho do nome do dispositivo loopback.
            Se ``None``, utiliza o dispositivo padrão de saída do Windows.
        sample_format: Formato de amostra PCM (``"int16"`` ou ``"float32"``).
        chunk_ms: Duração alvo de cada bloco capturado em milissegundos (10 a 20 ms recomendado).
        queue_maxsize: Número máximo de blocos mantidos na fila assíncrona por cliente
            antes do descarte dos pacotes mais antigos (*drop oldest*).
    """

    device_query: str | None = None
    sample_format: SampleFormat = "int16"
    chunk_ms: int = 15
    queue_maxsize: int = 8

    def __post_init__(self) -> None:
        if self.sample_format not in SUPPORTED_SAMPLE_FORMATS:
            raise ValueError(
                f"Formato de amostra inválido: {self.sample_format!r}. "
                f"Use um de: {', '.join(SUPPORTED_SAMPLE_FORMATS)}."
            )
        if not 5 <= self.chunk_ms <= 100:
            raise ValueError(
                f"chunk_ms deve estar entre 5 e 100 ms (recebido: {self.chunk_ms})."
            )
        if self.queue_maxsize < 1:
            raise ValueError(
                f"queue_maxsize deve ser >= 1 (recebido: {self.queue_maxsize})."
            )

    @property
    def bytes_per_sample(self) -> int:
        """Retorna o tamanho em bytes de uma única amostra."""
        return 2 if self.sample_format == "int16" else 4

    def frames_per_buffer(self, sample_rate: int) -> int:
        """Calcula o número de frames por bloco para uma dada taxa de amostragem."""
        if sample_rate <= 0:
            raise ValueError(f"sample_rate deve ser > 0 (recebido: {sample_rate}).")
        return max(64, int(round(sample_rate * (self.chunk_ms / 1000.0))))

    def frame_size(self, channels: int) -> int:
        """Retorna o tamanho em bytes de um frame completo (todos os canais)."""
        if channels < 1:
            raise ValueError(f"channels deve ser >= 1 (recebido: {channels}).")
        return channels * self.bytes_per_sample


@dataclass(frozen=True)
class ServerConfig:
    """Configurações de rede do servidor HTTP/WebSocket."""

    host: str = "127.0.0.1"
    port: int = 8080

    def __post_init__(self) -> None:
        if not self.host.strip():
            raise ValueError("host não pode ser vazio.")
        if not 1 <= self.port <= 65535:
            raise ValueError(
                f"port deve estar entre 1 e 65535 (recebido: {self.port})."
            )

    @property
    def local_url(self) -> str:
        """Retorna a URL HTTP local para acesso no smartphone."""
        return f"http://localhost:{self.port}"


@dataclass(frozen=True)
class AdbConfig:
    """Configurações da automação de túnel USB via ADB."""

    enabled: bool = True
    serial: str | None = None
    timeout_seconds: float = 10.0

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError(
                f"timeout_seconds deve ser > 0 (recebido: {self.timeout_seconds})."
            )


@dataclass(frozen=True)
class AppConfig:
    """Configuração raiz agregando os módulos da aplicação."""

    audio: AudioConfig = field(default_factory=AudioConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    adb: AdbConfig = field(default_factory=AdbConfig)
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        valid_levels = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        normalized = self.log_level.upper()
        if normalized not in valid_levels:
            raise ValueError(
                f"log_level inválido: {self.log_level!r}. "
                f"Use um de: {', '.join(sorted(valid_levels))}."
            )
        object.__setattr__(self, "log_level", normalized)
