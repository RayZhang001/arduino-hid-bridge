# AGENTS.md

## Tech Stack
- Arduino AVR (`arduino:avr:leonardo`, `Keyboard.h`) on ATmega32U4 Pro Micro (`Serial1` @ `115200` baud).
- Python 3.11+ managed with `uv` (`pyproject.toml`), FastAPI + uvicorn, Typer + Rich, `pyserial`.

## Commands
- Install deps: `uv sync`
- Health check: `uv run hid-send --ping` (expects `PONG`)
- Type text + Enter: `uv run hid-send --text "ipconfig" --enter`
- Send special key/combo: `uv run hid-send --key F4` or `uv run hid-send --combo CTRL+SHIFT+ESC`
- Type complex text / slow cadence / pause: `uv run hid-send --text-b64 <base64> --char-delay 8 --delay-ms 300 --enter`
- Type file line-by-line: `uv run hid-send --file commands.txt`
- List serial ports: `uv run hid-send --list-ports`
- Run unit tests: `uv run python -m unittest discover -s tests -v`

## Gotchas & Constraints
- **Use `uv`**, not `pip`.
- **Shared serial bridge:** If `hid-bridge` (or `hid-bridge --live`) is running on `http://127.0.0.1:8766`, `hid-send` routes through it automatically (and streams commands to the live console). Never open the CH340E COM port directly while `hid-bridge` is running.
- **Target focus:** Keystrokes go to whatever window/screen is focused on the target PC—verify target state before sending `ENTER` or destructive commands.
- **Line buffer limit:** Firmware `cmdBuffer` is 512 bytes; `hid-send` chunks `TEXT:` automatically (200 chars/chunk).
- **Windows-only live console:** `cli/live_console.py` (`hid-live`) currently uses `msvcrt` (Windows).
- `.venv/`, `tools/`, and `*.jpg`/`*.png` are gitignored.

## Guardrails
- **Require user approval** before `git commit`, `git push`, flashing firmware (`avrdude`/`arduino-cli upload`), or sending destructive commands (e.g. `diskpart clean`, `format`, `bcdboot`) to the target PC.
