#!/usr/bin/env python3
"""
Interactive live keyboard console that forwards keystrokes to the target PC
via hid-bridge and streams external CLI commands in real time.
"""

import ctypes
import ctypes.wintypes as wt
import json
import logging
import msvcrt
import queue
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from typing import Annotated

import typer
from rich.console import Console
from rich.logging import RichHandler

from cli.protocol import DEFAULT_DAEMON_URL, ProtocolError, ensure_no_local_loopback

logging.basicConfig(
    level=logging.INFO,
    format="%(message)s",
    handlers=[RichHandler(rich_tracebacks=True, show_path=False)],
)
logger = logging.getLogger("hid-live")
console = Console()

cli = typer.Typer(
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="Live interactive keyboard forwarder via hid-bridge.",
)

EXTENDED_KEY_MAP = {
    "H": "UP",
    "P": "DOWN",
    "K": "LEFT",
    "M": "RIGHT",
    "G": "HOME",
    "O": "END",
    "I": "PAGEUP",
    "Q": "PAGEDOWN",
    "R": "INSERT",
    "S": "DELETE",
    ";": "F1",
    "<": "F2",
    "=": "F3",
    ">": "F4",
    "?": "F5",
    "@": "F6",
    "A": "F7",
    "B": "F8",
    "C": "F9",
    "D": "F10",
    "\x85": "F11",
    "\x86": "F12",
}

VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_SNAPSHOT = 0x2C
VK_SHIFT_CODES = frozenset({0x10, 0xA0, 0xA1})
VK_CTRL_CODES = frozenset({0x11, 0xA2, 0xA3})
VK_ALT_CODES = frozenset({0x12, 0xA4, 0xA5})
VK_MODIFIER_CODES = VK_SHIFT_CODES | VK_CTRL_CODES | VK_ALT_CODES

VK_SPECIAL_TOKENS: dict[int, str] = {
    0x08: "BACKSPACE",
    0x09: "TAB",
    0x0D: "ENTER",
    0x13: "PAUSE",
    0x1B: "ESC",
    0x20: "SPACE",
    0x21: "PAGEUP",
    0x22: "PAGEDOWN",
    0x23: "END",
    0x24: "HOME",
    0x25: "LEFT",
    0x26: "UP",
    0x27: "RIGHT",
    0x28: "DOWN",
    0x2C: "PRINTSCREEN",
    0x2D: "INSERT",
    0x2E: "DELETE",
    **{0x70 + i: f"F{i + 1}" for i in range(12)},
}


def vk_to_key_token(vk_code: int) -> str | None:
    """Translate a Windows virtual-key code into a bridge key/combo token."""
    if 0x41 <= vk_code <= 0x5A:
        return chr(vk_code).lower()
    if 0x30 <= vk_code <= 0x39:
        return chr(vk_code)
    return VK_SPECIAL_TOKENS.get(vk_code)


