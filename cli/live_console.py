#!/usr/bin/env python3
"""
Interactive live keyboard console that forwards keystrokes to the target PC
via hid-bridge and streams external CLI commands in real time.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import logging
import queue
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

import typer
from rich.console import Console
from rich.logging import RichHandler

from cli.protocol import (
    DEFAULT_DAEMON_URL,
    ProtocolError,
    SerialBridge,
    ensure_no_local_loopback,
    resolve_tcp_target,
)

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

# HID Boot keyboard modifier bits (left 0x01..0x08, right 0x10..0x80).
VK_MODIFIER_BITS: dict[int, int] = {
    0xA2: 0x01,  # LCTRL
    0xA0: 0x02,  # LSHIFT
    0xA4: 0x04,  # LALT
    0x5B: 0x08,  # LWIN
    0xA3: 0x10,  # RCTRL
    0xA1: 0x20,  # RSHIFT
    0xA5: 0x40,  # RALT
    0x5C: 0x80,  # RWIN
    0x11: 0x01,  # Generic CTRL fallback
    0x10: 0x02,  # Generic SHIFT fallback
    0x12: 0x04,  # Generic ALT fallback
}

# Unambiguous Windows VK codes checked before Set-1 scan codes.
VK_OVERRIDE_TO_HID: dict[int, int] = {
    0x2C: 0x46,  # VK_SNAPSHOT (PrintScreen)
    0x13: 0x48,  # VK_PAUSE
    0x90: 0x53,  # VK_NUMLOCK
    0x91: 0x47,  # VK_SCROLL
    0x14: 0x39,  # VK_CAPITAL
    0x5D: 0x65,  # VK_APPS (Menu)
    **{0x7C + i: 0x68 + i for i in range(12)},  # F13..F24
}

# Windows multimedia / browser / app VKs -> (HID Usage Page 0x0C usage ID, media name).
VK_CONSUMER_KEYS: dict[int, tuple[int, str]] = {
    0xAD: (0x00E2, "MUTE"),
    0xAE: (0x00EA, "VOL_DOWN"),
    0xAF: (0x00E9, "VOL_UP"),
    0xB0: (0x00B5, "NEXT"),
    0xB1: (0x00B6, "PREV"),
    0xB2: (0x00B7, "STOP"),
    0xB3: (0x00CD, "PLAY_PAUSE"),
    0xA6: (0x0224, "BROWSER_BACK"),
    0xA7: (0x0225, "BROWSER_FORWARD"),
    0xA8: (0x0227, "BROWSER_REFRESH"),
    0xAA: (0x0221, "BROWSER_SEARCH"),
    0xAC: (0x0223, "BROWSER_HOME"),
    0xB4: (0x018A, "MAIL"),
    0xB7: (0x0192, "CALC"),
}

# PS/2 Set-1 (scan_code, extended_flag) -> USB HID Keyboard Usage ID (0x04..0x65).
SCANCODE_TO_HID: dict[tuple[int, bool], int] = {
    (0x01, False): 0x29,  # ESC
    (0x02, False): 0x1E,  # 1
    (0x03, False): 0x1F,  # 2
    (0x04, False): 0x20,  # 3
    (0x05, False): 0x21,  # 4
    (0x06, False): 0x22,  # 5
    (0x07, False): 0x23,  # 6
    (0x08, False): 0x24,  # 7
    (0x09, False): 0x25,  # 8
    (0x0A, False): 0x26,  # 9
    (0x0B, False): 0x27,  # 0
    (0x0C, False): 0x2D,  # -
    (0x0D, False): 0x2E,  # =
    (0x0E, False): 0x2A,  # Backspace
    (0x0F, False): 0x2B,  # Tab
    (0x10, False): 0x14,  # Q
    (0x11, False): 0x1A,  # W
    (0x12, False): 0x08,  # E
    (0x13, False): 0x15,  # R
    (0x14, False): 0x17,  # T
    (0x15, False): 0x1C,  # Y
    (0x16, False): 0x18,  # U
    (0x17, False): 0x0C,  # I
    (0x18, False): 0x12,  # O
    (0x19, False): 0x13,  # P
    (0x1A, False): 0x2F,  # [
    (0x1B, False): 0x30,  # ]
    (0x1C, False): 0x28,  # Enter
    (0x1C, True): 0x58,   # KP Enter
    (0x1E, False): 0x04,  # A
    (0x1F, False): 0x16,  # S
    (0x20, False): 0x07,  # D
    (0x21, False): 0x09,  # F
    (0x22, False): 0x0A,  # G
    (0x23, False): 0x0B,  # H
    (0x24, False): 0x0D,  # J
    (0x25, False): 0x0E,  # K
    (0x26, False): 0x0F,  # L
    (0x27, False): 0x33,  # ;
    (0x28, False): 0x34,  # '
    (0x29, False): 0x35,  # `
    (0x2B, False): 0x31,  # \
    (0x2C, False): 0x1D,  # Z
    (0x2D, False): 0x1B,  # X
    (0x2E, False): 0x06,  # C
    (0x2F, False): 0x19,  # V
    (0x30, False): 0x05,  # B
    (0x31, False): 0x11,  # N
    (0x32, False): 0x10,  # M
    (0x33, False): 0x36,  # ,
    (0x34, False): 0x37,  # .
    (0x35, False): 0x38,  # /
    (0x35, True): 0x54,   # KP /
    (0x37, False): 0x55,  # KP *
    (0x37, True): 0x46,   # PrintScreen
    (0x39, False): 0x2C,  # Space
    (0x3A, False): 0x39,  # CapsLock
    (0x3B, False): 0x3A,  # F1
    (0x3C, False): 0x3B,  # F2
    (0x3D, False): 0x3C,  # F3
    (0x3E, False): 0x3D,  # F4
    (0x3F, False): 0x3E,  # F5
    (0x40, False): 0x3F,  # F6
    (0x41, False): 0x40,  # F7
    (0x42, False): 0x41,  # F8
    (0x43, False): 0x42,  # F9
    (0x44, False): 0x43,  # F10
    (0x46, False): 0x47,  # ScrollLock
    (0x47, False): 0x5F,  # KP 7
    (0x48, False): 0x60,  # KP 8
    (0x49, False): 0x61,  # KP 9
    (0x4A, False): 0x56,  # KP -
    (0x4B, False): 0x5C,  # KP 4
    (0x4C, False): 0x5D,  # KP 5
    (0x4D, False): 0x5E,  # KP 6
    (0x4E, False): 0x57,  # KP +
    (0x4F, False): 0x59,  # KP 1
    (0x50, False): 0x5A,  # KP 2
    (0x51, False): 0x5B,  # KP 3
    (0x52, False): 0x62,  # KP 0
    (0x53, False): 0x63,  # KP .
    (0x47, True): 0x4A,   # Home
    (0x48, True): 0x52,   # Up
    (0x49, True): 0x4B,   # PageUp
    (0x4B, True): 0x50,   # Left
    (0x4D, True): 0x4F,   # Right
    (0x4F, True): 0x4D,   # End
    (0x50, True): 0x51,   # Down
    (0x51, True): 0x4E,   # PageDown
    (0x52, True): 0x49,   # Insert
    (0x53, True): 0x4C,   # Delete
    (0x56, False): 0x64,  # ISO Backslash
    (0x57, False): 0x44,  # F11
    (0x58, False): 0x45,  # F12
    (0x5D, True): 0x65,   # Menu
}

VK_FALLBACK_TO_HID: dict[int, int] = {
    **{0x41 + i: 0x04 + i for i in range(26)},  # A..Z
    0x30: 0x27,
    **{0x31 + i: 0x1E + i for i in range(9)},   # 1..9
    0x08: 0x2A,  # Backspace
    0x09: 0x2B,  # Tab
    0x0D: 0x28,  # Return
    0x1B: 0x29,  # Escape
    0x20: 0x2C,  # Space
    0x21: 0x4B,  # PageUp
    0x22: 0x4E,  # PageDown
    0x23: 0x4D,  # End
    0x24: 0x4A,  # Home
    0x25: 0x50,  # Left
    0x26: 0x52,  # Up
    0x27: 0x4F,  # Right
    0x28: 0x51,  # Down
    0x2D: 0x49,  # Insert
    0x2E: 0x4C,  # Delete
    0xDB: 0x2F,  # [
    0xDC: 0x31,  # \
    0xDD: 0x30,  # ]
    **{0x70 + i: 0x3A + i for i in range(12)},  # F1..F12
}

# Used for human-readable live echo labels and legacy-firmware fallback.
HID_TO_ASCII: dict[int, tuple[str, str]] = {
    **{0x04 + i: (chr(ord("a") + i), chr(ord("A") + i)) for i in range(26)},
    0x1E: ("1", "!"),
    0x1F: ("2", "@"),
    0x20: ("3", "#"),
    0x21: ("4", "$"),
    0x22: ("5", "%"),
    0x23: ("6", "^"),
    0x24: ("7", "&"),
    0x25: ("8", "*"),
    0x26: ("9", "("),
    0x27: ("0", ")"),
    0x2C: (" ", " "),
    0x2D: ("-", "_"),
    0x2E: ("=", "+"),
    0x2F: ("[", "{"),
    0x30: ("]", "}"),
    0x31: ("\\", "|"),
    0x33: (";", ":"),
    0x34: ("'", '"'),
    0x35: ("`", "~"),
    0x36: (",", "<"),
    0x37: (".", ">"),
    0x38: ("/", "?"),
}

HID_TO_KEY_NAME: dict[int, str] = {
    0x28: "ENTER",
    0x29: "ESC",
    0x2A: "BACKSPACE",
    0x2B: "TAB",
    0x39: "CAPSLOCK",
    0x46: "PRINTSCREEN",
    0x47: "SCROLLLOCK",
    0x48: "PAUSE",
    0x49: "INSERT",
    0x4A: "HOME",
    0x4B: "PAGEUP",
    0x4C: "DELETE",
    0x4D: "END",
    0x4E: "PAGEDOWN",
    0x4F: "RIGHT",
    0x50: "LEFT",
    0x51: "DOWN",
    0x52: "UP",
    0x53: "NUMLOCK",
    0x65: "MENU",
    **{0x3A + i: f"F{i + 1}" for i in range(12)},
}

SHIFT_MASK = 0x02 | 0x20
CTRL_MASK = 0x01 | 0x10
ALT_MASK = 0x04 | 0x40
WIN_MASK = 0x08 | 0x80


def key_to_hid_usage(vk_code: int, scan_code: int, extended: bool) -> int | None:
    """Resolve a Windows (vkCode, scanCode, extended) triple to a USB HID usage ID."""
    if vk_code in VK_OVERRIDE_TO_HID:
        return VK_OVERRIDE_TO_HID[vk_code]
    hid = SCANCODE_TO_HID.get((scan_code, extended))
    if hid is not None:
        return hid
    return VK_FALLBACK_TO_HID.get(vk_code)


@dataclass
class LiveStep:
    suppress: bool
    payload: dict | None = None
    label: str = ""
    exit_requested: bool = False


class LiveKeyState:
    """Universal keyboard state tracker producing raw HID reports or legacy commands."""

    def __init__(self, supports_report: bool = True, supports_creport: bool = True) -> None:
        self.supports_report = supports_report
        self.supports_creport = supports_creport
        self.mod_mask = 0
        self.active_usages: list[int] = []
        self.active_consumer_usage: int = 0
        self._combo_fired_mods = False

    def format_report(self) -> str:
        mod_hex = f"{self.mod_mask:02X}"
        if not self.active_usages:
            return mod_hex
        keys_hex = ",".join(f"{u:02X}" for u in self.active_usages[:6])
        return f"{mod_hex}:{keys_hex}"

    def release_all(self) -> dict | None:
        had_kbd = bool(self.mod_mask or self.active_usages)
        had_consumer = self.active_consumer_usage != 0
        self.mod_mask = 0
        self.active_usages.clear()
        self.active_consumer_usage = 0
        self._combo_fired_mods = False
        payload: dict[str, str] = {}
        if had_kbd and self.supports_report:
            payload["report"] = "00"
        if had_consumer and self.supports_creport:
            payload["creport"] = "0000"
        return payload or None

    def _modifier_names(self) -> list[str]:
        parts: list[str] = []
        if self.mod_mask & CTRL_MASK:
            parts.append("CTRL")
        if self.mod_mask & ALT_MASK:
            parts.append("ALT")
        if self.mod_mask & WIN_MASK:
            parts.append("RWIN" if (self.mod_mask & 0x80) and not (self.mod_mask & 0x08) else "WIN")
        if self.mod_mask & SHIFT_MASK:
            parts.append("SHIFT")
        return parts

    def _display_label(self, hid_usage: int) -> str:
        mods = self._modifier_names()
        non_shift_mods = [m for m in mods if m != "SHIFT"]
        if non_shift_mods:
            token = HID_TO_KEY_NAME.get(hid_usage) or HID_TO_ASCII.get(hid_usage, ("", ""))[0]
            if token == " ":
                token = "SPACE"
            return f"[{'+'.join([*mods, token or f'0x{hid_usage:02X}'])}]"
        if hid_usage in HID_TO_ASCII:
            ch = HID_TO_ASCII[hid_usage][1 if (self.mod_mask & SHIFT_MASK) else 0]
            return ch
        if hid_usage == 0x28:
            return "\n"
        if hid_usage == 0x2A:
            return "\b \b"
        name = HID_TO_KEY_NAME.get(hid_usage, f"HID:0x{hid_usage:02X}")
        return f"[{'SHIFT+' if (self.mod_mask & SHIFT_MASK) else ''}{name}]"

    def _legacy_payload(self, hid_usage: int) -> dict | None:
        mods = self._modifier_names()
        non_shift = bool(self.mod_mask & (CTRL_MASK | ALT_MASK | WIN_MASK))
        shift_held = bool(self.mod_mask & SHIFT_MASK)
        if non_shift:
            token = HID_TO_KEY_NAME.get(hid_usage) or HID_TO_ASCII.get(hid_usage, ("", ""))[0]
            if token == " ":
                token = "SPACE"
            if token:
                self._combo_fired_mods = True
                return {"combo": "+".join([*mods, token])}
            return None
        if hid_usage in HID_TO_ASCII:
            return {"text": HID_TO_ASCII[hid_usage][1 if shift_held else 0]}
        name = HID_TO_KEY_NAME.get(hid_usage)
        if name:
            return {"combo": f"SHIFT+{name}"} if shift_held else {"key": name}
        return None

    def process(
        self,
        vk_code: int,
        scan_code: int,
        extended: bool,
        is_down: bool,
        is_injected: bool,
        is_focused: bool,
    ) -> LiveStep:
        """Process a raw Windows LL keyboard event into a universal bridge step."""
        if is_injected:
            return LiveStep(suppress=False)

        if not is_focused:
            rel = self.release_all()
            return LiveStep(suppress=False, payload=rel)

        mod_bit = VK_MODIFIER_BITS.get(vk_code)
        if mod_bit is not None:
            prev_mask = self.mod_mask
            if is_down:
                self.mod_mask |= mod_bit
                if prev_mask == 0:
                    self._combo_fired_mods = False
            else:
                self.mod_mask &= ~mod_bit

            if self.supports_report:
                if self.mod_mask == prev_mask:
                    return LiveStep(suppress=True)
                return LiveStep(suppress=True, payload={"report": self.format_report()})

            if not is_down and (mod_bit & WIN_MASK) and not self._combo_fired_mods:
                key_name = "RWIN" if mod_bit == 0x80 else "WIN"
                return LiveStep(suppress=True, payload={"key": key_name}, label=f"[{key_name}]")
            return LiveStep(suppress=True)

        consumer = VK_CONSUMER_KEYS.get(vk_code)
        if consumer is not None:
            usage, media_name = consumer
            if not self.supports_creport:
                return LiveStep(suppress=False)
            if self.supports_report:
                if is_down:
                    if self.active_consumer_usage == usage:
                        return LiveStep(suppress=True)
                    self.active_consumer_usage = usage
                    return LiveStep(
                        suppress=True,
                        payload={"creport": f"{usage:04X}"},
                        label=f"[{media_name}]",
                    )
                if self.active_consumer_usage:
                    self.active_consumer_usage = 0
                    return LiveStep(suppress=True, payload={"creport": "0000"})
                return LiveStep(suppress=True)
            if is_down:
                return LiveStep(suppress=True, payload={"media": media_name}, label=f"[{media_name}]")
            return LiveStep(suppress=True)

        hid_usage = key_to_hid_usage(vk_code, scan_code, extended)
        if hid_usage is None:
            return LiveStep(suppress=True)

        # Ctrl+] exits live forwarding cleanly without forwarding ']' to the target.
        if is_down and hid_usage == 0x30 and (self.mod_mask & CTRL_MASK) and not (
            self.mod_mask & (ALT_MASK | WIN_MASK)
        ):
            rel = self.release_all()
            return LiveStep(suppress=True, payload=rel, exit_requested=True)

        if self.supports_report:
            if is_down:
                if hid_usage in self.active_usages:
                    return LiveStep(suppress=True)
                self.active_usages.append(hid_usage)
                return LiveStep(
                    suppress=True,
                    payload={"report": self.format_report()},
                    label=self._display_label(hid_usage),
                )
            if hid_usage in self.active_usages:
                self.active_usages.remove(hid_usage)
                return LiveStep(suppress=True, payload={"report": self.format_report()})
            return LiveStep(suppress=True)

        if not is_down:
            return LiveStep(suppress=True)
        payload = self._legacy_payload(hid_usage)
        return LiveStep(
            suppress=True,
            payload=payload,
            label=self._display_label(hid_usage) if payload else "",
        )


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wt.DWORD),
        ("scanCode", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _UniversalKeyboardHook:
    """Low-level Windows hook that forwards all physical keys while focused."""

    WH_KEYBOARD_LL = 13
    WM_KEYDOWN = 0x0100
    WM_KEYUP = 0x0101
    WM_SYSKEYDOWN = 0x0104
    WM_SYSKEYUP = 0x0105
    WM_QUIT = 0x0012
    LLKHF_EXTENDED = 0x01
    LLKHF_INJECTED = 0x10

    def __init__(
        self,
        event_queue: queue.SimpleQueue[LiveStep | None],
        supports_report: bool = True,
        supports_creport: bool = True,
        allow_injected: bool = False,
    ) -> None:
        self._queue = event_queue
        self._state = LiveKeyState(supports_report=supports_report, supports_creport=supports_creport)
        self._allow_injected = allow_injected
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._hook_tid: int | None = None
        self._target_hwnds: set[int] = set()
        self._thread: threading.Thread | None = None

    @property
    def target_hwnds(self) -> set[int]:
        return self._target_hwnds

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._target_hwnds = {
            h for h in (user32.GetForegroundWindow(), kernel32.GetConsoleWindow()) if h
        }
        if not self._target_hwnds:
            return False

        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.0)
        return self._hook_tid is not None

    def is_focused(self) -> bool:
        if sys.platform != "win32" or not self._target_hwnds:
            return False
        return ctypes.windll.user32.GetForegroundWindow() in self._target_hwnds

    def release_if_unfocused(self) -> None:
        if not self.is_focused():
            rel = self._state.release_all()
            if rel is not None:
                self._queue.put(LiveStep(suppress=False, payload=rel))

    def _run(self) -> None:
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
                    focused = user32.GetForegroundWindow() in self._target_hwnds
                    step = self._state.process(
                        int(kb.vkCode),
                        int(kb.scanCode),
                        bool(kb.flags & self.LLKHF_EXTENDED),
                        is_down,
                        injected,
                        focused,
                    )
                    if step.payload is not None or step.exit_requested:
                        self._queue.put(step)
                    if step.suppress:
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


def _probe_cmd_ok(send_fn: Callable[[dict], object], raw_cmd: str) -> bool:
    try:
        res = send_fn({"raw": raw_cmd})
        if isinstance(res, dict):
            responses = res.get("responses") or []
        elif isinstance(res, list):
            responses = res
        else:
            return False
        return bool(responses and responses[0] == "OK")
    except Exception:
        return False


def run_live_key_loop(
    send_fn: Callable[[dict], object],
    io_lock: threading.Lock,
) -> None:
    """Capture physical keyboard events cleanly via WH_KEYBOARD_LL and forward them."""
    supports_report = _probe_cmd_ok(send_fn, "REPORT:00")
    supports_creport = _probe_cmd_ok(send_fn, "CREPORT:0000")
    event_queue: queue.SimpleQueue[LiveStep | None] = queue.SimpleQueue()
    hook = _UniversalKeyboardHook(
        event_queue,
        supports_report=supports_report,
        supports_creport=supports_creport,
    )
    if not hook.start():
        raise RuntimeError("Could not start Windows low-level keyboard hook for live forwarding.")

    mode_str = "raw HID report" if supports_report else "legacy KEY/COMBO"
    media_str = " + media" if supports_creport else ""
    console.print(
        f"Universal live KVM forwarding active ({mode_str}{media_str}). External commands stream here."
    )
    console.print(
        "All focused keys (Win/PrtSc/Alt/F1-F12/typing) forward without echoing locally. "
        "Click away or press [bold]Ctrl+][/bold] to exit.\n"
    )

    try:
        while True:
            try:
                step = event_queue.get(timeout=0.05)
            except queue.Empty:
                hook.release_if_unfocused()
                continue
            if step is None:
                break
            if step.payload is not None:
                try:
                    send_fn(step.payload)
                except Exception as exc:
                    with io_lock:
                        logger.warning("Failed to forward %s: %s", step.payload, exc)
            if step.label:
                with io_lock:
                    sys.stdout.write(step.label)
                    sys.stdout.flush()
            if step.exit_requested:
                with io_lock:
                    console.print("\n[yellow]Exiting live console.[/yellow]")
                break
    except KeyboardInterrupt:
        with io_lock:
            console.print("\n[yellow]Exiting live console.[/yellow]")
    finally:
        hook.stop()
        cleanup: dict[str, str] = {}
        if supports_report:
            cleanup["report"] = "00"
        if supports_creport:
            cleanup["creport"] = "0000"
        if cleanup:
            try:
                send_fn(cleanup)
            except Exception:
                pass


@cli.command()
def live(
    url: Annotated[
        str, typer.Option("--url", help="hid-bridge base URL.")
    ] = DEFAULT_DAEMON_URL,
    tcp: Annotated[
        str | None,
        typer.Option("--tcp", help="Optional direct ESP8266 TCP bridge (HOST or HOST:PORT, default port 2323)."),
    ] = None,
    mode: Annotated[
        str | None,
        typer.Option("--mode", help="Override config.toml mode: 'ch340' or 'tcp'."),
    ] = None,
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
        tcp_target = resolve_tcp_target(mode=mode, tcp=tcp)
    except ValueError as exc:
        logger.error("%s", exc)
        raise typer.Exit(code=2)

    io_lock = threading.Lock()
    if tcp_target:
        try:
            bridge = SerialBridge.from_tcp(tcp_target)
        except (ProtocolError, ValueError) as exc:
            logger.error("%s", exc)
            raise typer.Exit(code=1)
        console.print(f"[green]Connected[/green] directly to {bridge.port}.")
        try:
            run_live_key_loop(lambda payload: bridge.execute(payload), io_lock)
        finally:
            bridge.close()
        return

    try:
        health = check_daemon(url)
    except Exception as exc:
        logger.error("Cannot reach hid-bridge at %s (%s). Start hid-bridge first.", url, exc)
        raise typer.Exit(code=1)

    console.print(f"[green]Connected[/green] to hid-bridge ({url} -> {health.get('port')}).")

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
