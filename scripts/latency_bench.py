"""End-to-end latency benchmark for the ESP8266 + Pro Micro wireless HID bridge.

Measures:
  1. HTTP GET /status RTT          (Wi-Fi + ESP8266 web server, no UART)
  2. HTTP GET /ping RTT            (Wi-Fi + HTTP + UART + Pro Micro round-trip)
  3. TCP :2323 PING -> PONG RTT    (persistent socket, zero HTTP overhead)
  4. True end-to-end HID latency   (optional --hid, Windows only: installs a
     temporary WH_KEYBOARD_LL hook that captures and SWALLOWS the probe key
     only while armed, so no other app or toggle state is affected)

Usage:
  python scripts/latency_bench.py --host 192.168.4.1 -n 20 --hid
  python scripts/latency_bench.py --host 192.168.4.1 -n 30 --hid --transport http
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import socket
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request

VK_SCROLL = 0x91
WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
LLKHF_INJECTED = 0x00000010


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class KeyCaptureSink:
    """Dedicated WH_KEYBOARD_LL sink that captures and swallows one probe VK while armed."""

    def __init__(self, target_vk: int = VK_SCROLL) -> None:
        self.target_vk = target_vk
        self._armed = threading.Event()
        self._captured = threading.Event()
        self._ready = threading.Event()
        self._t0 = 0.0
        self.captured_ms: float | None = None
        self._thread_id: int | None = None
        self._hook = None
        self._proc = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        def callback(nCode: int, wParam: wintypes.WPARAM, lParam: wintypes.LPARAM) -> int:
            if nCode >= 0 and self._armed.is_set():
                kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                # Only capture/swallow hardware (non-SendInput) events for the probe VK.
                if kb.vkCode == self.target_vk and not (kb.flags & LLKHF_INJECTED):
                    if wParam in (WM_KEYDOWN, WM_SYSKEYDOWN) and not self._captured.is_set():
                        self.captured_ms = (time.perf_counter() - self._t0) * 1000.0
                        self._captured.set()
                    if wParam in (WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP):
                        return 1  # Swallow so no other window or toggle state sees it.
            return user32.CallNextHookEx(self._hook, nCode, wParam, lParam)

        self._proc = HOOKPROC(callback)
        self._hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc, None, 0)
        self._ready.set()
        if not self._hook:
            return

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        user32.UnhookWindowsHookEx(self._hook)
        self._hook = None

    def start(self) -> bool:
        self._thread.start()
        self._ready.wait(timeout=2.0)
        return bool(self._hook)

    def arm(self, t0: float) -> None:
        self._t0 = t0
        self.captured_ms = None
        self._captured.clear()
        self._armed.set()

    def wait(self, timeout: float = 1.5) -> float | None:
        self._captured.wait(timeout=timeout)
        return self.captured_ms

    def disarm(self) -> None:
        self._armed.clear()

    def stop(self) -> None:
        self.disarm()
        if self._thread_id is not None:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            self._thread.join(timeout=2.0)


def pct(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * p
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def summarize(label: str, samples_ms: list[float], total: int) -> None:
    ok = len(samples_ms)
    if not ok:
        print(f"{label:26s}  0/{total:2d} OK")
        return
    s = sorted(samples_ms)
    print(
        f"{label:26s} {ok:2d}/{total:2d} OK | "
        f"min={s[0]:6.1f}  p50={pct(s, 0.50):6.1f}  "
        f"p95={pct(s, 0.95):6.1f}  max={s[-1]:6.1f}  "
        f"mean={statistics.fmean(s):6.1f} ms"
    )


def http_get(url: str, timeout: float = 3.0) -> tuple[int, str, float]:
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace").strip()
            return r.status, body, (time.perf_counter() - t0) * 1000.0
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace").strip()
        return e.code, body, (time.perf_counter() - t0) * 1000.0


def http_post_cmd(host: str, port: int, cmd: str, timeout: float = 3.0) -> tuple[int, str, float]:
    req = urllib.request.Request(
        f"http://{host}:{port}/cmd",
        data=cmd.encode("utf-8"),
        headers={"Content-Type": "text/plain"},
        method="POST",
    )
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace").strip()
            return r.status, body, (time.perf_counter() - t0) * 1000.0
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace").strip()
        return e.code, body, (time.perf_counter() - t0) * 1000.0


def tcp_readline(sock: socket.socket, timeout: float = 1.5) -> bytes:
    deadline = time.perf_counter() + timeout
    buf = b""
    while time.perf_counter() < deadline:
        try:
            chunk = sock.recv(256)
            if chunk:
                buf += chunk
                if b"\n" in buf:
                    return buf
        except socket.timeout:
            continue
    return buf


def run_hid_bench(
    host: str,
    http_port: int,
    tcp_port: int,
    n: int,
    transport: str,
    settle_s: float = 0.08,
) -> None:
    if sys.platform != "win32":
        print("Skipping --hid: WH_KEYBOARD_LL capture sink is Windows-only.")
        return

    sink = KeyCaptureSink(target_vk=VK_SCROLL)
    if not sink.start():
        print("Failed to install WH_KEYBOARD_LL capture sink.")
        return

    sock: socket.socket | None = None
    if transport == "tcp":
        sock = socket.socket()
        sock.settimeout(0.05)
        sock.connect((host, tcp_port))

    hid_ms: list[float] = []
    ack_ms: list[float] = []
    hid_failures = 0
    ack_failures = 0

    try:
        for _ in range(n):
            t0 = time.perf_counter()
            sink.arm(t0)

            if transport == "tcp":
                assert sock is not None
                sock.sendall(b"KEY:SCROLLLOCK\n")
                raw = tcp_readline(sock, timeout=1.5)
                t_ack = (time.perf_counter() - t0) * 1000.0
                ok_ack = raw.strip() == b"OK"
            else:
                code, body, t_ack = http_post_cmd(host, http_port, "KEY:SCROLLLOCK", timeout=3.0)
                ok_ack = code == 200 and body == "OK"

            cap = sink.wait(timeout=max(0.1, 1.5 - (time.perf_counter() - t0)))
            # Keep armed briefly so the trailing KEYUP is also swallowed.
            time.sleep(0.03)
            sink.disarm()

            if ok_ack:
                ack_ms.append(t_ack)
            else:
                ack_failures += 1

            if cap is not None:
                hid_ms.append(cap)
            else:
                hid_failures += 1

            time.sleep(settle_s)
    finally:
        sink.stop()
        if sock is not None:
            sock.close()

    tag = transport.upper()
    summarize(f"HID {tag} -> hook (swallow)", hid_ms, n)
    summarize(f"HID {tag} -> MCU OK ACK", ack_ms, n)
    if hid_failures or ack_failures:
        print(f"  failures: hid={hid_failures}, ack={ack_failures}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Benchmark ESP8266 + Pro Micro HID bridge latency.")
    ap.add_argument("--host", default="192.168.4.1", help="ESP8266 IP/hostname")
    ap.add_argument("--http-port", type=int, default=80, help="HTTP port (default 80)")
    ap.add_argument("--tcp-port", type=int, default=2323, help="Raw TCP bridge port (default 2323)")
    ap.add_argument("-n", type=int, default=20, help="Samples per test (default 20)")
    ap.add_argument("--hid", action="store_true", help="Also measure real USB HID ScrollLock toggle latency (Windows)")
    ap.add_argument("--transport", choices=("tcp", "http", "both"), default="both", help="Transport for --hid test")
    args = ap.parse_args()

    print(f"Target: {args.host} (HTTP :{args.http_port}, TCP :{args.tcp_port}, n={args.n})\n")

    # 1. HTTP /status
    status_ms: list[float] = []
    for _ in range(args.n):
        code, _, ms = http_get(f"http://{args.host}:{args.http_port}/status")
        if code == 200:
            status_ms.append(ms)
    summarize("HTTP GET /status", status_ms, args.n)

    # 2. HTTP /ping
    http_ping_ms: list[float] = []
    for _ in range(args.n):
        code, body, ms = http_get(f"http://{args.host}:{args.http_port}/ping")
        if code == 200 and body == "PONG":
            http_ping_ms.append(ms)
    summarize("HTTP GET /ping -> PONG", http_ping_ms, args.n)

    # 3. TCP :2323 PING -> PONG
    tcp_ping_ms: list[float] = []
    sock = socket.socket()
    sock.settimeout(0.05)
    try:
        sock.connect((args.host, args.tcp_port))
        for _ in range(args.n):
            t0 = time.perf_counter()
            sock.sendall(b"PING\n")
            raw = tcp_readline(sock, timeout=1.5)
            ms = (time.perf_counter() - t0) * 1000.0
            if raw.strip() == b"PONG":
                tcp_ping_ms.append(ms)
    finally:
        sock.close()
    summarize("TCP :2323 PING -> PONG", tcp_ping_ms, args.n)

    # 4. Optional true end-to-end HID latency
    if args.hid:
        print()
        modes = ("tcp", "http") if args.transport == "both" else (args.transport,)
        for mode in modes:
            run_hid_bench(args.host, args.http_port, args.tcp_port, args.n, mode)


if __name__ == "__main__":
    main()
