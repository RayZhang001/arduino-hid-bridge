# Arduino HID Bridge (ATmega32U4 + CH340E)

Serial-to-USB HID bridge that turns an ATmega32U4 Pro Micro + CH340E USB-to-TTL adapter into a hardware USB keyboard controlled over UART from another PC, with a shared local daemon so interactive typing (`live_console.py`) and scripted CLI calls (`send_keys.py`) can run concurrently.

## 1. Architecture & Wiring

```mermaid
flowchart LR
    LC["live_console.py"] -->|"HTTP /cmd"| HD["hid_daemon.py"]
    SK["send_keys.py"] -->|"HTTP /cmd"| HD
    HD -->|"USB-A (COMx) 115200"| CH["CH340E USB-TTL (5V)"]
    CH <-->|"TXD-RX1, RXD-TX1, GND"| PM["Pro Micro (ATmega32U4)"]
    PM -->|"USB-A to USB-C (HID)"| TGT["Target PC (BIOS / WinRE / OS)"]
```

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
2. Open `firmware/pro_micro_hid_bridge/pro_micro_hid_bridge.ino` in Arduino IDE (or `arduino-cli`).
3. Select board **Arduino Micro** or **SparkFun Pro Micro (ATmega32U4, 5V/16MHz)** and its COM port, then **Upload**.
4. Once uploaded, **unplug the Pro Micro from this laptop and plug it into the broken PC**.
5. Plug the **CH340E** into **this laptop**.

## 4. Python CLI Usage (on This Laptop)

Install dependency if needed:
```powershell
pip install pyserial
```

List ports / test connection (`PING` -> `PONG` if `TX1`→`RXD` is wired):
```powershell
python cli/send_keys.py --list-ports
python cli/send_keys.py --ping
```

Type a command and press Enter:
```powershell
python cli/send_keys.py --text "bcdedit /enum" --enter
```

Send special keys / combos (`ENTER`, `TAB`, `ESC`, `BACKSPACE`, `UP`, `DOWN`, `CTRL_C`, `CTRL_ALT_DEL`, etc.):
```powershell
python cli/send_keys.py --key CTRL_C
python cli/send_keys.py --key ENTER
```

Type a multi-line script file line by line:
```powershell
python cli/send_keys.py --file my_commands.txt
```

## 5. Shared Live Session (Concurrent CLI + Interactive Typing)

To avoid COM port conflicts when using `live_console.py` and `send_keys.py` at the same time:

1. Start the shared serial daemon in one terminal:
   ```powershell
   python cli/hid_daemon.py
   ```
2. Start the live interactive console in a second terminal (press `Ctrl+]` to exit):
   ```powershell
   python cli/live_console.py
   ```
3. `send_keys.py` automatically detects `hid_daemon.py` on `http://127.0.0.1:8766` and routes commands through it (streaming them to `live_console.py`) without closing the serial port.
