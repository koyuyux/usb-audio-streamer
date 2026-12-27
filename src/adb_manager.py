"""Automação e validação do túnel USB usando `adb reverse`."""

from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass
from enum import Enum

logger = logging.getLogger(__name__)


class AdbStatus(str, Enum):
    """Estados possíveis ao configurar o túnel ADB."""

    OK = "ok"
    DISABLED = "disabled"
    NOT_INSTALLED = "not_installed"
    NO_DEVICE = "no_device"
    UNAUTHORIZED = "unauthorized"
    MULTIPLE_DEVICES = "multiple_devices"
    ERROR = "error"


@dataclass(frozen=True)
class AdbDevice:
    """Representa um dispositivo reportado por ``adb devices``."""

    serial: str
    state: str


@dataclass(frozen=True)
class AdbResult:
    """Resultado estruturado de uma operação ADB."""

    status: AdbStatus
    message: str
    serial: str | None = None
    reverse_active: bool = False


def parse_adb_devices_output(output: str) -> list[AdbDevice]:
    """Faz o parse da saída do comando ``adb devices``.

    Ignora cabeçalhos, linhas vazias e mensagens informativas do daemon.
    """
    devices: list[AdbDevice] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            devices.append(AdbDevice(serial=parts[0], state=parts[1]))
    return devices


