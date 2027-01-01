# Gemini / Antigravity Install Formula: Stock Sovol SV08 Max → Mainline Klipper (`v0.14.0+`) → Wingman Mainline (`0.9.0-mainline`)

> [!WARNING]
> **UNOFFICIAL BETA — Mainline Klipper Port by Wayne Bronikowski**
>
> This installation formula is part of **[Wingman-SV08-Max-Mainline-Unofficial](https://github.com/waynebronikowski/Wingman-SV08-Max-Mainline-Unofficial)**, an unofficial community beta port of Brian Dreger's [Wingman-SV08-Max](https://github.com/brianadreger/Wingman-SV08-Max).
> - **Brian Dreger has NOT tested Mainline Klipper** and is staying on Sovol's version of Klipper (`2.1.9`).
> - Direct all Mainline questions and bug reports to **Wayne Bronikowski** in [this repository's Issues](https://github.com/waynebronikowski/Wingman-SV08-Max-Mainline-Unofficial/issues) — **not** to Brian Dreger.
> - **Config comment tags:** Anything from **Brian Dreger's Tuning Guide** is commented as **`# DTG`**, and anything from this **Unofficial Klipper** port/setup is marked as **`# UK`**.
> - **Safety:** Flashing MCUs and calibrating probes carries hardware risk. Stay near your printer's Emergency Stop during all Phase 6 live tests.

---

## How to Use This Formula with Gemini / Antigravity

Copy and paste the prompt below into **Google Antigravity** or **Gemini** (replacing `<PRINTER_IP>` with your SV08 Max's IP address):

```text
Follow the complete installation formula at:
https://github.com/waynebronikowski/Wingman-SV08-Max-Mainline-Unofficial/blob/mainline-klipper/GEMINI_INSTALL_FORMULA.md

My Sovol SV08 Max is at <PRINTER_IP> (SSH user: sovol).
Start with Step 0 (ask me ALL pre-flight questions — including whether I want Brian Dreger's tuning applied or left alone — before changing anything on my printer).
Under NO circumstances move any steppers or turn on any heaters until I explicitly authorize Phase 6 live calibration.
```

---

## Standing Rules for the AI Agent

1. **Zero motion / zero heat during Phases 1–5:** Never issue `G28`, stepper moves, or heater commands during OS updates, MCU flashing, or cold Wingman installation.
2. **Always back up first:** Save a complete local backup of `~/printer_data/config/` on the printer before modifying a single file.
3. **Always tag custom edits cleanly:**
   - Tag settings from **Brian Dreger's SV08 Max Tuning Guide** with inline comment `# DTG` (e.g., `max_accel: 3000 # DTG`).
   - Tag **Mainline / Wayne Bronikowski** custom settings and macros with inline comment `# UK` (e.g., `soak_z: 1.0 # UK`).
   - **NEVER** put inline comments on `[section]` header lines or inside `#*# SAVE_CONFIG` blocks!
4. **Never fabricate calibration values:** Let the user supervise and run real hardware calibrations in Phase 6.

---

## Step 0: Mandatory Interactive Pre-Flight Interview (ASK USER FIRST!)

**STOP before touching the printer** and ask the user these 6 questions:

### Question 1 — Apply Brian Dreger's SV08 Max Tuning (`# DTG`) or Leave Existing Tuning Alone?
Show the user this summary of Brian Dreger's proven 300+ / 1,100-hour SV08 Max Klipper tuning and ask them to pick **Option A**, **Option B**, or **Option C**:

| Category | Stock Sovol | Dreger Tuning (`# DTG`) | Why |
|---|---|---|---|
| **Motion** | `max_velocity: 700`, `max_accel: 40000`, `minimum_cruise_ratio: 0.25`, `max_z_velocity: 10` | `max_velocity: 300`, `max_accel: 3000`, `minimum_cruise_ratio: 0.5`, `max_z_velocity: 15` | Eliminates inner-seam under-extrusion & ringing; faster Z hops |
| **Input Shaper & Sweep** | `damping_ratio: 0.001`, `zv`, sweep `35–45 Hz` | `damping_ratio_x/y: 0.1`, `mzv`, sweep `5–133 Hz` | Real mechanical damping; catches actual ~46–50 Hz X & ~32 Hz Y peaks |
| **Extruder** | `rotation_distance: 6.5` | `rotation_distance: 6.695` | Corrects ~3% factory over-extrusion & vertical banding |
| **X/Y TMC5160 Steppers** | `run_current: 3.0`, `interpolate: false`, custom register overrides, `homing_speed: 120` | `run_current: 1.8`, `interpolate: true`, remove Sovol register overrides, `homing_speed: 50` | Cooler motors (~50 °C vs 67 °C), smoother motion, gentler endstop hits |
| **Z0–Z3 TMC2209 Steppers** | `stealthchop_threshold: 999999` | `stealthchop_threshold: 0` (SpreadCycle) | Higher torque & holding accuracy on belted quad-Z |
| **QGL** | `speed: 400`, `retry_tolerance: 0.1`, `retries: 15`, `max_adjust: 20` | `speed: 200`, `retry_tolerance: 0.0075`, `retries: 10`, `max_adjust: 10` | Voron-standard gantry flatness |
| **Bed Mesh** | `split_delta_z` default, `fade_start: 0` | `split_delta_z: 0.01`, `move_check_distance: 3`, `fade_start: 0.6` *(plus Wingman `mesh_follow_step: 0.005`)* | Tighter mesh following across the 500 mm bed |
| **Bed Heater** | `max_power: 1.0` | `max_power: 0.8`, `pwm_cycle_time: 0.02227` | Protects power plug/SSR & stops lighting beat-flicker |
| **Heater Safety** | Loose Sovol `[verify_heater]` blocks | Comment out loose blocks (use tighter Klipper defaults) | Faster thermal runaway protection |

Ask the user:
- **Option A — Apply Brian Dreger's Full SV08 Max Tuning (`# DTG`)** *(Recommended for stock printers)*
- **Option B — Leave My Existing Printer Tuning Alone** *(Apply ONLY mandatory Mainline Klipper + Wingman compatibility settings: new CAN UUIDs, software I2C, `Toolhead_Temp` `min_temp`/`max_temp`, `stepper_z position_min: -10`, `descend_z: 2.0`, `idle_timeout: 7200`)*
- **Option C — Custom / Pick-and-Choose** *(e.g. `heater_bed max_power: 0.65` for PLA/PETG-only or running two Maxes on one 15 A circuit)*

### Questions 2–6 (Ask Together in One Turn)
2. **Display hardware:** Do you have an **HDMI KlipperScreen** attached (keep `KlipperScreen.service` enabled), or only the stock Sovol touchscreen / headless?
3. **Nozzle & temperatures:** What nozzle size is installed (`0.4 mm` or `0.6 mm`)? Prefer Wingman's default **`nozzle_touch_temp: 130 °C`** or `150 °C`? Do you print **ABS/ASA** (`heater_bed max_power: 0.8`) or **PLA/PETG only** (`0.65`)?
4. **Chamber heater (`hot_mcu`):** Is Sovol's chamber heater plugged into the CAN bus? If yes, do you also have the `100K 3950` outlet thermistor on `TBOX2` and printed recirculation pipe installed to enable `SV08Max_Chamber.cfg` now, or flash `hot_mcu` only and leave chamber control disabled for later?
5. **Companion `UK_Macros.cfg` (`# UK`):** Do you want to install **`UK_HEATSOAK`** (zero-motion `+1 °C / 30 s` gentle bed ramp — safe for drying filament spools on the bed & running two Maxes on a 15 A circuit) and **`UK_COOLDOWN`**? *(Optionally also add `PRESENT_TOOLHEAD` at `X251 Y24 Z200`?)*
6. **System timezone:** What IANA timezone should we set on the printer (e.g., `America/Denver`, `America/New_York`, `Europe/London`) so Wingman CSV logs match local time?

---

## Phase 1: Full Backup & Stock Sovol OS Preparation

1. **Create a complete timestamped backup on the printer** (never overwrite):
   ```bash
   mkdir -p ~/backup_pre_mainline_$(date +%Y%m%d)
   cp -a ~/printer_data/config ~/backup_pre_mainline_$(date +%Y%m%d)/
   ```
2. **Set local timezone** (from Question 6):
   ```bash
   sudo timedatectl set-timezone <USER_IANA_TIMEZONE>
   ```
3. **Fix archived Debian Bullseye `sources.list`:**
   - Replace `deb http://deb.debian.org/debian bullseye-backports main contrib non-free` with:
     ```text
     deb http://archive.debian.org/debian bullseye-backports main contrib non-free
     ```
   - Replace `deb http://deb.debian.org/debian-security bullseye-security main contrib non-free` with:
     ```text
     deb [check-valid-until=no] https://snapshot.debian.org/archive/debian-security/20260903T220410Z/ bullseye-security main contrib non-free
     ```
4. **Remove `moonraker-obico`** (eliminates dead connection spam) and comment out `[include moonraker_obico_macros.cfg]` in `printer.cfg` + `[include moonraker-obico-update.cfg]` in `moonraker.conf`:
   ```bash
   sudo systemctl stop moonraker-obico.service 2>/dev/null || true
   sudo systemctl disable moonraker-obico.service 2>/dev/null || true
   sudo rm -f /etc/systemd/system/moonraker-obico.service
   sudo systemctl daemon-reload && sudo systemctl reset-failed
   rm -rf ~/moonraker-obico ~/printer_data/config/moonraker-obico*.cfg
   ```
5. **Fix stock Sovol dead git remote hang** (`192.168.1.233` hangs Moonraker for ~10 min):
   ```bash
   git -C ~/klipper remote set-url origin http://127.0.0.1:1/klipper.git
   ```
6. **Upgrade Debian packages, Moonraker, Mainsail, `mainsail-config`, Crowsnest, and KIAUH:**
   ```bash
   sudo apt-get update --fix-missing && sudo apt-get upgrade -y
   cd ~/moonraker/scripts && ./set-policykit-rules.sh && sudo service moonraker restart && ./install-moonraker.sh
   ~/moonraker-env/bin/python -m pip install --upgrade pip
   git clone https://github.com/Arksine/katapult ~/katapult 2>/dev/null || true
   cd ~/kiauh && git checkout -- . && git config pull.ff only && git pull
   ```
   - Update `mainsail`, `mainsail-config`, and `crowsnest` (and keep `[update_manager KlipperScreen]` + `KlipperScreen.service` enabled if the user has an HDMI screen; only disable if headless and Xorg crash-loops).
   - Ensure `[file_manager] enable_object_processing: True` is enabled in `moonraker.conf`.

---

## Phase 2: Replace Sovol Klipper with Mainline Klipper (`v0.14.0+`)

1. Stop Klipper (`sudo service klipper stop`).
2. Replace Sovol's `~/klipper` with official `https://github.com/Klipper3d/klipper` (`master` branch, verified on `v0.14.0-20-g57330fa0a`) and build a fresh `~/klippy-env` (via KIAUH or `install-debian.sh`).
3. Install Input Shaper Python dependencies (`numpy`, `matplotlib`) into both system `/usr/bin/python3` (used by Wingman's `GENERATE_BELT_TENSION_GRAPH` / `GENERATE_SHAPER_GRAPHS`) and `~/klippy-env`.
4. Install `gcode_shell_command.py` into `~/klipper/klippy/extras/gcode_shell_command.py`.
   - **CRITICAL:** Do **NOT** create or include KIAUH's example `shell_command.cfg` (it appends a broken include below `SAVE_CONFIG`!).
5. Reboot (`sudo reboot now`).

---

## Phase 3: Build & Flash All MCUs via Katapult (STRICT ORDER!)

> [!CAUTION]
> **ALWAYS flash child CAN nodes (`extra_mcu`, and `hot_mcu` if present) BEFORE flashing the mainboard `mcu`**, because `mcu` is the USB-to-CAN bridge carrying CAN traffic to the child nodes!
>
> **ALWAYS inspect `.config` before compiling** to confirm the exact clock & CAN symbols — never trust defaults.

Stop Klipper and list all factory CANbus UUIDs first:
```bash
sudo service klipper stop
~/klippy-env/bin/python ~/klipper/scripts/canbus_query.py can0
```
*(Typical stock Sovol factory UUIDs: `mcu = 0d1445047cdd`, `extra_mcu = 61755fe321ac`, optional `hot_mcu = 58a72bb93aa4`. After flashing Mainline Klipper, every STM32 switches to its unique hardware UUID!)*

### 3.1 Toolhead MCU (`extra_mcu` — `STM32F103`) — FLASH FIRST
Build `~/klipper` with exact `.config` symbols:
- `CONFIG_LOW_LEVEL_OPTIONS=y`
- `CONFIG_MACH_STM32=y`
- `CONFIG_MACH_STM32F103=y`
- `CONFIG_STM32_FLASH_START_2000=y` (`8KiB` bootloader)
- `CONFIG_STM32_CLOCK_REF_8M=y` (`8 MHz` crystal)
- `CONFIG_STM32_MMENU_CANBUS_PB8_PB9=y` (`CAN bus on PB8/PB9` — **verify NOT `USB_PA11_PA12`!**)
- `CONFIG_CANBUS_FREQUENCY=1000000`
- `CONFIG_INITIAL_PINS=""`

```bash
cd ~/klipper && make clean && make -j4
cp ~/klipper/out/klipper.bin ~/klipper_extra_mcu.bin
python3 ~/katapult/scripts/flashtool.py -i can0 -u <OLD_EXTRA_MCU_UUID> -f ~/klipper_extra_mcu.bin
```
- **If chamber heater `hot_mcu` is present on `can0`:** flash `<OLD_HOT_MCU_UUID>` now with the exact same `~/klipper_extra_mcu.bin`!
- Re-query `can0` and record the **new `extra_mcu` (and `hot_mcu`) hardware UUID(s)**.

### 3.2 Mainboard MCU (`mcu` — `STM32H750` USB-to-CAN Bridge) — FLASH SECOND
Build `~/klipper` with exact `.config` symbols:
- `CONFIG_LOW_LEVEL_OPTIONS=y`
- `CONFIG_MACH_STM32=y`
- `CONFIG_MACH_STM32H750=y`
- `CONFIG_STM32_FLASH_START_20000=y` (`128KiB` bootloader — natively supported in Klipper `v0.14.0+`)
- `CONFIG_STM32_CLOCK_REF_25M=y` (`25 MHz` crystal — **NOT 8 MHz!**)
- `CONFIG_STM32_USBCANBUS_PA11_PA12=y` (`USB to CAN bus bridge on PA11/PA12`)
- `CONFIG_STM32_CMENU_CANBUS_PB8_PB9=y` (`CAN bus on PB8/PB9`)
- `CONFIG_CANBUS_FREQUENCY=1000000`
- `CONFIG_INITIAL_PINS=""` *(leave blank so bed/exhaust cooling works cleanly during hard shutdowns)*

```bash
cd ~/klipper && make clean && make -j4
cp ~/klipper/out/klipper.bin ~/klipper_mcu.bin
python3 ~/katapult/scripts/flashtool.py -i can0 -u <OLD_MCU_UUID> -r
sleep 2 && ls /dev/serial/by-id/
python3 ~/katapult/scripts/flashtool.py -d /dev/serial/by-id/<USB_KATAPULT_STM32H750_ID> -f ~/klipper_mcu.bin
sleep 3
~/klippy-env/bin/python ~/klipper/scripts/canbus_query.py can0
```
Record the **new `mcu` hardware UUID** and verify all MCUs report `Application: Klipper`.

### 3.3 Linux Host MCU (`klipper-mcu.service`) — FLASH THIRD
Build with `CONFIG_MACH_LINUX=y`, install `klipper-mcu.service`, `make flash`, enable & start `klipper-mcu.service`, and verify `/tmp/klipper_host_mcu` exists.

---

## Phase 4: Adapt `printer.cfg` for Mainline Klipper (+ Optional `# DTG` Tuning)

Apply these **mandatory Mainline + Wingman compatibility updates** to `~/printer_data/config/printer.cfg` (preserving any existing `SAVE_CONFIG` block):

1. **Update CAN UUIDs:** Put the new hardware UUIDs into `[mcu]` and `[mcu extra_mcu]` (and `chamber_hot.cfg` `[mcu hot_mcu]` if present).
2. **Disable incompatible Sovol includes:** Comment out `[include buffer_stepper.cfg]`, `[include plr.cfg]`, `[include moonraker_obico_macros.cfg]`, and `[z_offset_calibration]` (Mainline Klipper has no `z_offset_calibration` or Sovol `buffer_stepper`).
3. **Configure `[probe_eddy_current eddy]` with Software I2C (CRITICAL Mainline Gotcha!):**
   > [!IMPORTANT]
   > Mainline Klipper `v0.14.0`'s STM32F103 hardware `i2c2` driver fails with `MCU 'extra_mcu' I2C request to addr 42 reports error START_NACK` on Sovol's `MINI-ZJB-V1.0` toolhead board. **You MUST use software I2C on `PB10`/`PB11`:**
   ```ini
   [probe_eddy_current eddy]
   sensor_type: ldc1612 # UK
   max_sensor_hz: 6031173 # UK
   descend_z: 2.0 # UK
   i2c_mcu: extra_mcu # UK
   i2c_software_scl_pin: extra_mcu:PB10 # UK
   i2c_software_sda_pin: extra_mcu:PB11 # UK
   x_offset: -19.8
   y_offset: -0.75
   speed: 5
   sample_retract_dist: 5.0
   samples_tolerance: 0.0095
   samples_tolerance_retries: 10
   ```
4. **Toolhead board thermal protection (required by Wingman):**
   ```ini
   [temperature_sensor Toolhead_Temp]
   sensor_type: temperature_mcu
   sensor_mcu: extra_mcu
   min_temp: 0 # UK
   max_temp: 100 # UK
   ```
5. **Required Mainline/Wingman limits:**
   - `[stepper_z] position_min: -10` (allows negative Z travel during `EddyTap` contact)
   - `[idle_timeout] gcode: _IDLE_TIMEOUT` and `timeout: 7200` (2 hours — covers heat soaks & `M600`)
   - `[extruder] nozzle_diameter:` set to `0.400` or `0.600` per Question 3 (and ensure no `hold_current` under `[tmc2209 extruder]` so Wingman's `head_warm` works!)
   - Ensure `[homing_override]` in `printer.cfg` uses clean Mainline homing (`G28 X` / `G28 Y` / `G0 X271 Y251` / `G28 Z` / `G0 Z10`) — no `M9928` or `Z_OFFSET_CALIBRATION`.
6. **Apply Brian Dreger's Tuning (`# DTG`) ONLY IF the user chose Option A (or selected items in Option C) in Step 0:**
   - Tag every applied Dreger setting with `# DTG`!
   - If the user chose **Option B**, leave all existing motion, stepper current, QGL, mesh, and bed `max_power` settings untouched.

---

## Phase 5: Install Wingman Mainline (`0.9.0-mainline`) + Reversible Toggle + Optional `UK_Macros.cfg`

Clone or fetch files from `https://github.com/waynebronikowski/Wingman-SV08-Max-Mainline-Unofficial` (branch `mainline-klipper`):

1. **Install Klipper Python extras:**
   - Copy `source/sv08max_print.py` → `~/klipper/klippy/extras/sv08max_print.py`
   - Copy `source/sv08max_chamber.py` → `~/klipper/klippy/extras/sv08max_chamber.py`
   - Copy `source/wingman_toggle.py` → `~/wingman_toggle.py` (`chmod +x ~/wingman_toggle.py`)
2. **Create reversible mode layout under `~/printer_data/config/`:**
   - `Wingman/SV08Max_Print.cfg` (from `source/SV08Max_Print_Mainline.cfg`; set `nozzle_touch_temp` per Question 3)
   - `Wingman/SV08Max_Macros_Mainline.cfg` (from `source/SV08Max_Macros_Mainline.cfg`)
   - `Wingman/mode_wingman.cfg`:
     ```ini
     [include ./SV08Max_Print.cfg]
     [include ./SV08Max_Macros_Mainline.cfg]
     ```
   - `DEX3D/mode_base.cfg`: clean non-Wingman Mainline fallback macros accepting the **exact same** OrcaSlicer `START_PRINT` parameters so toggling `WINGMAN_OFF` never requires changing slicer profiles!
   - `active_mode.cfg`: `[include ./Wingman/mode_wingman.cfg]`
   - `Wingman_Toggle.cfg`: defines `[gcode_shell_command _wingman_on/_off/_status]` and `WINGMAN_ON`, `WINGMAN_OFF`, `WINGMAN_STATUS`.
   - `My_Macros.cfg`: shared `[force_move]`, `[respond]`, `clear_plr` (`command: true`), `SAVE_LAST_FILE`, `clear_last_file`, `QUERY_PROBE` stub (silences Mainsail/OrcaSlicer errors on Mainline `[probe_eddy_current]`), plus optional `PRESENT_TOOLHEAD` (`X251 Y24 Z200`, `# UK`) if user requested it.
   - **If user opted in to `UK_Macros.cfg` (Question 5):** copy `source/UK_Macros.cfg` → `~/printer_data/config/UK_Macros.cfg` and include it in `printer.cfg` under a `# UK` comment line.
3. **Update includes at the top of `printer.cfg`:**
   Replace `[include Macro.cfg]` with:
   ```ini
   # UK — Unofficial Klipper Mainline Wingman includes
   [include ./active_mode.cfg]
   [include ./Wingman_Toggle.cfg]
   [include ./My_Macros.cfg]
   [include ./UK_Macros.cfg]
   ```
4. **Verify `bed_mesh.py` hash for `mesh_follow_step: 0.005`:**
   - Run `sha256sum ~/klipper/klippy/extras/bed_mesh.py`.
   - If the user is on a newer Mainline Klipper commit whose `bed_mesh.py` SHA-256 differs from `8fd78574...`, verify `MoveSplitter.split_delta_z` still behaves identically (around line 1259–1303) before optionally adding that hash to `FOLLOW_FILES` — otherwise Wingman safely falls back to Klipper's `0.010 mm` step with a clear notice.
5. **Cold Bench Verification (Zero Motion, Zero Heat!):**
   - `sudo systemctl restart klipper` (required to load new Python extras; follow with `FIRMWARE_RESTART` if MCUs report shutdown).
   - Confirm `webhooks.state == "ready"` and `configfile.warnings == []`.
   - Run `SVMAX_SETTINGS` → confirm `0.9.0-mainline`, `Toolhead_Temp` protection active (`100 °C / 95 °C / 96 °C`), `Mainline EddyTap native TapBestFit contact`, and `mesh_follow_step: 0.005 mm` active.
   - Test `WINGMAN_OFF` → verify `ready` & `sv08max_print` unloaded → test `WINGMAN_ON` → verify `ready` & Wingman badge restored.

---

## Phase 6: Supervised Hardware Calibration & First Print (Human-in-the-Loop!)

> [!CAUTION]
> **Keep a hand on Emergency Stop for every step below.** Never run these unattended.

1. **Eddy Drive Current (~20 mm above bed):**
   ```gcode
   G28 X Y
   SET_KINEMATIC_POSITION Z=100
   G90
   G1 X250 Y250 F6000
   ```
   Jog Z until nozzle is **~20 mm above the bed**, then run:
   ```gcode
   LDC_CALIBRATE_DRIVE_CURRENT CHIP=eddy
   SAVE_CONFIG
   ```
2. **Eddy Height Curve (MUST start 10–15 mm ABOVE bed & move strictly DOWN with `TESTZ`):**
   Re-center at ~10–15 mm above the bed (`G28 X Y` → `SET_KINEMATIC_POSITION Z=100` → `G1 X250 Y250 F6000`), then:
   ```gcode
   PROBE_EDDY_CURRENT_CALIBRATE CHIP=eddy
   ```
   Use **only `TESTZ`** commands (`TESTZ Z=-5`, `TESTZ Z=-1`, `TESTZ Z=-0.1`) to lower the nozzle onto a sheet of paper until light drag, click **`ACCEPT`**, verify `Total frequency range: ... Hz` prints, then run **`SAVE_CONFIG`**. Confirm `descend_z: 2.0` is below the top Z entry of `calibrate =`.
3. **Verify `G28` & Calibrate Mainline `EddyTap` (clean cold nozzle tip):**
   ```gcode
   G28
   QUAD_GANTRY_LEVEL
   G28 Z
   G90
   G0 X250 Y250 Z5 F3000
   PROBE_EDDY_CURRENT_TAP_CALIBRATE TAP=guess
   PROBE_EDDY_CURRENT_TAP_CALIBRATE TAP=refine
   PROBE_EDDY_CURRENT_TAP_CALIBRATE TAP=verify
   SAVE_CONFIG
   ```
4. **PID Tune & Input Shaper:**
   ```gcode
   PID_CALIBRATE HEATER=extruder TARGET=250
   SAVE_CONFIG
   PID_CALIBRATE HEATER=heater_bed TARGET=60
   SAVE_CONFIG
   G28
   QUAD_GANTRY_LEVEL
   G28 Z
   SHAPER_CALIBRATE
   SAVE_CONFIG
   ```
5. **Nozzle Growth Calibration (~15 min):**
   Unload filament, heat to `270 °C` to purge ooze, clean tip, let cool, keep bed steady (fully cold OR held steady at `60 °C` for 5+ min), then:
   ```gcode
   G28
   NOZZLE_GROWTH_CALIBRATE
   ```
   *(Auto-saves to `sv08max_state.json`; no `SAVE_CONFIG` needed.)*
6. **Configure OrcaSlicer (or PrusaSlicer) & Run Supervised First PLA Test Print:**
   - **Machine start G-code (replace entire box; keep `START_PRINT` on one line):**
     ```gcode
     M104 S0
     M140 S0
     START_PRINT BED_TEMP=[bed_temperature_initial_layer_single] EXTRUDER_TEMP=[nozzle_temperature_initial_layer] CHAMBER_TEMP=[chamber_temperature] X0={first_layer_print_min[0]} Y0={first_layer_print_min[1]} X1={first_layer_print_max[0]} Y1={first_layer_print_max[1]}
     SET_PRINT_STATS_INFO TOTAL_LAYER=[total_layer_count]
     ```
   - **Machine end G-code:** `END_PRINT` | **Pause G-code:** `PAUSE` | **Layer change G-code:** `SET_PRINT_STATS_INFO CURRENT_LAYER={layer_num + 1}`
   - **Filament tab:** Chamber temp `0` (unless chamber heater enabled), leave **"Activate temperature control" unticked**.
   - Load filament, print a small PLA test cube/square, supervise `CLEAN_NOZZLE` silicone wipe alignment, Touch Check, QGL, adaptive mesh, 11-tap Zero Check, front-right Prime Blob (`X495 Y1`), and first layer.
   - If you tweak squish live (`-0.01 mm` clicks in Mainsail), click Mainsail's Z-offset **Save** button (or run `Z_OFFSET_SAVE`). Peel off the prime blob & wipe line after every print!

---

## Optional Snippet: `PRESENT_TOOLHEAD` (`# UK`)

If you want a standalone front-center maintenance park macro in `My_Macros.cfg` (`X251 Y24 Z200`):

```ini
# UK
[gcode_macro PRESENT_TOOLHEAD]
description: Park toolhead at front-center for maintenance (X251 Y24 Z200) # UK
gcode:
    {% if printer.print_stats.state == "printing" %}
      RESPOND TYPE=error MSG="PRESENT_TOOLHEAD blocked while printing!"
    {% else %}
      {% set x = params.X|default(251)|float %}
      {% set y = params.Y|default(24)|float %}
      {% set z = params.Z|default(200)|float %}
      {% set speed = (params.SPEED|default(60)|float) * 60 %}
      {% set max_z = printer.toolhead.axis_maximum.z|float - 5 %}
      {% if z > max_z %}{% set z = max_z %}{% endif %}
      {% if "xyz" not in printer.toolhead.homed_axes %}
        M117 Homing...
        G28
      {% endif %}
      SAVE_GCODE_STATE NAME=present_toolhead_state
      G90
      {% if printer.toolhead.position.z < z %}
        G0 Z{z} F900
        G0 X{x} Y{y} F{speed}
      {% else %}
        G0 X{x} Y{y} F{speed}
        G0 Z{z} F900
      {% endif %}
      M400
      RESTORE_GCODE_STATE NAME=present_toolhead_state
      M117 Toolhead presented
    {% endif %}
```
