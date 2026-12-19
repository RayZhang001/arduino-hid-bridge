# Arduino HID Bridge (ATmega32U4 + CH340E / ESP8266 Wi-Fi)

Serial-to-USB HID bridge that turns an ATmega32U4 Pro Micro into a hardware USB keyboard controlled over UART either via a wired `CH340E` USB-to-TTL adapter or wirelessly via an `ESP8266` (`NodeMCU V3` / `ESP-12F` board) powered off the target PC's USB port, with a shared `hid-bridge` server so interactive typing (`hid-bridge --live` or `hid-live`) and scripted CLI calls (`hid-send`) can run concurrently.

## 1. Architecture & Wiring

```mermaid
flowchart LR
    LC["hid-live"] -->|"HTTP /cmd or TCP :2323"| HD["hid-bridge"]
    SK["hid-send"] -->|"HTTP /cmd or TCP :2323"| HD
    HD -->|"CH340E (COMx) 19200"| CH["CH340E USB-TTL (5V)"]
    HD -.->|"Optional TCP :2323"| ESP["ESP8266 (Wi-Fi)"]
    CH <-->|"TXD-RX1, RXD-TX0, GND"| PM["Pro Micro (ATmega32U4)"]
    ESP <-->|"D8-RX1, D7<-div<-TX0, G-GND, VIN<-RAW"| PM
    PM -->|"USB-A to USB-C (HID)"| TGT["Target PC (BIOS / WinRE / OS)"]
```

For the single-cable wireless `ESP8266` build (including the `RAW → VIN` power rationale and `1 kΩ + 2×1 kΩ` / `10 kΩ + 20 kΩ` divider tabs), see [docs/promicro_nodemcu_esp12f_wiring.md](docs/promicro_nodemcu_esp12f_wiring.md) and [docs/promicro_nodemcu_esp12f_wiring.html](docs/promicro_nodemcu_esp12f_wiring.html).

## 2. Tested Hardware & Wiring

- **Target HID MCU:** USB-C Pro Micro (ATmega32U4, 5 V / 16 MHz, `J1` bridged; enumerates as Arduino Leonardo `VID_2341&PID_8036`) → plugs into the **target PC** via a **USB-A to USB-C data cable** *(note: many USB-C Pro Micro clones omit CC pulldown resistors, so a USB-C to USB-C cable may not power or enumerate the board)*.
- **USB-to-TTL Bridge:** CH340E USB-to-TTL serial adapter (`VID_1A86&PID_7523`) with voltage selector jumper set to **`5V`–`S1`** → plugs into the **host/control PC**.

### UART Wiring (`Serial1` on Pro Micro)

| CH340E (`D03`) | Pro Micro (ATmega32U4) | Notes |
|---|---|---|
| `TXD` | `RX1` (Pin `0`) | Data from laptop to Pro Micro |
| `RXD` | `TX1` (Pin `1`) | Optional, for `OK` / `PONG` acks |
| `GND` | `GND` | Required common ground |
| `VCC` | *(Do NOT connect)* | Both boards are powered by their own USB cables |

> **Voltage Note:** Set the CH340E's voltage selector (if present) to **5V** to match a standard 5V/16MHz Pro Micro (or **3.3V** if you have a 3.3V/8MHz Pro Micro).

## 3. Flash the Pro Micro

1. Plug the **Pro Micro** into **this laptop** via USB-C.
2. Flash `firmware/pro_micro_hid_bridge/pro_micro_hid_bridge.ino` using Arduino IDE (**Arduino Leonardo** / **SparkFun Pro Micro 5V/16MHz**) or the bundled `arduino-cli`:
   ```powershell
   .\tools\arduino-cli\arduino-cli.exe compile --fqbn arduino:avr:leonardo .\firmware\pro_micro_hid_bridge
   .\tools\arduino-cli\arduino-cli.exe upload -p COMx --fqbn arduino:avr:leonardo .\firmware\pro_micro_hid_bridge
   ```
