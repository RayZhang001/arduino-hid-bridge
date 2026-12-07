"""Shared serial/UART protocol helpers for the Arduino HID bridge."""

from __future__ import annotations

import base64
import math
import threading
import time
from typing import Any

import serial
import serial.tools.list_ports

BAUD_RATE = 115200
MAX_TEXT_CHUNK = 200
DEFAULT_CHAR_DELAY_MS = 4
MAX_CHAR_DELAY_MS = 500
MAX_DELAY_MS = 10000
DEFAULT_HTTP_PORT = 8766
DEFAULT_DAEMON_URL = f"http://127.0.0.1:{DEFAULT_HTTP_PORT}"


class ProtocolError(RuntimeError):
    """Raised when the MCU times out or returns an error acknowledgement."""


def find_ch340_port() -> str | None:
    """Auto-detect a CH340/CH341 USB-Serial COM port."""
    ports = list(serial.tools.list_ports.comports())
    for p in ports:
        desc = (p.description or "").lower()
        hwid = (p.hwid or "").lower()
        if "ch340" in desc or "ch341" in desc or "1a86:7523" in hwid or "1a86:5523" in hwid:
            return p.device
    if len(ports) == 1:
        return ports[0].device
    return None


LOCAL_HID_VID_PIDS = ("2341:8036", "2341:0036", "1b4f:9205", "1b4f:9206")


def find_local_hid_ports() -> list[str]:
    """Return COM devices matching a local ATmega32U4 USB-HID board (Pro Micro/Leonardo)."""
    matches: list[str] = []
    for p in serial.tools.list_ports.comports():
        hwid = (p.hwid or "").lower()
        desc = (p.description or "").lower()
        if any(vp in hwid for vp in LOCAL_HID_VID_PIDS) or "arduino leonardo" in desc:
            matches.append(p.device)
    return matches


def ensure_no_local_loopback(allow_loopback: bool, mode_label: str = "--live") -> None:
    """Raise ProtocolError when a local Pro Micro would cause an echo loop in live mode."""
    if allow_loopback:
        return
    local_hid = find_local_hid_ports()
    if local_hid:
        raise ProtocolError(
            f"Loopback detected: Pro Micro USB HID ({', '.join(local_hid)}) is plugged into THIS PC. "
            f"Running {mode_label} here echoes typed keys back into this terminal infinitely. "
            "Unplug Pro Micro USB-C from this PC, run 'hid-bridge' without --live, "
            "or pass --allow-loopback if intentional."
        )


def _read_response_line(ser: Any, cmd: str, timeout_s: float) -> str:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        line = ser.readline().decode("utf-8", errors="replace").strip()
        if line:
            return line
    raise ProtocolError(f"Timed out after {timeout_s:.1f}s waiting for MCU response to {cmd!r}")


def send_raw_line(
    ser: Any,
    cmd: str,
    timeout_s: float = 5.0,
    expected_ack: str | None = "OK",
) -> str:
    """Send one newline-terminated command and validate the MCU ACK."""
    if "\n" in cmd or "\r" in cmd:
        raise ValueError(f"UART command must be single-line, got {cmd!r}")
    ser.write((cmd + "\n").encode("utf-8"))
    ser.flush()
    resp = _read_response_line(ser, cmd, timeout_s)
    if expected_ack is not None and resp != expected_ack:
        raise ProtocolError(f"MCU returned {resp!r} for {cmd!r} (expected {expected_ack!r})")
    return resp


