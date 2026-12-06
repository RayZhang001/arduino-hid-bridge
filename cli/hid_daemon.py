#!/usr/bin/env python3
"""
Local HTTP daemon that holds the CH340E serial port open so interactive
sessions (live_console.py) and CLI calls (send_keys.py) can run concurrently
without COM port conflicts, streaming external commands via /events.
"""

import argparse
import json
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import serial
import serial.tools.list_ports

BAUD_RATE = 115200
MAX_TEXT_CHUNK = 200
DEFAULT_PORT = 8766


def find_ch340_port() -> str | None:
    ports = list(serial.tools.list_ports.comports())
    for p in ports:
        desc = (p.description or "").lower()
        hwid = (p.hwid or "").lower()
        if "ch340" in desc or "ch341" in desc or "1a86:7523" in hwid or "1a86:5523" in hwid:
            return p.device
    if len(ports) == 1:
        return ports[0].device
    return None


class EventLog:
    """Thread-safe ring buffer of recent keystroke events."""

    def __init__(self, maxlen: int = 500) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._events: deque[dict] = deque(maxlen=maxlen)
        self._seq = 0

    @property
    def latest_seq(self) -> int:
        with self._lock:
            return self._seq

    def append(self, source: str, message: str) -> None:
        with self._cond:
            self._seq += 1
            self._events.append({"seq": self._seq, "source": source, "message": message})
            self._cond.notify_all()

    def since(self, seq: int, wait_s: float = 0.0) -> tuple[int, list[dict]]:
        with self._cond:
            if wait_s > 0 and self._seq <= seq:
                self._cond.wait(timeout=wait_s)
            items = [e for e in self._events if e["seq"] > seq]
            return self._seq, items


class SerialBridge:
    """Thread-safe wrapper around the CH340E serial port."""

    def __init__(self, port: str, baud: int = BAUD_RATE) -> None:
        self.port = port
        self._lock = threading.Lock()
        self._ser = serial.Serial(port, baud, timeout=0.5)
        self._ser.reset_input_buffer()

    def send_raw(self, cmd: str, timeout_s: float = 5.0) -> str:
        with self._lock:
            self._ser.write((cmd + "\n").encode("utf-8"))
            self._ser.flush()
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                line = self._ser.readline().decode("utf-8", errors="replace").strip()
                if line:
                    return line
            return ""

    def send_text(self, text: str) -> list[str]:
        responses = []
        for i in range(0, len(text), MAX_TEXT_CHUNK):
            chunk = text[i : i + MAX_TEXT_CHUNK]
            resp = self.send_raw(f"TEXT:{chunk}", timeout_s=10.0)
            responses.append(resp)
            if resp and resp != "OK":
                raise RuntimeError(f"MCU returned {resp!r} for TEXT chunk")
        return responses

    def close(self) -> None:
        with self._lock:
            self._ser.close()


def format_event_message(data: dict) -> str:
    parts: list[str] = []
    if "raw" in data:
        parts.append(str(data["raw"]))
    if "text" in data and data["text"] is not None:
        text_part = str(data["text"])
        if data.get("enter"):
            text_part += " [ENTER]"
        parts.append(text_part)
    for key in data.get("keys", []):
        parts.append(f"[{str(key).upper()}]")
    if "key" in data and data["key"]:
        parts.append(f"[{str(data['key']).upper()}]")
    return " ".join(parts)


def make_handler(bridge: SerialBridge, events: EventLog):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            return

        def _send_json(self, code: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._send_json(200, {"ok": True, "port": bridge.port, "latest_seq": events.latest_seq})
                return
            if parsed.path == "/events":
                qs = parse_qs(parsed.query)
                since = int(qs.get("since", ["0"])[0])
                wait_s = min(5.0, max(0.0, float(qs.get("wait", ["0.5"])[0])))
                latest, items = events.since(since, wait_s=wait_s)
                self._send_json(200, {"ok": True, "latest_seq": latest, "events": items})
                return
            self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:
            if self.path != "/cmd":
                self._send_json(404, {"ok": False, "error": "Not found"})
                return

            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": f"Invalid JSON: {exc}"})
                return

            source = str(data.get("source") or "agent")
            try:
                responses: list[str] = []
                if "raw" in data:
                    responses.append(bridge.send_raw(str(data["raw"])))
                if "text" in data and data["text"] is not None:
                    responses.extend(bridge.send_text(str(data["text"])))
                    if data.get("enter"):
                        responses.append(bridge.send_raw("KEY:ENTER"))
                for key in data.get("keys", []):
                    responses.append(bridge.send_raw(f"KEY:{str(key).upper()}"))
                if "key" in data and data["key"]:
                    responses.append(bridge.send_raw(f"KEY:{str(data['key']).upper()}"))

                msg = format_event_message(data)
                if msg:
                    events.append(source, msg)
                    if source != "live":
                        print(f"[{source.upper()}] {msg}", flush=True)

                self._send_json(200, {"ok": True, "responses": responses})
            except Exception as exc:
                self._send_json(500, {"ok": False, "error": str(exc)})

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description="Shared serial daemon for Pro Micro HID bridge.")
    parser.add_argument("--port", help="COM port (auto-detects CH340 if omitted).")
    parser.add_argument("--http-port", type=int, default=DEFAULT_PORT, help=f"HTTP port (default: {DEFAULT_PORT}).")
    args = parser.parse_args()

    com_port = args.port or find_ch340_port()
    if not com_port:
        print("Could not auto-detect CH340 COM port. Pass --port COMx.", file=sys.stderr)
        return 1

    bridge = SerialBridge(com_port)
    events = EventLog()
    server = ThreadingHTTPServer(("127.0.0.1", args.http_port), make_handler(bridge, events))
    print(f"HID daemon listening on http://127.0.0.1:{args.http_port} -> {com_port} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        bridge.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
