# AGENTS.md

## Tech Stack
- Arduino AVR (`arduino:avr:leonardo`, `Keyboard.h`) on ATmega32U4 Pro Micro (`Serial1` @ `115200` baud).
- Python 3 + `pyserial` (`cli/hid_daemon.py`, `cli/send_keys.py`, `cli/live_console.py`).

## Commands
- Health check: `python cli/send_keys.py --ping` (expects `PONG`)
- Type text + Enter: `python cli/send_keys.py --text "ipconfig" --enter`
- Send special key/combo: `python cli/send_keys.py --key ENTER` (also `UP`, `DOWN`, `TAB`, `ESC`, `BACKSPACE`, `CTRL_C`, `F1`–`F12`)
- Type file line-by-line: `python cli/send_keys.py --file commands.txt`
- List serial ports: `python cli/send_keys.py --list-ports`

## Gotchas & Constraints
- **Shared serial daemon:** If `cli/hid_daemon.py` is running on `http://127.0.0.1:8766`, `send_keys.py` routes through it automatically (and streams commands to `live_console.py`). Never open the CH340E COM port directly while `hid_daemon.py` is running.
- **Target focus:** Keystrokes go to whatever window/screen is focused on the target PC—verify target state before sending `ENTER` or destructive commands.
- **Line buffer limit:** Firmware `cmdBuffer` is 512 bytes; `send_keys.py` chunks `TEXT:` automatically (200 chars/chunk).
- **Windows-only live console:** `cli/live_console.py` currently uses `msvcrt` (Windows); `hid_daemon.py` and `send_keys.py` are cross-platform.
- `tools/` and `*.jpg`/`*.png` are gitignored.

## Guardrails
- **Require user approval** before `git commit`, `git push`, flashing firmware (`avrdude`/`arduino-cli upload`), or sending destructive commands (e.g. `diskpart clean`, `format`, `bcdboot`) to the target PC.
