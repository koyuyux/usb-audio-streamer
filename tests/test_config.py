"""Testes unitários para configurações, broadcaster drop-oldest e parser ADB."""

from __future__ import annotations

import array
import asyncio
import unittest

from src.adb_manager import AdbDevice, AdbManager, AdbStatus, parse_adb_devices_output
from src.audio_capture import _downmix_to_stereo
from src.config import AdbConfig, AppConfig, AudioConfig, ServerConfig
from src.server import AudioBroadcaster


class TestConfig(unittest.TestCase):
    """Valida regras e cálculos das dataclasses de configuração."""

    def test_audio_config_defaults(self) -> None:
        cfg = AudioConfig()
        self.assertEqual(cfg.sample_format, "int16")
        self.assertEqual(cfg.bytes_per_sample, 2)
        self.assertEqual(cfg.frame_size(2), 4)
        self.assertEqual(cfg.frames_per_buffer(48000), 720)

    def test_audio_config_float32_calculations(self) -> None:
        cfg = AudioConfig(sample_format="float32", chunk_ms=10, queue_maxsize=6)
        self.assertEqual(cfg.bytes_per_sample, 4)
        self.assertEqual(cfg.frame_size(2), 8)
        self.assertEqual(cfg.frames_per_buffer(44100), 441)

    def test_audio_config_validation_errors(self) -> None:
        with self.assertRaises(ValueError):
            AudioConfig(sample_format="int24")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            AudioConfig(chunk_ms=2)
        with self.assertRaises(ValueError):
            AudioConfig(chunk_ms=150)
        with self.assertRaises(ValueError):
            AudioConfig(queue_maxsize=0)

    def test_server_and_adb_config_validation(self) -> None:
        srv = ServerConfig(host="127.0.0.1", port=9090)
        self.assertEqual(srv.local_url, "http://localhost:9090")

        with self.assertRaises(ValueError):
            ServerConfig(port=0)
        with self.assertRaises(ValueError):
            ServerConfig(port=70000)
        with self.assertRaises(ValueError):
            ServerConfig(host="   ")
        with self.assertRaises(ValueError):
            AdbConfig(timeout_seconds=0)

    def test_app_config_normalizes_log_level(self) -> None:
        app_cfg = AppConfig(log_level="debug")
        self.assertEqual(app_cfg.log_level, "DEBUG")

        with self.assertRaises(ValueError):
            AppConfig(log_level="VERBOSE")


class TestAdbParser(unittest.TestCase):
    """Valida parse e seleção de dispositivos ADB."""

    def test_parse_adb_devices_output(self) -> None:
        raw = (
            "* daemon not running; starting now at tcp:5037\n"
            "* daemon started successfully\n"
            "List of devices attached\n"
            "R58M123456\tdevice\n"
            "emulator-5554\tunauthorized\n"
            "\n"
        )
        devices = parse_adb_devices_output(raw)
        self.assertEqual(
            devices,
            [
                AdbDevice(serial="R58M123456", state="device"),
                AdbDevice(serial="emulator-5554", state="unauthorized"),
            ],
        )

    def test_select_serial_cases(self) -> None:
        # Dispositivo único pronto
        selected = AdbManager._select_serial(
            [AdbDevice("ABC123", "device")],
            None,
        )
        self.assertEqual(selected, "ABC123")

        # Dispositivo não autorizado
        result = AdbManager._select_serial(
            [AdbDevice("ABC123", "unauthorized")],
            None,
        )
        self.assertEqual(result.status, AdbStatus.UNAUTHORIZED)  # type: ignore[union-attr]

        # Múltiplos dispositivos sem especificar serial
        result = AdbManager._select_serial(
            [AdbDevice("A", "device"), AdbDevice("B", "device")],
            None,
        )
        self.assertEqual(result.status, AdbStatus.MULTIPLE_DEVICES)  # type: ignore[union-attr]

        # Múltiplos dispositivos com serial explícito
        selected = AdbManager._select_serial(
            [AdbDevice("A", "device"), AdbDevice("B", "device")],
            "B",
        )
        self.assertEqual(selected, "B")


class TestAudioBroadcaster(unittest.TestCase):
    """Valida estratégia drop-oldest para prevenção de latency drift."""

    def test_drop_oldest_when_queue_is_full(self) -> None:
        async def _run() -> None:
            broadcaster = AudioBroadcaster(queue_maxsize=2)
            key, sub = broadcaster.subscribe("client-1")

            broadcaster.publish(b"pkt-1")
            broadcaster.publish(b"pkt-2")
            broadcaster.publish(b"pkt-3")
            broadcaster.publish(b"pkt-4")

            self.assertEqual(broadcaster.client_count, 1)
            self.assertEqual(broadcaster.total_published, 4)
            self.assertEqual(broadcaster.total_dropped, 2)
            self.assertEqual(sub.dropped_chunks, 2)

            first = sub.queue.get_nowait()
            second = sub.queue.get_nowait()
            self.assertEqual(first, b"pkt-3")
            self.assertEqual(second, b"pkt-4")
            self.assertTrue(sub.queue.empty())

            broadcaster.unsubscribe(key)
            self.assertEqual(broadcaster.client_count, 0)

        asyncio.run(_run())


class TestDownmixToStereo(unittest.TestCase):
    """Valida downmix multicanal (ex.: 7.1 / 8 canais) para estéreo."""

    def test_stereo_passthrough(self) -> None:
        raw = array.array("h", [100, -100, 200, -200]).tobytes()
        self.assertEqual(_downmix_to_stereo(raw, 2, "int16"), raw)

    def test_8ch_int16_downmix_to_stereo(self) -> None:
        # Frame 0: FL=1000, FR=2000, FC=1000, demais canais=0
        samples = [1000, 2000, 1000, 0, 0, 0, 0, 0]
        raw = array.array("h", samples).tobytes()
        out = array.array("h")
        out.frombytes(_downmix_to_stereo(raw, 8, "int16"))
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0], 1000 + int(1000 * 0.7071))
        self.assertEqual(out[1], 2000 + int(1000 * 0.7071))

    def test_8ch_int16_clipping(self) -> None:
        samples = [30000, -30000, 10000, 0, 0, 0, 0, 0]
        raw = array.array("h", samples).tobytes()
        out = array.array("h")
        out.frombytes(_downmix_to_stereo(raw, 8, "int16"))
        self.assertEqual(out[0], 32767)
        self.assertEqual(out[1], -30000 + int(10000 * 0.7071))


if __name__ == "__main__":
    unittest.main()