class AdbManager:
    """Gerencia descoberta de dispositivo Android e encaminhamento ``adb reverse``."""

    def __init__(self, timeout_seconds: float = 10.0) -> None:
        self._timeout = timeout_seconds
        self._adb_path: str | None = shutil.which("adb")
        self._active_serial: str | None = None
        self._active_port: int | None = None

    @property
    def is_available(self) -> bool:
        """Indica se o executável ``adb`` foi encontrado no ``PATH``."""
        return self._adb_path is not None

    @property
    def active_port(self) -> int | None:
        """Porta atualmente encaminhada via ``adb reverse``, se houver."""
        return self._active_port

    def _run(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        if not self._adb_path:
            raise FileNotFoundError("Executável 'adb' não encontrado no PATH.")
        command = [self._adb_path, *args]
        logger.debug("Executando comando ADB: %s", " ".join(command))
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=self._timeout,
            check=False,
        )

    def list_devices(self) -> list[AdbDevice]:
        """Retorna a lista de dispositivos Android detectados pelo ADB."""
        proc = self._run(["devices"])
        if proc.returncode != 0:
            raise RuntimeError(
                f"Falha ao listar dispositivos ADB: {proc.stderr.strip() or proc.stdout.strip()}"
            )
        return parse_adb_devices_output(proc.stdout)

    def setup_reverse(self, port: int, serial: str | None = None) -> AdbResult:
        """Verifica o ADB, seleciona o dispositivo e ativa ``adb reverse``.

        Args:
            port: Porta TCP local a encaminhar (``tcp:<port> tcp:<port>``).
            serial: Serial específico do dispositivo, quando desejado.

        Returns:
            Um :class:`AdbResult` descrevendo o resultado da operação.
        """
        if not self.is_available:
            msg = (
                "ADB não encontrado no PATH. Instale o Android Platform-Tools ou "
                "execute manualmente: adb reverse tcp:{port} tcp:{port}"
            ).format(port=port)
            logger.warning("%s", msg)
            return AdbResult(status=AdbStatus.NOT_INSTALLED, message=msg)

        try:
            devices = self.list_devices()
        except (subprocess.TimeoutExpired, OSError, RuntimeError) as exc:
            msg = f"Erro ao consultar dispositivos ADB: {exc}"
            logger.warning("%s", msg)
            return AdbResult(status=AdbStatus.ERROR, message=msg)

        if not devices:
            msg = (
                "Nenhum celular Android conectado via USB. "
                "Conecte o cabo e ative a Depuração USB."
            )
            logger.warning("%s", msg)
            return AdbResult(status=AdbStatus.NO_DEVICE, message=msg)

        target_serial = self._select_serial(devices, serial)
        if isinstance(target_serial, AdbResult):
            logger.warning("%s", target_serial.message)
            return target_serial

        args = [
            "-s",
            target_serial,
            "reverse",
            f"tcp:{port}",
            f"tcp:{port}",
        ]
        try:
            proc = self._run(args)
        except (subprocess.TimeoutExpired, OSError) as exc:
            msg = f"Falha ao executar adb reverse: {exc}"
            logger.warning("%s", msg)
            return AdbResult(status=AdbStatus.ERROR, message=msg, serial=target_serial)

        if proc.returncode != 0:
            detail = proc.stderr.strip() or proc.stdout.strip() or f"exit={proc.returncode}"
            msg = f"Não foi possível criar o túnel adb reverse ({target_serial}): {detail}"
            logger.warning("%s", msg)
            return AdbResult(status=AdbStatus.ERROR, message=msg, serial=target_serial)

        self._active_serial = target_serial
        self._active_port = port
        msg = (
            f"Túnel USB ativo: adb reverse tcp:{port} tcp:{port} "
            f"(dispositivo {target_serial})."
        )
        logger.info("%s", msg)
        return AdbResult(
            status=AdbStatus.OK,
            message=msg,
            serial=target_serial,
            reverse_active=True,
        )

    def remove_reverse(self) -> None:
        """Remove o encaminhamento ``adb reverse`` criado anteriormente."""
        if not self.is_available or self._active_port is None or not self._active_serial:
            return

        port = self._active_port
        serial = self._active_serial
        self._active_port = None
        self._active_serial = None

        try:
            proc = self._run(["-s", serial, "reverse", "--remove", f"tcp:{port}"])
            if proc.returncode == 0:
                logger.info(
                    "Túnel USB removido: adb reverse --remove tcp:%d (%s).",
                    port,
                    serial,
                )
            else:
                detail = proc.stderr.strip() or proc.stdout.strip()
                logger.debug(
                    "Não foi possível remover adb reverse (dispositivo desconectado?): %s",
                    detail,
                )
        except (subprocess.TimeoutExpired, OSError) as exc:
            logger.debug("Ignorando erro ao limpar adb reverse: %s", exc)

    @staticmethod
    def _select_serial(
        devices: list[AdbDevice],
        requested_serial: str | None,
    ) -> str | AdbResult:
        if requested_serial:
            match = next((d for d in devices if d.serial == requested_serial), None)
            if match is None:
                return AdbResult(
                    status=AdbStatus.NO_DEVICE,
                    message=f"Dispositivo solicitado '{requested_serial}' não está conectado.",
                )
            if match.state == "unauthorized":
                return AdbResult(
                    status=AdbStatus.UNAUTHORIZED,
                    message=(
                        f"Dispositivo '{match.serial}' não autorizado. "
                        "Aceite o aviso de Depuração USB na tela do celular."
                    ),
                    serial=match.serial,
                )
            if match.state != "device":
                return AdbResult(
                    status=AdbStatus.ERROR,
                    message=f"Dispositivo '{match.serial}' está no estado '{match.state}'.",
                    serial=match.serial,
                )
            return match.serial

        ready = [d for d in devices if d.state == "device"]
        if not ready:
            unauthorized = [d for d in devices if d.state == "unauthorized"]
            if unauthorized:
                return AdbResult(
                    status=AdbStatus.UNAUTHORIZED,
                    message=(
                        f"Dispositivo '{unauthorized[0].serial}' não autorizado. "
                        "Aceite o aviso de Depuração USB na tela do celular."
                    ),
                    serial=unauthorized[0].serial,
                )
            states = ", ".join(f"{d.serial}={d.state}" for d in devices)
            return AdbResult(
                status=AdbStatus.ERROR,
                message=f"Nenhum dispositivo ADB pronto ({states}).",
            )

        if len(ready) > 1:
            serials = ", ".join(d.serial for d in ready)
            return AdbResult(
                status=AdbStatus.MULTIPLE_DEVICES,
                message=(
                    f"Múltiplos dispositivos Android conectados ({serials}). "
                    "Use --adb-serial para escolher qual utilizar."
                ),
            )

        return ready[0].serial