3. Once uploaded, **unplug the Pro Micro from this laptop and plug it into the target PC**.
4. Either plug the **CH340E** into this laptop (wired mode) or flash the optional **`ESP8266`** bridge (`firmware/esp8266_wifi_bridge/esp8266_wifi_bridge.ino`, requires the `esp8266:esp8266` core and `WebSockets` library):
   ```powershell
   arduino-cli compile --fqbn esp8266:esp8266:nodemcuv2 .\firmware\esp8266_wifi_bridge
   arduino-cli upload -p COMx --fqbn esp8266:esp8266:nodemcuv2 .\firmware\esp8266_wifi_bridge
   ```
   The `ESP8266` runs a mobile web UI (`GET /`), HTTP API (`/status`, `/scan`, `/ping`, `/cmd`, `/wifi`), WebSocket server (`:81`), and raw TCP-to-UART bridge (`:2323`). On first boot it falls back to WPA2 SoftAP `HID-Bridge-XXXX` (password `hidbridge`, IP `192.168.4.1`) where you can save `2.4 GHz` Wi-Fi credentials to EEPROM.

## 4. Python CLI Usage (on This Laptop)

Install dependencies via `uv`:
```powershell
uv sync
```

Optionally copy `config.example.toml` to `config.toml` (gitignored) to save your default transport mode (`mode = "ch340"` or `mode = "tcp"`) and `[tcp]` host/port:
```powershell
Copy-Item config.example.toml config.toml
```

Override per command with `--mode ch340|tcp`, `--port COMx`, or `--tcp HOST[:PORT]` (default TCP port `2323`):
```powershell
uv run hid-send --ping                           # Uses config.toml `mode` (fallback: ch340)
uv run hid-send --mode tcp --ping                # Uses config.toml [tcp]
uv run hid-send --tcp 192.168.4.1:2323 --ping    # Explicit TCP endpoint
uv run hid-send --mode ch340 --ping              # Override to wired CH340
```

List ports / test connection (`PING` -> `PONG` if `TX1`→`RXD` is wired):
```powershell
uv run hid-send --list-ports
uv run hid-send --ping
```

Type a command and press Enter:
```powershell
uv run hid-send --text "bcdedit /enum" --enter
```

Type complex strings safely from PowerShell without quoting headaches (`--text-b64`), or slow down typing for picky BIOS/UEFI screens (`--char-delay`):
```powershell
$b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes('Write-Host "$env:TEMP"'))
uv run hid-send --text-b64 $b64 --enter --char-delay 8 --delay-ms 300
```

Send special keys, presets, or arbitrary modifier combos:
- **Single keys:** `ENTER`, `TAB`, `ESC`, `BACKSPACE`, `DELETE` (`DEL`), `INSERT` (`INS`), `SPACE`, `PLUS`, `UP`, `DOWN`, `LEFT`, `RIGHT`, `HOME`, `END`, `PAGEUP`, `PAGEDOWN`, `PRINTSCREEN` (`PRTSC`/`SYSRQ`), `PAUSE`, `WIN` (`GUI`), `MENU`, `CAPSLOCK`, `NUMLOCK`, `SCROLLLOCK`, `F1`–`F12`.
- **Preset keys (`--key`):** `CTRL_C`, `CTRL_V`, `CTRL_X`, `CTRL_Z`, `CTRL_A`, `ALT_TAB`, `ALT_F4`, `WIN_R`, `WIN_X`, `CTRL_ALT_DEL`, `CTRL_SHIFT_ESC`, `CTRL_SHIFT_ENTER`.
- **Media/Consumer keys (`--media` or `--key`):** `MUTE`, `VOL_UP`, `VOL_DOWN`, `PLAY_PAUSE`, `STOP`, `NEXT`, `PREV`, `FFWD`, `REWIND`, `CALC`, `MAIL`, `BROWSER_HOME`, `BROWSER_BACK`, `BROWSER_FORWARD`, `BROWSER_REFRESH`, `BROWSER_SEARCH`, `BRIGHTNESS_UP`, `BRIGHTNESS_DOWN`, or raw hex (`0x00E9`).
- **Generic combos (`--combo`):** `CTRL+ALT+DEL`, `ALT+F4`, `WIN+x`, `CTRL+SHIFT+ESC`, `SHIFT+F10`, `CTRL+c` *(use lowercase letters for Ctrl+letter shortcuts so Shift is not implied)*.

