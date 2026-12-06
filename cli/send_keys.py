#!/usr/bin/env python3
"""
Send keyboard commands to the ATmega32U4 Pro Micro HID bridge over CH340E UART.
Automatically routes through hid_daemon.py if running, or opens the COM port directly.
"""

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    print("pyserial is required. Install it with: pip install pyserial", file=sys.stderr)
    sys.exit(1)

BAUD_RATE = 115200
MAX_TEXT_CHUNK = 200
DEFAULT_DAEMON_URL = "http://127.0.0.1:8766"


def find_ch340_port() -> str | None:
    """Auto-detect a CH340/USB-Serial COM port."""
    ports = list(serial.tools.list_ports.comports())
    for p in ports:
        desc = (p.description or "").lower()
        hwid = (p.hwid or "").lower()
        if "ch340" in desc or "ch341" in desc or "1a86:7523" in hwid or "1a86:5523" in hwid:
            return p.device
    if len(ports) == 1:
        return ports[0].device
    return None


def daemon_is_running(daemon_url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{daemon_url}/health", timeout=0.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def post_daemon(daemon_url: str, payload: dict) -> dict:
    payload = {**payload, "source": "agent"}
    req = urllib.request.Request(
        f"{daemon_url}/cmd",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_cmd(ser: serial.Serial, cmd: str, timeout_s: float = 5.0) -> str:
    """Send one newline-terminated command and wait for a single-line response."""
    ser.write((cmd + "\n").encode("utf-8"))
    ser.flush()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        line = ser.readline().decode("utf-8", errors="replace").strip()
        if line:
            return line
    return ""


def send_text(ser: serial.Serial, text: str) -> None:
    """Send text in safe chunks so the 512-byte MCU buffer never overflows."""
    for i in range(0, len(text), MAX_TEXT_CHUNK):
        chunk = text[i : i + MAX_TEXT_CHUNK]
        resp = send_cmd(ser, f"TEXT:{chunk}", timeout_s=10.0)
        if resp and resp != "OK":
            raise RuntimeError(f"MCU returned {resp!r} for TEXT chunk")


def run_via_daemon(args, daemon_url: str) -> int:
    if args.ping:
        res = post_daemon(daemon_url, {"raw": "PING"})
        resp = (res.get("responses") or [""])[0]
        print(resp or "NO_RESPONSE")
        return 0 if resp == "PONG" else 2

    if args.text is not None:
        post_daemon(daemon_url, {"text": args.text, "enter": args.enter})

    if args.key:
        post_daemon(daemon_url, {"keys": args.key})

    if args.file is not None:
        lines = args.file.read_text(encoding="utf-8").splitlines()
        for line in lines:
            post_daemon(daemon_url, {"text": line, "enter": True})
            time.sleep(args.line_delay)

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Send keystrokes to the Pro Micro HID bridge via CH340E serial."
    )
    parser.add_argument("--port", help="COM port (e.g. COM9). Auto-detects CH340 if omitted.")
    parser.add_argument("--daemon-url", default=DEFAULT_DAEMON_URL, help="hid_daemon URL (default: http://127.0.0.1:8766).")
    parser.add_argument("--direct", action="store_true", help="Bypass hid_daemon even if running.")
    parser.add_argument("--list-ports", action="store_true", help="List available serial ports and exit.")
    parser.add_argument("--ping", action="store_true", help="Send PING and expect PONG.")
    parser.add_argument("--text", help="Text string to type.")
    parser.add_argument("--enter", action="store_true", help="Press ENTER after --text.")
    parser.add_argument("--key", action="append", default=[], help="Special key/combo (e.g. ENTER, CTRL_C, TAB).")
    parser.add_argument("--file", type=Path, help="Text/script file to type line by line (presses ENTER per line).")
    parser.add_argument("--line-delay", type=float, default=0.15, help="Seconds to wait between lines in --file mode.")
    args = parser.parse_args()

    if args.list_ports:
        for p in serial.tools.list_ports.comports():
            print(f"{p.device}\t{p.description}\t{p.hwid}")
        return 0

    if not args.direct and daemon_is_running(args.daemon_url):
        return run_via_daemon(args, args.daemon_url)

    port = args.port or find_ch340_port()
    if not port:
        print("Could not auto-detect serial port. Use --list-ports and pass --port COMx.", file=sys.stderr)
        return 1

    with serial.Serial(port, BAUD_RATE, timeout=0.5) as ser:
        ser.reset_input_buffer()

        if args.ping:
            resp = send_cmd(ser, "PING")
            print(resp or "NO_RESPONSE")
            return 0 if resp == "PONG" else 2

        if args.text is not None:
            send_text(ser, args.text)
            if args.enter:
                resp = send_cmd(ser, "KEY:ENTER")
                if resp and resp != "OK":
                    print(resp, file=sys.stderr)
                    return 2

        for key in args.key:
            resp = send_cmd(ser, f"KEY:{key.upper()}")
            if resp and resp != "OK":
                print(resp, file=sys.stderr)
                return 2

        if args.file is not None:
            lines = args.file.read_text(encoding="utf-8").splitlines()
            for line in lines:
                if line:
                    send_text(ser, line)
                resp = send_cmd(ser, "KEY:ENTER")
                if resp and resp != "OK":
                    print(resp, file=sys.stderr)
                    return 2
                time.sleep(args.line_delay)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