class WinKeyState:
    """Tracks physical Win-key + Win+<key> presses cleanly without blocking hook callbacks."""

    def __init__(self) -> None:
        self.win_down_vk: int | None = None
        self.combo_sent = False
        self.suppressed_combo_vks: set[int] = set()
        self.shift_down = False
        self.ctrl_down = False
        self.alt_down = False

    def reset(self) -> None:
        self.win_down_vk = None
        self.combo_sent = False
        self.suppressed_combo_vks.clear()
        self.shift_down = False
        self.ctrl_down = False
        self.alt_down = False

    def _update_modifiers(self, vk_code: int, is_down: bool) -> bool:
        if vk_code in VK_SHIFT_CODES:
            self.shift_down = is_down
            return True
        if vk_code in VK_CTRL_CODES:
            self.ctrl_down = is_down
            return True
        if vk_code in VK_ALT_CODES:
            self.alt_down = is_down
            return True
        return False

    def _active_modifiers(self) -> list[str]:
        parts: list[str] = []
        if self.ctrl_down:
            parts.append("CTRL")
        if self.alt_down:
            parts.append("ALT")
        if self.shift_down:
            parts.append("SHIFT")
        return parts

    def process(
        self,
        vk_code: int,
        is_down: bool,
        is_injected: bool,
        is_focused: bool,
    ) -> tuple[bool, dict | None]:
        """Return (suppress_locally, payload_to_send)."""
        if is_injected:
            return False, None

        self._update_modifiers(vk_code, is_down)

        if not is_focused:
            self.win_down_vk = None
            self.combo_sent = False
            if not is_down and vk_code in self.suppressed_combo_vks:
                self.suppressed_combo_vks.discard(vk_code)
                return True, None
            return False, None

        if vk_code in (VK_LWIN, VK_RWIN):
            if is_down:
                if self.win_down_vk is None:
                    self.win_down_vk = vk_code
                    self.combo_sent = False
                return True, None
            payload = None
            if self.win_down_vk is not None and not self.combo_sent:
                key_name = "RWIN" if self.win_down_vk == VK_RWIN else "WIN"
                payload = {"key": key_name}
            self.win_down_vk = None
            self.combo_sent = False
            return True, payload

        if not is_down and vk_code in self.suppressed_combo_vks:
            self.suppressed_combo_vks.discard(vk_code)
            return True, None

        if self.win_down_vk is not None and is_down:
            if vk_code in VK_MODIFIER_CODES:
                return False, None
            token = vk_to_key_token(vk_code)
            if token is not None:
                win_mod = "RWIN" if self.win_down_vk == VK_RWIN else "WIN"
                parts = [win_mod, *self._active_modifiers(), token]
                self.combo_sent = True
                self.suppressed_combo_vks.add(vk_code)
                return True, {"combo": "+".join(parts)}
            return True, None

        if vk_code == VK_SNAPSHOT:
            if is_down:
                self.suppressed_combo_vks.add(vk_code)
                mods = self._active_modifiers()
                payload = {"combo": "+".join([*mods, "PRINTSCREEN"])} if mods else {"key": "PRINTSCREEN"}
                return True, payload
            return True, None

        return False, None


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wt.DWORD),
        ("scanCode", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _WinKeyHook:
    """Low-level Windows hook that intercepts physical Win/Win+key while focused."""

    WH_KEYBOARD_LL = 13
    WM_KEYDOWN = 0x0100
    WM_KEYUP = 0x0101
    WM_SYSKEYDOWN = 0x0104
    WM_SYSKEYUP = 0x0105
    WM_QUIT = 0x0012
    LLKHF_INJECTED = 0x10

    def __init__(self, payload_queue: queue.SimpleQueue[dict], allow_injected: bool = False) -> None:
        self._queue = payload_queue
        self._allow_injected = allow_injected
        self._state = WinKeyState()
        self._stop = threading.Event()
        self._hook_tid: int | None = None
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        target_hwnds = {h for h in (user32.GetForegroundWindow(), kernel32.GetConsoleWindow()) if h}
        if not target_hwnds:
            return False

        self._thread = threading.Thread(target=self._run, args=(target_hwnds,), daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.0)
        return self._hook_tid is not None

    def _run(self, target_hwnds: set[int]) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hook_proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)
        user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, hook_proc_type, wt.HINSTANCE, wt.DWORD]
        user32.SetWindowsHookExW.restype = wt.HHOOK

        def _callback(n_code: int, w_param: int, l_param: int) -> int:
            if n_code >= 0:
                kb = ctypes.cast(l_param, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                is_down = w_param in (self.WM_KEYDOWN, self.WM_SYSKEYDOWN)
                is_up = w_param in (self.WM_KEYUP, self.WM_SYSKEYUP)
                if is_down or is_up:
                    injected = False if self._allow_injected else bool(kb.flags & self.LLKHF_INJECTED)
                    focused = user32.GetForegroundWindow() in target_hwnds
                    suppress, payload = self._state.process(int(kb.vkCode), is_down, injected, focused)
                    if payload is not None:
                        self._queue.put(payload)
                    if suppress:
                        return 1
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        cb = hook_proc_type(_callback)
        hook = user32.SetWindowsHookExW(self.WH_KEYBOARD_LL, cb, None, 0)
        if hook:
            self._hook_tid = int(kernel32.GetCurrentThreadId())
        self._ready.set()
        if not hook:
            return

        msg = wt.MSG()
        while not self._stop.is_set() and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        user32.UnhookWindowsHookEx(hook)

    def stop(self) -> None:
        self._stop.set()
        if self._hook_tid is not None:
            ctypes.windll.user32.PostThreadMessageW(self._hook_tid, self.WM_QUIT, 0, 0)
        if self._thread is not None:
            self._thread.join(timeout=1.0)


def post_cmd(base_url: str, payload: dict) -> dict:
    payload = {**payload, "source": "live"}
    req = urllib.request.Request(
        f"{base_url}/cmd",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_daemon(base_url: str) -> dict:
    with urllib.request.urlopen(f"{base_url}/health", timeout=2) as resp:
        return json.loads(resp.read().decode("utf-8"))


def stream_external_events(
    base_url: str, start_seq: int, stop_event: threading.Event, io_lock: threading.Lock
) -> None:
    seq = start_seq
    while not stop_event.is_set():
        try:
            url = f"{base_url}/events?since={seq}&wait=0.5"
            with urllib.request.urlopen(url, timeout=2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for ev in data.get("events", []):
                seq = max(seq, int(ev["seq"]))
                if ev.get("source") != "live":
                    with io_lock:
                        console.print(
                            f"\n[cyan][{ev.get('source', 'CLI').upper()}][/cyan] {ev['message']}"
                        )
        except Exception:
            time.sleep(0.3)


def run_live_key_loop(
    send_fn: Callable[[dict], object],
    io_lock: threading.Lock,
) -> None:
    """Read keystrokes from the local Windows console and forward them via send_fn."""
    payload_queue: queue.SimpleQueue[dict | None] = queue.SimpleQueue()
    hook = _WinKeyHook(payload_queue)
    win_hook_active = hook.start()

    def _hook_worker() -> None:
        while True:
            item = payload_queue.get()
            if item is None:
                break
            try:
                send_fn(item)
                label = item.get("key") or f"COMBO:{item.get('combo')}"
                with io_lock:
                    sys.stdout.write(f"[{label}]")
                    sys.stdout.flush()
            except Exception as exc:
                with io_lock:
                    logger.warning("Failed to send Win key event %s: %s", item, exc)

    worker = threading.Thread(target=_hook_worker, daemon=True)
    worker.start()

    console.print("Live key forwarding active. External commands stream here automatically.")
    win_hint = "/Win/PrtSc" if win_hook_active else ""
    console.print(
        f"Arrows/Enter/Tab/Esc/Backspace{win_hint}/F1-F12/Ctrl+C forwarded. Press [bold]Ctrl+][/bold] to exit.\n"
    )

    try:
        while True:
            ch = msvcrt.getwch()

            if ch == "\x1d":  # Ctrl+]
                with io_lock:
                    console.print("\n[yellow]Exiting live console.[/yellow]")
                break

            if ch in ("\x00", "\xe0"):
                code = msvcrt.getwch()
                key_name = EXTENDED_KEY_MAP.get(code)
                if key_name:
                    send_fn({"key": key_name})
                    with io_lock:
                        sys.stdout.write(f"[{key_name}]")
                        sys.stdout.flush()
                continue

            if ch == "\r":
                send_fn({"key": "ENTER"})
                with io_lock:
                    sys.stdout.write("\n")
                    sys.stdout.flush()
            elif ch == "\t":
                send_fn({"key": "TAB"})
                with io_lock:
                    sys.stdout.write("[TAB]")
                    sys.stdout.flush()
            elif ch == "\x1b":
                send_fn({"key": "ESC"})
                with io_lock:
                    sys.stdout.write("[ESC]")
                    sys.stdout.flush()
            elif ch == "\x08":
                send_fn({"key": "BACKSPACE"})
                with io_lock:
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
            elif ch == "\x03":
                send_fn({"key": "CTRL_C"})
                with io_lock:
                    sys.stdout.write("[CTRL_C]\n")
                    sys.stdout.flush()
            elif ch >= " ":
                send_fn({"text": ch})
                with io_lock:
                    sys.stdout.write(ch)
                    sys.stdout.flush()
    finally:
        hook.stop()
        payload_queue.put(None)
        worker.join(timeout=1.0)


@cli.command()
def live(
    url: Annotated[
        str, typer.Option("--url", help="hid-bridge base URL.")
    ] = DEFAULT_DAEMON_URL,
    allow_loopback: Annotated[
        bool,
        typer.Option(
            "--allow-loopback",
            help="Allow live forwarding even when a Pro Micro USB HID board is plugged into this PC.",
        ),
    ] = False,
) -> None:
    try:
        ensure_no_local_loopback(allow_loopback, "hid-live")
    except ProtocolError as exc:
        logger.error("%s", exc)
        raise typer.Exit(code=2)

    try:
        health = check_daemon(url)
    except Exception as exc:
        logger.error("Cannot reach hid-bridge at %s (%s). Start hid-bridge first.", url, exc)
        raise typer.Exit(code=1)

    console.print(f"[green]Connected[/green] to hid-bridge ({url} -> {health.get('port')}).")

    io_lock = threading.Lock()
    stop_event = threading.Event()
    start_seq = int(health.get("latest_seq", 0))
    t = threading.Thread(
        target=stream_external_events,
        args=(url, start_seq, stop_event, io_lock),
        daemon=True,
    )
    t.start()

    try:
        run_live_key_loop(lambda payload: post_cmd(url, payload), io_lock)
    finally:
        stop_event.set()


if __name__ == "__main__":
    cli()
