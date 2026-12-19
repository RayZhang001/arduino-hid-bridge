# Pro Micro ↔ NodeMCU (`ESP-12F`) Wireless HID Pin Mapping

Wireless Wi-Fi-to-UART bridge replacing the laptop-side `CH340E` (`D03`) adapter, powered solely from the target PC's USB port.

## Hardware

- **HID MCU:** Pro Micro (`ATmega32U4`, `5 V / 16 MHz`), plugged into the target PC via USB-A to USB-C data cable. Runs `pro_micro_hid_bridge.ino` (`Serial1` at `19200` baud).
- **Wi-Fi Bridge (`D45`):** NodeMCU `Ver 0.1` with `ESP-12F` (`ESP8266MOD`, `2.4 GHz` Wi-Fi), `AMS1117 3.3` regulator (`VIN` → `3.3 V`), and `CH340G` micro-USB interface.
- **Resistors (1/4 W `1%` 5-band metal film kit):**
  - **Recommended (stiffer, `R_th = 667 Ω`):** three `1 kΩ` resistors (**Brown – Black – Black – Brown – Brown**) — `1 kΩ` for `R1`, and two `1 kΩ` in series (`2 kΩ`) for `R2`.
  - **Alternative (`R_th = 6.67 kΩ`):** `10 kΩ` (**Brown – Black – Black – Red – Brown**) + `20 kΩ` (**Red – Black – Black – Red – Brown**).

## Pin Mapping (`Serial.swap()` on NodeMCU, `19200` baud)

| # | Pro Micro (`5 V` logic) | NodeMCU (`ESP-12F`, `3.3 V` logic) | Connection / Notes |
| --- | --- | --- | --- |
| 1 | `RAW` (`~4.55 V`) | **`VIN`** (top-left) | Direct wire — bypasses Pro Micro `48MD` LDO (`J1` open) so `AMS1117 3.3` stays above its `~4.4–4.6 V` dropout floor during Wi-Fi TX spikes (`VCC` measured only `4.33–4.39 V`) |
| 2 | `GND` | **`G`** (next to `VIN`) | Direct wire — common ground (`0 V`) |
| 3 | `RX1` (Arduino `D0`) | **`D8`** (`GPIO15`, swapped `TX`) | Direct wire — `3.3 V` → `5 V` input (commands) |
| 4 | `TX0` (Arduino `D1`) | **`D7`** (`GPIO13`, swapped `RX`) | Via **`R1` (`1 kΩ`)** in series (`TX0` → `1 kΩ` → `D7`) |
| 5 | — | **`D7`** ↔ **`G`** (`GND`) | Via **`R2` (`1 kΩ + 1 kΩ` in series = `2 kΩ`)** from the `D7` junction node to `G` |

### Voltage Divider Summary (`TX0` → `D7`)

- Three connections meet at the **`D7`** junction node: the `R1` leg, the `R2` leg, and the wire to **`NodeMCU D7`**.
- Output at `D7`: `5.00 V × (2 kΩ / (1 kΩ + 2 kΩ)) = 3.33 V` (safe for `3.3 V` ESP8266 GPIO).
- Idle current: `5.00 V / 3 kΩ = 1.67 mA` (with `1 kΩ + 2×1 kΩ`), or `0.17 mA` (with `10 kΩ + 20 kΩ`).

## Unused Pins & Flashing Note

- Leave **`TX`**, **`RX`**, and **`3V`** on the NodeMCU disconnected.
- Because `Serial.swap()` moves the Pro Micro link onto **`D8`/`D7`**, the onboard `CH340G` micro-USB port stays separate and you do **not** need to unplug wires when flashing or debugging the NodeMCU over USB.
- On the Pro Micro, `TX1 → 10KΩ/20KΩ → D7` is only used for `OK` / `PONG` replies back from the Pro Micro; skipping steps 4 and 5 leaves one-way typing working without acknowledgements.

---

## Full Board Pinout Reference

### NodeMCU `Ver 0.1` (`ESP-12F` / `CH340G` / `AMS1117 3.3`)

Orientation matching board photo: component side up, **micro-USB on left, PCB antenna on right**.

#### Top Row (left → right, 15 pins)

