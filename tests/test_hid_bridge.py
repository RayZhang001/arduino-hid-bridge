"""Unit tests for HID bridge serial protocol, daemon dispatch, and Typer CLIs."""

from __future__ import annotations

import base64
import unittest
from unittest.mock import patch

from types import SimpleNamespace

from typer.testing import CliRunner
import serial

from cli import hid_bridge, live_console, send_keys
from cli.protocol import (
    MAX_TEXT_CHUNK,
    ProtocolError,
    SerialBridge,
    encode_text_commands,
    ensure_no_local_loopback,
    estimate_http_timeout_s,
    format_combo_command,
    format_creport_command,
    format_media_command,
    format_report_command,
    send_raw_line,
)


class FakeSerial:
    """In-memory serial double simulating Pro Micro UART ACK behavior."""

    def __init__(self, responses: list[bytes] | None = None) -> None:
        self.writes: list[str] = []
        self._responses = list(responses or [])
        self.closed = False
        self.reset_calls = 0

    def reset_input_buffer(self) -> None:
        self.reset_calls += 1

    def write(self, data: bytes) -> int:
        self.writes.append(data.decode("utf-8"))
        return len(data)

    def flush(self) -> None:
        pass

    def readline(self) -> bytes:
        if self._responses:
            return self._responses.pop(0)
        return b""

    def close(self) -> None:
        self.closed = True


class ProtocolTests(unittest.TestCase):
    def test_encode_text_commands_plain_and_chunked(self) -> None:
        self.assertEqual(encode_text_commands(""), [])
        self.assertEqual(encode_text_commands("ipconfig /all"), ["TEXT:ipconfig /all"])

        long_text = "a" * (MAX_TEXT_CHUNK * 2 + 15)
        cmds = encode_text_commands(long_text)
        self.assertEqual(len(cmds), 3)
        self.assertEqual(sum(len(c) - len("TEXT:") for c in cmds), len(long_text))
        self.assertTrue(all(len(c) < 512 for c in cmds))

    def test_encode_text_commands_uses_b64_for_newlines_tabs_or_forced(self) -> None:
        multiline = "echo one\necho two\tthree\r\n"
        cmds = encode_text_commands(multiline)
        self.assertEqual(len(cmds), 1)
        self.assertTrue(cmds[0].startswith("B64:"))
        self.assertNotIn("\n", cmds[0])
        self.assertNotIn("\r", cmds[0])
        decoded = base64.b64decode(cmds[0][4:]).decode("utf-8")
        self.assertEqual(decoded, multiline)

        forced = encode_text_commands("hello", force_b64=True)
        self.assertEqual(forced, ["B64:" + base64.b64encode(b"hello").decode("ascii")])

    def test_send_raw_line_raises_on_timeout_and_mcu_error(self) -> None:
        timeout_ser = FakeSerial([])
        with self.assertRaises(ProtocolError):
            send_raw_line(timeout_ser, "KEY:ENTER", timeout_s=0.05)

        err_ser = FakeSerial([b"ERR:UNKNOWN_KEY\r\n"])
        with self.assertRaises(ProtocolError):
            send_raw_line(err_ser, "KEY:BAD", timeout_s=0.1)

        newline_ser = FakeSerial([b"OK\n"])
        with self.assertRaises(ValueError):
            send_raw_line(newline_ser, "TEXT:line1\nPING")

    def test_serial_bridge_execute_order_and_validation(self) -> None:
        fake_ser = FakeSerial([b"OK\n"] * 7)
        with patch("cli.protocol.serial.Serial", return_value=fake_ser):
            bridge = SerialBridge("COM99")
            responses = bridge.execute(
                {
                    "char_delay_ms": 12,
                    "text": "dir\nwhoami",
                    "enter": True,
                    "keys": ["f4"],
                    "combos": ["CTRL+ALT+DEL"],
                    "delay_ms": 250,
                }
            )
            bridge.close()

        self.assertTrue(fake_ser.closed)
        self.assertEqual(len(responses), 6)
        self.assertEqual(
            [w.rstrip("\n") for w in fake_ser.writes],
            [
                "CHAR_DELAY:12",
                "B64:" + base64.b64encode(b"dir\nwhoami").decode("ascii"),
                "KEY:ENTER",
                "KEY:F4",
                "COMBO:CTRL+ALT+DEL",
                "DELAY:250",
            ],
        )

    def test_format_combo_command_preserves_case(self) -> None:
        self.assertEqual(format_combo_command("CTRL+c"), "COMBO:CTRL+c")
        self.assertEqual(format_combo_command("WIN+r"), "COMBO:WIN+r")
        with self.assertRaises(ValueError):
            format_combo_command("CTRL++c")

    def test_format_report_command_validation(self) -> None:
        self.assertEqual(format_report_command("00"), "REPORT:00")
        self.assertEqual(format_report_command("08:15,04"), "REPORT:08:15,04")
        with self.assertRaises(ValueError):
            format_report_command("0")
        with self.assertRaises(ValueError):
            format_report_command("00:04,05,06,07,08,09,0A")
        with self.assertRaises(ValueError):
            format_report_command("00:80")

    def test_format_media_and_creport_commands(self) -> None:
        self.assertEqual(format_media_command("vol_up"), "MEDIA:VOL_UP")
        self.assertEqual(format_media_command("0x00e2"), "MEDIA:0x00E2")
        self.assertEqual(format_creport_command("00e9"), "CREPORT:00E9")
        self.assertEqual(format_creport_command("0000"), "CREPORT:0000")
        with self.assertRaises(ValueError):
            format_creport_command("0400")
        with self.assertRaises(ValueError):
            format_creport_command("00")

    def test_estimate_http_timeout_scales_with_chunks_and_delays(self) -> None:
        small = estimate_http_timeout_s({"text": "hi"})
        large = estimate_http_timeout_s({"text": "x" * 1000, "delay_ms": 8000, "char_delay_ms": 30})
        self.assertGreaterEqual(small, 15.0)
        self.assertGreater(large, 45.0)


class CliAndDaemonTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = CliRunner()

    def test_help_flags_honor_typer_conventions(self) -> None:
        for app in (send_keys.cli, hid_bridge.cli):
            res_short = self.runner.invoke(app, ["-h"])
            res_long = self.runner.invoke(app, ["--help"])
            self.assertEqual(res_short.exit_code, 0)
            self.assertEqual(res_long.exit_code, 0)
            self.assertNotIn("--install-completion", res_short.output)
            self.assertNotIn("--show-completion", res_short.output)

    def test_send_keys_text_b64_combos_and_delays_via_daemon(self) -> None:
        captured: list[dict] = []

        def fake_post(_url: str, payload: dict) -> dict:
            captured.append(payload)
            return {"ok": True, "responses": ["OK"]}

        encoded = base64.b64encode(b'Write-Host "$env:TEMP"\nexit\n').decode("ascii")
        with (
            patch("cli.send_keys.daemon_is_running", return_value=True),
            patch("cli.send_keys.post_daemon", side_effect=fake_post),
        ):
            res = self.runner.invoke(
                send_keys.cli,
                [
                    "--text-b64",
                    encoded,
                    "--enter",
                    "--key",
                    "F4",
                    "--combo",
                    "ALT+F4",
                    "--char-delay",
                    "8",
                    "--delay-ms",
                    "500",
                ],
            )
        self.assertEqual(res.exit_code, 0, msg=res.output)
        self.assertEqual(
            captured,
            [
                {
                    "char_delay_ms": 8,
                    "text": 'Write-Host "$env:TEMP"\nexit\n',
                    "b64": False,
                    "enter": True,
                    "keys": ["F4"],
                    "combos": ["ALT+F4"],
                    "delay_ms": 500,
                }
            ],
        )

    def test_send_keys_exits_nonzero_on_protocol_error(self) -> None:
        with (
            patch("cli.send_keys.daemon_is_running", return_value=True),
            patch("cli.send_keys.post_daemon", side_effect=ProtocolError("Timed out")),
        ):
            res = self.runner.invoke(send_keys.cli, ["--key", "ENTER"])
        self.assertEqual(res.exit_code, 2)

    def test_daemon_dispatch_logs_formatted_events(self) -> None:
        fake_ser = FakeSerial([b"OK\n", b"OK\n", b"OK\n"])
        with patch("cli.protocol.serial.Serial", return_value=fake_ser):
            bridge = SerialBridge("COM99")
        events = hid_bridge.EventLog()
        req = hid_bridge.CommandRequest(
            char_delay_ms=5,
            text="bootcfg",
            enter=True,
            combo="CTRL+ALT+DEL",
            source="cli",
        )
        # Send enough responses for all 4 commands (CHAR_DELAY, TEXT, ENTER, COMBO)
        fake_ser._responses.append(b"OK\n")
        responses = hid_bridge.dispatch_command(bridge, events, req)
        bridge.close()
        self.assertEqual(responses, ["OK", "OK", "OK", "OK"])
        latest, items = events.since(0)
        self.assertEqual(latest, 1)
        self.assertIn("[CHAR_DELAY:5ms]", items[0]["message"])
        self.assertIn("bootcfg [ENTER]", items[0]["message"])
        self.assertIn("[COMBO:CTRL+ALT+DEL]", items[0]["message"])

    def test_serial_bridge_wraps_port_access_error_cleanly(self) -> None:
        with patch("cli.protocol.serial.Serial", side_effect=serial.SerialException("Access is denied")):
            with self.assertRaises(ProtocolError) as ctx:
                SerialBridge("COM9")
        self.assertIn("COM9", str(ctx.exception))
        self.assertIn("already using it", str(ctx.exception))

        with patch("cli.hid_bridge.SerialBridge", side_effect=ProtocolError("port busy")):
            res = self.runner.invoke(hid_bridge.cli, ["--port", "COM9"])
        self.assertEqual(res.exit_code, 1)

    def test_loopback_guard_blocks_live_when_pro_micro_attached(self) -> None:
        ports = [
            SimpleNamespace(device="COM8", description="USB Serial Device (COM8)", hwid="USB VID:PID=2341:8036"),
            SimpleNamespace(device="COM9", description="USB-SERIAL CH340 (COM9)", hwid="USB VID:PID=1A86:7523"),
        ]
        with patch("cli.protocol.serial.tools.list_ports.comports", return_value=ports):
            with self.assertRaises(ProtocolError) as ctx:
                ensure_no_local_loopback(False, "--live")
            self.assertIn("COM8", str(ctx.exception))
            ensure_no_local_loopback(True, "--live")

            res_bridge = self.runner.invoke(hid_bridge.cli, ["--live"])
            res_live = self.runner.invoke(live_console.cli, [])
        self.assertEqual(res_bridge.exit_code, 2)
        self.assertEqual(res_live.exit_code, 2)

    def test_universal_live_key_state_report_and_fallback(self) -> None:
        # Raw HID report mode covers modifiers, combos, PrtSc, Pause, Menu, repeats, focus loss, Ctrl+]
        raw = live_console.LiveKeyState(supports_report=True)
        self.assertEqual(raw.process(0x5B, 0x5B, True, True, False, True).payload, {"report": "08"})
        self.assertEqual(raw.process(0x52, 0x13, False, True, False, True).payload, {"report": "08:15"})
        # Key repeat does not spam duplicate UART reports
        self.assertIsNone(raw.process(0x52, 0x13, False, True, False, True).payload)
        self.assertEqual(raw.process(0x52, 0x13, False, False, False, True).payload, {"report": "08"})
        self.assertEqual(raw.process(0x5B, 0x5B, True, False, False, True).payload, {"report": "00"})

        # PrintScreen, Pause, Menu all pass universally via HID usage IDs
        self.assertEqual(raw.process(0x2C, 0x37, True, True, False, True).payload, {"report": "00:46"})
        self.assertEqual(raw.process(0x2C, 0x37, True, False, False, True).payload, {"report": "00"})
        self.assertEqual(raw.process(0x13, 0x45, False, True, False, True).payload, {"report": "00:48"})
        self.assertEqual(raw.process(0x13, 0x45, False, False, False, True).payload, {"report": "00"})
        self.assertEqual(raw.process(0x5D, 0x5D, True, True, False, True).payload, {"report": "00:65"})
        self.assertEqual(raw.process(0x5D, 0x5D, True, False, False, True).payload, {"report": "00"})

        # Ctrl+] exits cleanly and clears modifiers
        raw.process(0xA2, 0x1D, False, True, False, True)
        exit_step = raw.process(0xDD, 0x1B, False, True, False, True)
        self.assertTrue(exit_step.exit_requested)
        self.assertEqual(exit_step.payload, {"report": "00"})

        # Legacy fallback mode works identically on existing firmware
        legacy = live_console.LiveKeyState(supports_report=False)
        self.assertEqual(legacy.process(0x5B, 0x5B, True, True, False, True).payload, None)
        self.assertEqual(legacy.process(0x5B, 0x5B, True, False, False, True).payload, {"key": "WIN"})
        self.assertEqual(legacy.process(0x5B, 0x5B, True, True, False, True).payload, None)
        self.assertEqual(
            legacy.process(0x52, 0x13, False, True, False, True).payload, {"combo": "WIN+r"}
        )
        self.assertEqual(legacy.process(0x5B, 0x5B, True, False, False, True).payload, None)
        self.assertEqual(
            legacy.process(0x2C, 0x37, True, True, False, True).payload, {"key": "PRINTSCREEN"}
        )
        self.assertEqual(legacy.process(0xA4, 0x38, False, True, False, True).payload, None)
        self.assertEqual(
            legacy.process(0x73, 0x3E, False, True, False, True).payload, {"combo": "ALT+F4"}
        )
        legacy.process(0xA4, 0x38, False, False, False, True)

        # Injected or unfocused events never leak
        self.assertFalse(legacy.process(0x5B, 0x5B, True, True, True, True).suppress)
        self.assertFalse(raw.process(0x41, 0x1E, False, True, False, False).suppress)

        # Consumer / media keys in raw CREPORT mode
        self.assertEqual(raw.process(0xAF, 0x00, True, True, False, True).payload, {"creport": "00E9"})
        self.assertEqual(raw.process(0xAF, 0x00, True, False, False, True).payload, {"creport": "0000"})
        # Consumer key held across focus loss clears cleanly
        raw.process(0xAE, 0x00, True, True, False, True)
        lost = raw.process(0xAE, 0x00, True, False, False, False)
        self.assertEqual(lost.payload, {"creport": "0000"})


if __name__ == "__main__":
    unittest.main()