```powershell
uv run hid-send --key CTRL_C
uv run hid-send --key F4
uv run hid-send --combo CTRL+SHIFT+ENTER --delay-ms 500
uv run hid-send --media VOL_UP --media VOL_UP --media MUTE
```

Type a multi-line script file line by line:
```powershell
uv run hid-send --file my_commands.txt
```

## 5. Shared Live Session (Concurrent CLI + Interactive Typing)

To avoid COM port conflicts when using interactive typing and `hid-send` at the same time:

**Single-terminal mode (recommended):**
```powershell
uv run hid-bridge --live
```
*(Uses a universal `WH_KEYBOARD_LL` scan-code hook while focused so every key and combo — letters, `Win`, `Win+<key>`, `PrintScreen`, `Alt+Tab`, `F1`–`F24`, arrows, Numpad — forwards cleanly without triggering local shortcuts or echoing locally. Press `Ctrl+]` or click away to return control; external `hid-send` commands stream into the same terminal.)*

**Two-terminal mode:**
1. Start the shared FastAPI serial bridge in one terminal *(press `Ctrl+C`, `Ctrl+]`, or `q` to stop)*:
   ```powershell
   uv run hid-bridge
   ```
2. Start the live interactive console in a second terminal (press `Ctrl+]` to exit):
   ```powershell
   uv run hid-live
   ```
3. `hid-send` automatically detects `hid-bridge` on `http://127.0.0.1:8766` and routes commands through it without closing the serial port.

> **Loopback Guard:** Both `hid-bridge --live` and `hid-live` automatically block startup if the Pro Micro (`VID:PID=2341:8036`) is attached to the same host (which would cause an infinite keyboard feedback loop). Pass `--allow-loopback` only when testing intentionally into a non-terminal window.

## 6. UART Protocol & Tests

`Serial1` (`19200` baud, `\n`-delimited, 512-byte line buffer) supports:
- `PING` -> `PONG`
- `TEXT:<ascii>` -> `OK` (`hid-send` chunks at 200 chars and switches to `B64:` automatically for control characters like `\n` or `\t`)
- `B64:<base64>` -> `OK` or `ERR:INVALID_B64`
- `KEY:<name>` -> `OK` or `ERR:UNKNOWN_KEY`
- `COMBO:<mod>+<key>` -> `OK` or `ERR:INVALID_COMBO`
- `REPORT:<mod_hex>[:<k0_hex>,...]` -> `OK` or `ERR:INVALID_ARG` (raw 8-byte USB HID Boot keyboard report used by `--live` / `hid-live` when supported, with automatic fallback to `TEXT:`/`KEY:`/`COMBO:` on older firmware)
- `MEDIA:<name|0xHEX>` -> `OK` or `ERR:UNKNOWN_KEY` (USB HID Consumer Control `Usage Page 0x0C`, Report ID 3)
- `CREPORT:<hex4>` -> `OK` or `ERR:INVALID_ARG` (raw 16-bit Consumer Control press/hold/release, `0000`..`03FF`)
- `DELAY:<0..10000>` / `CHAR_DELAY:<0..500>` -> `OK` or `ERR:INVALID_ARG`
- Lines exceeding 511 bytes return `ERR:LINE_TOO_LONG` without executing truncated commands.

Run unit tests (no hardware required):
```powershell
uv run python -m unittest discover -s tests -v
```

Benchmark transport RTT (and optional non-disruptive end-to-end USB HID latency via a `WH_KEYBOARD_LL` capture-and-swallow hook on Windows):
```powershell
uv run python scripts/latency_bench.py --host <ESP_IP> -n 20
uv run python scripts/latency_bench.py --host <ESP_IP> -n 20 --hid
```