| # | Silkscreen | Function / ESP8266 Signal | Used in this build? | Notes |
| --- | --- | --- | --- | --- |
| 1 | `VIN` | `5 V` input (feeds `AMS1117 3.3`) | **Yes (`← Pro Micro RAW`)** | Power input from target PC USB |
| 2 | `G` | `GND` (`0 V`) | **Yes (`↔ Pro Micro GND`, `20KΩ`)** | Common ground |
| 3 | `RST` | Hardware reset (active LOW) | No | Tied to `RST` button |
| 4 | `EN` | Chip enable (`CH_PD`, active HIGH) | No | Pulled HIGH onboard |
| 5 | `3V` | Regulated `3.3 V` rail | No | Output from `AMS1117 3.3` |
| 6 | `G` | `GND` (`0 V`) | No | Extra ground |
| 7 | `SK` | `CLK` (`GPIO6`, SPI Flash) | No | Do not use (internal flash) |
| 8 | `S0` | `SD0` (`GPIO7`, SPI Flash) | No | Do not use (internal flash) |
| 9 | `SC` | `CMD` (`GPIO11`, SPI Flash) | No | Do not use (internal flash) |
| 10 | `S1` | `SD1` (`GPIO8`, SPI Flash) | No | Do not use (internal flash) |
| 11 | `S2` | `SD2` (`GPIO9`, SPI Flash) | No | Do not use (internal flash) |
| 12 | `S3` | `SD3` (`GPIO10`, SPI Flash) | No | Do not use (internal flash) |
| 13 | `VU` | USB `5 V` rail (direct from micro-USB) | No | NodeMCU LoLin `VBUS` pin |
| 14 | `G` | `GND` (`0 V`) | No | Extra ground |
| 15 | `A0` | `ADC0` (`0–3.3 V` via onboard divider) | No | Analog input only |

#### Bottom Row (left → right, 15 pins)

| # | Silkscreen | Function / ESP8266 Signal | Used in this build? | Notes |
| --- | --- | --- | --- | --- |
| 1 | `3V` | Regulated `3.3 V` rail | No | Output from `AMS1117 3.3` |
| 2 | `G` | `GND` (`0 V`) | No | Extra ground |
| 3 | `TX` | `UART0 TX` (`GPIO1`) | No | Connected to `CH340G` (USB flashing/console) |
| 4 | `RX` | `UART0 RX` (`GPIO3`) | No | Connected to `CH340G` (USB flashing/console) |
| 5 | `D8` | `GPIO15` (swapped `UART0 TX`) | **Yes (`→ Pro Micro RX1`)** | Boot strap: must stay LOW at boot (pulldown onboard) |
| 6 | `D7` | `GPIO13` (swapped `UART0 RX`) | **Yes (`← 10KΩ ← TX1`, `← 20KΩ ← G`)** | Junction node (`3.33 V` max) |
| 7 | `D6` | `GPIO12` (SPI MISO) | No | Safe general-purpose I/O |
| 8 | `D5` | `GPIO14` (SPI SCK) | No | Safe general-purpose I/O |
| 9 | `G` | `GND` (`0 V`) | No | Extra ground |
| 10 | `3V` | Regulated `3.3 V` rail | No | Output from `AMS1117 3.3` |
| 11 | `D4` | `GPIO2` (onboard LED / `TXD1`) | No | Boot strap: must be HIGH at boot |
| 12 | `D3` | `GPIO0` (`FLASH` button) | No | Boot strap: LOW = flash mode |
| 13 | `D2` | `GPIO4` (common I²C `SDA`) | No | Safe general-purpose I/O |
| 14 | `D1` | `GPIO5` (common I²C `SCL`) | No | Safe general-purpose I/O |
| 15 | `D0` | `GPIO16` (wake from deep sleep) | No | No PWM/I²C/interrupt support |

---

### Pro Micro (`ATmega32U4`, `5 V / 16 MHz` USB-C clone)

Orientation matching board photo: component side up, **USB-C port on left** (`J1` near `TX0` bridged for `5 V` bypass).

| # | Bottom Row (`J1` side, left → right) | Used in this build? | Top Row (left → right) | Used in this build? |
| --- | --- | --- | --- | --- |
| 1 | `TX0` (`Serial1 TX`, Arduino `D1`) | **Yes (`→ 1 kΩ → NodeMCU D7`)** | `RAW` (USB `~4.55 V` out / `6–12 V` in) | **Yes (`→ NodeMCU VIN`)** |
| 2 | `RX1` (`Serial1 RX`, Arduino `D0`) | **Yes (`← NodeMCU D8`)** | `GND` | No |
| 3 | `GND` | **Yes (`↔ NodeMCU G`)** | `RST` (reset, active LOW) | No |
| 4 | `GND` | No | `VCC` (regulated `5 V`) | No |
| 5 | `2` (`SDA`) | No | `A3` (`D21`) | No |
| 6 | `3` (`SCL`) | No | `A2` (`D20`) | No |
| 7 | `4` (`A6`) | No | `A1` (`D19`) | No |
| 8 | `5` | No | `A0` (`D18`) | No |
| 9 | `6` (`A7`) | No | `15` (`SCK`) | No |
| 10 | `7` | No | `14` (`MISO`) | No |
| 11 | `8` (`A8`) | No | `16` (`MOSI`) | No |
| 12 | `9` (`A9`) | No | `10` (`A10`) | No |