def _needs_b64(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if code < 32 or code >= 127:
            return True
    return False


def encode_text_commands(text: str, force_b64: bool = False) -> list[str]:
    """Chunk text safely below the 512-byte MCU line buffer, using B64 when needed."""
    if not text:
        return []
    if force_b64 or _needs_b64(text):
        raw = text.encode("utf-8")
        cmds: list[str] = []
        for i in range(0, len(raw), MAX_TEXT_CHUNK):
            chunk = raw[i : i + MAX_TEXT_CHUNK]
            encoded = base64.b64encode(chunk).decode("ascii")
            cmds.append(f"B64:{encoded}")
        return cmds
    return [f"TEXT:{text[i : i + MAX_TEXT_CHUNK]}" for i in range(0, len(text), MAX_TEXT_CHUNK)]


def chunk_timeout_s(chunk_len: int = MAX_TEXT_CHUNK, char_delay_ms: int = DEFAULT_CHAR_DELAY_MS) -> float:
    """Compute a per-chunk UART timeout accounting for per-character typing delay."""
    typing_s = chunk_len * (max(0, char_delay_ms) / 1000.0)
    return max(10.0, typing_s + 5.0)


def send_text_chunks(
    ser: Any,
    text: str,
    force_b64: bool = False,
    char_delay_ms: int = DEFAULT_CHAR_DELAY_MS,
) -> list[str]:
    """Send text chunks cleanly over serial, verifying OK for every chunk."""
    cmds = encode_text_commands(text, force_b64=force_b64)
    if not cmds:
        return []
    per_chunk_timeout = chunk_timeout_s(MAX_TEXT_CHUNK, char_delay_ms)
    return [send_raw_line(ser, cmd, timeout_s=per_chunk_timeout, expected_ack="OK") for cmd in cmds]


def format_delay_command(delay_ms: int) -> str:
    if not 0 <= delay_ms <= MAX_DELAY_MS:
        raise ValueError(f"delay_ms must be between 0 and {MAX_DELAY_MS}, got {delay_ms}")
    return f"DELAY:{delay_ms}"


def format_char_delay_command(char_delay_ms: int) -> str:
    if not 0 <= char_delay_ms <= MAX_CHAR_DELAY_MS:
        raise ValueError(f"char_delay_ms must be between 0 and {MAX_CHAR_DELAY_MS}, got {char_delay_ms}")
    return f"CHAR_DELAY:{char_delay_ms}"


def format_key_command(key: str) -> str:
    cleaned = key.strip().upper()
    if not cleaned or "\n" in cleaned or "\r" in cleaned:
        raise ValueError(f"Invalid key name: {key!r}")
    return f"KEY:{cleaned}"


def format_combo_command(combo: str) -> str:
    cleaned = combo.strip()
    parts = cleaned.split("+")
    if not cleaned or any(not p for p in parts) or "\n" in cleaned or "\r" in cleaned:
        raise ValueError(f"Invalid combo spec: {combo!r}")
    return f"COMBO:{cleaned}"


def format_report_command(report: str) -> str:
    """Validate and format MM[:K0,K1,...] raw USB HID Boot keyboard report."""
    cleaned = report.strip()
    if not cleaned or "\n" in cleaned or "\r" in cleaned:
        raise ValueError(f"Invalid report spec: {report!r}")
    mod_part, sep, keys_part = cleaned.partition(":")
    if len(mod_part) != 2:
        raise ValueError(f"Invalid report modifier byte: {report!r}")
    int(mod_part, 16)
    if sep and keys_part:
        codes = keys_part.split(",")
        if len(codes) > 6:
            raise ValueError(f"HID Boot report allows at most 6 keys, got {len(codes)}")
        for code in codes:
            if len(code) != 2:
                raise ValueError(f"Invalid HID usage byte {code!r} in {report!r}")
            val = int(code, 16)
            if val > 0x73:
                raise ValueError(f"HID usage 0x{val:02X} out of range (<= 0x73)")
    return f"REPORT:{cleaned.upper()}"


def format_media_command(media: str) -> str:
    cleaned = media.strip()
    if not cleaned or "\n" in cleaned or "\r" in cleaned:
        raise ValueError(f"Invalid media key: {media!r}")
    if cleaned.lower().startswith("0x"):
        return f"MEDIA:0x{cleaned[2:].upper()}"
    return f"MEDIA:{cleaned.upper()}"


def format_creport_command(creport: str) -> str:
    cleaned = creport.strip()
    if len(cleaned) != 4 or "\n" in cleaned or "\r" in cleaned:
        raise ValueError(f"Invalid Consumer HID report hex: {creport!r}")
    val = int(cleaned, 16)
    if val > 0x03FF:
        raise ValueError(f"Consumer HID usage 0x{val:04X} out of range (<= 0x03FF)")
    return f"CREPORT:{cleaned.upper()}"


def estimate_http_timeout_s(payload: dict[str, Any]) -> float:
    """Estimate a safe HTTP timeout for /cmd based on text chunks, keys, and delays."""
    total_s = 10.0
    char_delay_ms = payload.get("char_delay_ms")
    effective_char_ms = DEFAULT_CHAR_DELAY_MS if char_delay_ms is None else max(0, int(char_delay_ms))

    text = payload.get("text")
    if isinstance(text, str) and text:
        chunks = math.ceil(len(text.encode("utf-8")) / MAX_TEXT_CHUNK)
        total_s += chunks * chunk_timeout_s(MAX_TEXT_CHUNK, effective_char_ms)

    delay_ms = payload.get("delay_ms")
    if isinstance(delay_ms, (int, float)) and delay_ms > 0:
        total_s += delay_ms / 1000.0

    key_count = len(payload.get("keys") or []) + (1 if payload.get("key") else 0)
    combo_count = len(payload.get("combos") or []) + (1 if payload.get("combo") else 0)
    media_count = len(payload.get("medias") or []) + (1 if payload.get("media") else 0)
    total_s += 0.5 * (key_count + combo_count + media_count)
    return max(15.0, total_s)


class SerialBridge:
    """Thread-safe wrapper around the CH340E serial port."""

    def __init__(self, port: str, baud: int = BAUD_RATE) -> None:
        self.port = port
        self._lock = threading.Lock()
        try:
            self._ser = serial.Serial(port, baud, timeout=0.5)
        except serial.SerialException as exc:
            raise ProtocolError(
                f"Could not open serial port {port}: {exc} "
                "(is hid-bridge or another serial monitor already using it?)"
            ) from exc
        self._ser.reset_input_buffer()
        self._char_delay_ms = DEFAULT_CHAR_DELAY_MS

    def send_raw(
        self,
        cmd: str,
        timeout_s: float = 5.0,
        expected_ack: str | None = "OK",
    ) -> str:
        with self._lock:
            return send_raw_line(self._ser, cmd, timeout_s=timeout_s, expected_ack=expected_ack)

    def send_text(self, text: str, force_b64: bool = False) -> list[str]:
        with self._lock:
            return send_text_chunks(
                self._ser,
                text,
                force_b64=force_b64,
                char_delay_ms=self._char_delay_ms,
            )

    def set_char_delay_ms(self, char_delay_ms: int) -> str:
        cmd = format_char_delay_command(char_delay_ms)
        resp = self.send_raw(cmd, timeout_s=5.0, expected_ack="OK")
        with self._lock:
            self._char_delay_ms = char_delay_ms
        return resp

    def send_delay_ms(self, delay_ms: int) -> str:
        cmd = format_delay_command(delay_ms)
        return self.send_raw(cmd, timeout_s=max(5.0, delay_ms / 1000.0 + 3.0), expected_ack="OK")

    def execute(self, payload: dict[str, Any]) -> list[str]:
        """Execute a structured command payload synchronously over serial."""
        responses: list[str] = []
        char_delay_ms = payload.get("char_delay_ms")
        if char_delay_ms is not None:
            responses.append(self.set_char_delay_ms(int(char_delay_ms)))

        raw = payload.get("raw")
        if raw is not None:
            timeout_s = 15.0 if str(raw).startswith("DELAY:") else 5.0
            responses.append(self.send_raw(str(raw), timeout_s=timeout_s, expected_ack=None))

        report = payload.get("report")
        if report is not None:
            responses.append(self.send_raw(format_report_command(str(report)), expected_ack="OK"))

        creport = payload.get("creport")
        if creport is not None:
            responses.append(self.send_raw(format_creport_command(str(creport)), expected_ack="OK"))

        text = payload.get("text")
        if text is not None:
            responses.extend(self.send_text(str(text), force_b64=bool(payload.get("b64", False))))
            if payload.get("enter"):
                responses.append(self.send_raw("KEY:ENTER", expected_ack="OK"))

        for key in payload.get("keys") or []:
            responses.append(self.send_raw(format_key_command(str(key)), expected_ack="OK"))

        key = payload.get("key")
        if key:
            responses.append(self.send_raw(format_key_command(str(key)), expected_ack="OK"))

        for combo in payload.get("combos") or []:
            responses.append(self.send_raw(format_combo_command(str(combo)), expected_ack="OK"))

        combo = payload.get("combo")
        if combo:
            responses.append(self.send_raw(format_combo_command(str(combo)), expected_ack="OK"))

        for media in payload.get("medias") or []:
            responses.append(self.send_raw(format_media_command(str(media)), expected_ack="OK"))

        media = payload.get("media")
        if media:
            responses.append(self.send_raw(format_media_command(str(media)), expected_ack="OK"))

        delay_ms = payload.get("delay_ms")
        if delay_ms is not None:
            responses.append(self.send_delay_ms(int(delay_ms)))

        return responses

    def close(self) -> None:
        with self._lock:
            self._ser.close()
