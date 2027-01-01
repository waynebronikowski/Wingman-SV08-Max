# Wingman-SV08-Max — Modifications, Errors & Field Notes for Brian Dreger

Complete engineering log of every error encountered, whether it affects **Sovol 2.1.9, Mainline Klipper `v0.14.0`, or Both**, its verified root cause, the exact code/config change made, and the rationale behind each change.

Tested on Sovol SV08 Max (`M01`, hybrid SV08 Zero ceramic toolhead + Max dual part-cooling fan, **Mainline Klipper `v0.14.0-20-g57330fa0a`**, **OrcaSlicer**).

Repository branch: `https://github.com/waynebronikowski/Wingman-SV08-Max-Mainline-Unofficial/tree/mainline-klipper` *(renamed from `Wingman-SV08-Max` at Brian Dreger's request so users never mix up the official Sovol 2.1.9 repo and this unofficial Mainline Klipper beta port)*

---

## Quick-Scan Summary of Errors & Scope

| # | Error | Applies To | Root Cause | Fix |
|---|---|---|---|---|
| **1** | `OLD MACRO FILE` on `0.9.0-mainline` | **Both** *(triggered by fork suffix; upstream regex affects any semver suffix)* | `$` anchor in `_old_macros()` regex rejects `-suffix` tags | Allow optional `-[a-zA-Z0-9._-]+` suffix in `_old_macros()` |
| **2** | `Toolhead_Temp` missing `max_temp` | **Mainline / Manual installs only** *(Ground Crew adds it on Sovol 2.1.9)* | Stock `[temperature_sensor Toolhead_Temp]` omits `min_temp`/`max_temp` | Add `min_temp: 0` & `max_temp: 100` in `printer.cfg` |
| **3** | `NOZZLE_GROWTH_CALIBRATE` aborted at `252.0 °C` | **Both (Sovol 2.1.9 & Mainline Klipper)** | `_growth_heat_to()` exits on first sample within `±1 °C` before PID step overshoot settles | Wait 5 consecutive seconds within `±1.0 °C` before starting `_growth_hold()` |
| **4** | `Communication timeout during homing` | **Mainline Klipper only** *(STM32F103 `i2c_software` requirement)* | Mainline `v0.14.0` `i2c_bus: i2c2` fails with `START_NACK` on `extra_mcu` (`addr 42`), forcing bit-banged software I2C @ 400 Hz (~93% CPU on `STM32F103`) | Kept `i2c_software_scl_pin`/`sda_pin` (required on Mainline `STM32F103`); transient timeout clears on retry |
| **5** | Soak stopped: `out of range at Z1.5?` | **Both** *(more likely on Mainline due to stricter calibration noise cutoff)* | Coil drift (`+0.79 mm` at 60 °C) crossed truncated `2.66 mm` calibration ceiling | Lower `soak_z: 1.5 -> 1.0` (+0.50 mm headroom) + recalibrate on clean hardware `i2c2` |

---

## 1. Errors Encountered, Root Causes & Fixes (Chronological)

### Error 1 — Startup Rejected `0.9.0-mainline` Macro Version
- **Applies to:** **Both (Sovol 2.1.9 & Mainline Klipper)** — triggered here because this fork uses a `-mainline` semver suffix, but the exact same regex in upstream `sv08max_print.py` would reject *any* suffixed release tag (e.g. `0.9.1-rc1`, `0.9.0-beta`) on Sovol 2.1.9 too.
- **Exact error received:**
  ```text
  OLD MACRO FILE: the macros loaded are 0.9.0-mainline, from before the files were renamed, and do not work with sv08max_print 0.9.0-mainline.
  ```
- **Root cause:** `_old_macros()` in `source/sv08max_print.py` (line 950) matched version strings with `re.match(r'\d+\.\d+\.\d+$', version)`, whose `$` anchor rejected semver suffixes like `-mainline` even though the numeric version was `0.9.0`.
- **Change made:** Relaxed the regex in `_old_macros()` to `re.match(r'\d+\.\d+\.\d+(-[a-zA-Z0-9._-]+)?$', version)`.
- **Why:** Allows pre-release, fork, or platform-tagged semver strings (`0.9.0-mainline`, `0.9.1-rc1`, etc.) while still strictly rejecting pre-rename `P2.14.0` macro files.

---

### Error 2 — `Toolhead_Temp` Preflight Warning on Mainline `printer.cfg`
- **Applies to:** **Mainline Klipper / Manual installs only** — would **not** trigger on Sovol 2.1.9 installed via Ground Crew (Ground Crew injects `min_temp: 0` / `max_temp: 100` automatically), but triggers on any manual or Mainline install using Sovol's stock `[temperature_sensor Toolhead_Temp]` block.
- **Exact error/warning received in `SVMAX_SETTINGS`:**
  ```text
  toolhead board (temperature_sensor Toolhead_Temp): NO VALID READING: [temperature_sensor Toolhead_Temp] has no usable max_temp: add min_temp: 0 and max_temp: 100 to it in printer.cfg
  ```
- **Root cause:** Sovol's stock `[temperature_sensor Toolhead_Temp]` block omits explicit `min_temp` and `max_temp` keys, which Wingman's `_toolhead_limit()` requires to calculate its `95 °C` warn / `96 °C` chamber-off margins.
- **Change made:** Added `min_temp: 0` and `max_temp: 100` to `[temperature_sensor Toolhead_Temp]` in `printer.cfg`.
- **Why:** Enables Wingman's toolhead board thermal protection cleanly without lowering or disabling any safety checks (`shutdown 100 °C / warning 95 °C / chamber heat-off 96 °C`).

---

### Error 3 — `NOZZLE_GROWTH_CALIBRATE` Aborted on 250 °C Ramp Overshoot
- **Applies to:** **Both (Sovol 2.1.9 & Mainline Klipper)** — this is pure Wingman Python logic in `_growth_heat_to()`, independent of Klipper version. It would trigger identically on **Sovol 2.1.9** on any low-thermal-mass / fast-ramping hotend (such as an SV08 Zero ceramic head, high-wattage aftermarket heater, or lively PID tune) jumping from `130 °C` to `250 °C`.
- **Exact error received (twice — both before and after 250 °C PID tuning):**
  ```text
  Holding 250 C for 60 s
  Nozzle at 252.2 C during the hold (wanted 250 +-2 C). Nothing saved.
  ```
  *(and after PID tuning at 250 °C: `Nozzle at 252.0 C during the hold (wanted 250 +-2 C). Nothing saved.`)*
- **Root cause:** On a lightweight ceramic hotend ramping at `+2.5 to +3.0 °C/s` during the `130 °C -> 250 °C` step, `_growth_heat_to()` in `source/sv08max_print.py` (line 4247) exited the *instant* a single sample crossed `249.0 °C` (`if abs(cur - temp) <= 1.: break`). Because the heater still had upward momentum at `249.6 °C`, its normal ~3-second PID step overshoot peaked briefly at `252.0–252.3 °C` right after `_growth_hold()` began enforcing `GROWTH_TEMP_BAND = ±2.0 °C`.
- **Change made (`source/sv08max_print.py`, commit `6d3e8b5`):** Updated `_growth_heat_to()` to require the extruder temperature to remain within `±1.0 °C` of target for **5 continuous seconds** (`settled_since`) before returning to start `_growth_hold()`.
- **Why:** Preserves every existing safety check (`GROWTH_HEAT_TIMEOUT`, manual target-change abort, shutdown check, and the strict `±2.0 °C` hold/touch band) while letting normal PID step overshoot finish before the 60-second thermal-soak hold begins — which also produces a cleaner, more settled 60 s measurement window.
- **Verified result:** Immediately passed **all 4 sets on Try 1 of 11** with sub-10 µm spreads (`0.0075`, `0.0089`, `0.0075`, `0.0045 mm`) and approved **`0.0881 mm / 100 °C`** (Pair 1 `0.0747` vs Pair 2 `0.0881`, diff `0.0134` ≤ `0.015`).

---

### Error 4 — `Communication timeout during homing` on First `START_PRINT` (and Hardware `i2c2` `START_NACK`)
- **Applies to:** **Mainline Klipper only** — would **not** trigger on stock Sovol 2.1.9 (Sovol's fork runs hardware `i2c_bus: i2c2` cleanly on `extra_mcu`).
- **Exact error received:**
  ```text
  !! Error during homing probe: Communication timeout during homing
  !! Print start stopped: Error during homing probe: Communication timeout during homing. Bed, hotend and chamber heat are off. Z is no longer trusted: home (G28) before moving the toolhead.
  ```
- **Root cause:** `klippy.log` `Stats` proved the CAN bus itself had **zero errors** (`canstat_extra_mcu: rx_error=0 tx_error=0 tx_retries=0`, `bytes_retransmit=0`), **but `extra_mcu` (`STM32F103` @ 72 MHz) was CPU-pegged at ~93%+ (`mcu_awake=0.934`, `mcu_task_avg=916 µs`)** whenever `LDC1612` streamed at 400 Hz over **bit-banged software I2C** (`i2c_software_scl_pin: extra_mcu:PB10`, `i2c_software_sda_pin: extra_mcu:PB11`). That occasionally starved `extra_mcu`'s `trsync` homing heartbeat (`~25 ms` timeout).
- **Hardware `i2c2` test result:** Switching `[probe_eddy_current eddy]` to hardware `i2c_bus: i2c2` on Mainline `v0.14.0` immediately failed on the first `G28` with:
  ```text
  MCU 'extra_mcu' I2C request to addr 42 reports error START_NACK
  ```
  This confirmed experimentally why Mainline Klipper on Sovol's `MINI-ZJB-V1.0` (`STM32F103`) toolhead board *requires* software I2C (`PB10`/`PB11`) — Mainline's STM32F103 hardware `i2c2` driver hits `START_NACK` talking to the LDC1612 (`0x2A`).
- **Change made & why:** Reverted M01 cleanly to `i2c_software_scl_pin: extra_mcu:PB10` / `i2c_software_sda_pin: extra_mcu:PB11` so LDC1612 communication works reliably on Mainline `v0.14.0`. *(Note: Wingman's abort safety sequence handled the transient homing timeout flawlessly — turned all heaters off and set `park_blocked` so Z couldn't move blindly — and the retry homed cleanly.)*

---

### Error 5 — Adaptive Heat Soak Stopped at Minute 20.2 (`out of range at Z1.5?`)
- **Applies to:** **Both (Sovol 2.1.9 & Mainline Klipper)** — can happen on *either* Klipper whenever an Eddy coil's calibration table has a low upper ceiling (or high warm-up drift pushes the reading past the end of `calibrate`), though it is **more likely on Mainline Klipper `v0.14.0`** because Mainline's stricter `validate_calibration_data()` MAD noise filter truncates the calibration curve early when noise is elevated (e.g., from software I2C or low `reg_drive_current`).
- **Exact error received:**
  ```text
  // Heat soak 19 min: Z drift +19 nm/s, moved +787 um
  // Heat soak 20 min: Z drift +68 nm/s, moved +790 um
  !! Print start stopped: Heat soak stopped after 20.2 min: no eddy readings for 10 s (out of range at Z1.5?). Bed, hotend and chamber heat are off.
  ```
- **Root cause:** Verified in `sv08max_session_20270101_112400.csv` and `printer.cfg`:
  1. During initial calibration under noisy software I2C + `reg_drive_current = 13`, Mainline Klipper trimmed M01's `calibrate` table at `3.09 mm`, which later shifted down `-0.43 mm` so the table's valid ceiling was **`2.660 mm`** (not `4.05 mm`).
  2. Parked at `soak_z: 1.5`, the Eddy probe drifted **`+0.790 mm`** during the cold-to-60 °C soak (`1.867 mm -> 2.656 mm`) and crossed **`2.660 mm`**, causing Klipper's `apply_calibration()` to return `OUT_OF_RANGE` (`999.9`) for 10 seconds straight.
  3. At `board = 60.2 °C`, `reg_drive_current = 13` also began logging `eddy: Amplitude Low/High warning (1)`.
- **Change made:** Lowered `soak_z: 1.5` -> **`soak_z: 1.0`** in `SV08Max_Print_Mainline.cfg` (within Wingman's documented `1–10 mm` range), and queued a fresh Eddy height-curve calibration under hardware `i2c2` so the table spans the full `0–4.0 mm` range.
- **Why:** Moving `soak_z` from `1.5` to `1.0 mm` immediately adds **`+0.50 mm` of upward drift headroom** before hitting the top of any shorter Eddy calibration table, preventing false mid-soak aborts (especially on `100–105 °C` ABS/ASA soaks).

---

## 2. Mainline Klipper `v0.14.0` Port Changes (`0.9.0-mainline`)

*All items in Section 2 are **Mainline Klipper specific** (written to be backwards-compatible so Sovol 2.1.9 behavior remains intact).*

**Architecture summary:**
- **Zero changes to Klipper core files.**
- **`source/sv08max_chamber.py` required ZERO modifications** (100% Mainline-compatible out of the box).
- Mainline `v0.14.0` `probe_eddy_current.py` already matches Wingman's core APIs (`probe.add_client(cb)` 3-tuple stream, `probe.start_probe_session(cmd)` `METHOD=scan` for `PRIME_BLOB`, `bed_mesh.py` `MoveSplitter.split_delta_z` for `mesh_follow_step: 0.005`, and native `EddyTap` `METHOD=tap` + `TapBestFit`).

### Surgical Changes in `source/sv08max_print.py`
1. **`VERSION` & `FOLLOW_FILES`:** Tagged `0.9.0-mainline` and whitelisted Mainline `v0.14.0-20-g57330fa0a` `bed_mesh.py` SHA-256 (`8fd78574bf991035086a36f17c22886bff09c45a525ce4fe359db6f7c044ea60`). **Why:** Unlocks `mesh_follow_step: 0.005` on verified Mainline `bed_mesh.py` (confirmed active at startup).
2. **Mainline `EddyTap` helpers (`_has_mainline_tap`, `_has_contact_probe`, `_probe_is_calibrated`, `_tap_once`):** Wrap `eddy.eddy_tap_session` (`METHOD=tap`, `SAMPLES=1`, `SAMPLE_RETRACT_DIST=...`) and check `eddy.calibration.cal_freqs` when `probe.get_status()` omits `is_calibrated`. **Why:** Mainline `PrinterEddyProbe` has no `run_contact_probe()` or `is_calibrated` status key; this cleanly abstracts both Sovol 2.1.9 and Mainline `v0.14.0`.
3. **Touch-off without `[z_offset_calibration]` (`touch_xy`, `_mainline_touch_off`):** Added `touch_xy: 250, 251` config fallback and native 2–3 tap `_mainline_touch_off()` at the rotated spot within `touch_spot_radius`. **Why:** Mainline has no Sovol `Z_OFFSET_CALIBRATION` module; this preserves PEI wear rotation and `self.touch_spot` tracking natively.
4. **Adaptive bed mesh (`_mesh`):** Removed Sovol-only `PGP=0` parameter on Mainline (`BED_MESH_CALIBRATE_BASE ADAPTIVE=1 ADAPTIVE_MARGIN=%.1f METHOD=rapid_scan`). **Why:** Mainline `BED_MESH_CALIBRATE` rejects unknown parameter `PGP`.
5. **Touch & Go (`_zero_check`, `_zero_touch`, `zero_fix_max`):** Uses `pos[2]` (`TapBestFit` contact Z) directly with `room = 0.0`, skips redundant extra lift (since Mainline `EddyTap.run_probe()` already retracts by `SAMPLE_RETRACT_DIST`), and adds configurable `zero_fix_max` (default `0.50 mm` on Mainline vs `0.15 mm` on Sovol). **Why:** Mainline `EddyTap` already returns exact fitted contact Z without Sovol's `-0.2 mm` stop delay; `0.50 mm` limit absorbs normal cold-to-hot Eddy coil drift during `G28 Z` while still blocking crashes/dirty nozzles.
6. **Unified contact guards & `SVMAX_SETTINGS`:** Updated `_touch_values()`, `_touch_check()`, `NOZZLE_GROWTH_CALIBRATE`, `_drift_preflight()`, and `SVMAX_SETTINGS` to support Mainline `EddyTap`. **Why:** Enables every Wingman command and diagnostic cleanly on Mainline without losing Sovol 2.1.9 compatibility.

### Supporting Mainline Files Added
- **`source/SV08Max_Print_Mainline.cfg`:** `0.9.0-mainline` config (`touch_xy: 250, 251`, `zero_fix_max: 0.50`, `nozzle_touch_temp: 130`, `soak_z: 1.0`, `mesh_follow_step: 0.005`).
- **`source/SV08Max_Macros_Mainline.cfg`:** Mainline port of `SV08Max_Macros.cfg` (removes Sovol-only `G28`/`M9928` wrapper, `Z_OFFSET_CALIBRATION`, `PGP=0`, and `RUN_PROBE_VIR_CONTACT`; uses Mainline silicone-pad `CLEAN_NOZZLE` at `X=-8, Y=190..236, Z=0.3`).
- **`source/wingman_toggle.py`:** Safe atomic `WINGMAN_ON` / `WINGMAN_OFF` / `WINGMAN_STATUS` mode switcher replacing GroundCrew on Mainline (refuses while printing or hot, toggles Mainsail topbar badge, preserves `printer.cfg` & `SAVE_CONFIG` untouched).

---

## 3. OrcaSlicer & First End-to-End Mainline Print Validation *(Applies to Both Sovol 2.1.9 & Mainline Klipper)*

- **Guide §6.5 OrcaSlicer 4-line Start G-code verified working end-to-end:**
  `START_PRINT BED_TEMP=[bed_temperature_initial_layer_single] EXTRUDER_TEMP=[nozzle_temperature_initial_layer] CHAMBER_TEMP=[chamber_temperature] X0={first_layer_print_min[0]} Y0={first_layer_print_min[1]} X1={first_layer_print_max[0]} Y1={first_layer_print_max[1]}` expanded cleanly to real coordinates (`bed 60 C, hotend 220 C, chamber off, soak on with touch check, first layer X9-111 Y9-111`).
- **First full Mainline `v0.14.0` + OrcaSlicer PLA print completed cleanly (`Finish Print!`, zero errors, zero babystepping):**
  - **Adaptive soak (at `Z1.0`):** settled to `-17 nm/s` (`+529 µm` total movement).
  - **Touch Check (Mainline `EddyTap`):** Set 1 `-0.1394 mm` (`11 µm` spread), Set 2 `-0.1483 mm` (`14 µm` spread) → **`+9 µm` in 5.0 min** (limit `15 µm`) — passed on first pair!
  - **Touch-Off (Mainline `EddyTap`):** rotated cleanly to `X251.7 Y269.7`.
  - **QGL + Adaptive Rapid Mesh:** QGL converged to **`0.0061 mm`** (`4/5` retries); adaptive rapid scan meshed `17×16` over `[13, 15] -> [140, 140]`.
  - **Touch & Go 11-tap Zero Check (Mainline `EddyTap`):** at `X137.9 Y137.9`, **middle 7 of 11 touches agreed within `4 µm` (`0.004 mm`)**! Applied `+0.111 mm` zero check + `+0.004 mm` nozzle growth (`0.0881 mm / 100 °C`) = **`+0.116 mm`** total Z offset (`+0.000 mm` saved babystep).
  - **Prime Blob:** probed corner (`+0.230 mm` from mesh), dropped cleanly at `X495 Y1` + wipe line, printed test cube cleanly to completion.

---

## 4. Companion Macros Kept Alongside Wingman (`source/UK_Macros.cfg`, tagged `# UK`)

Shared across both `WINGMAN_ON` and `WINGMAN_OFF` modes (and standardized across our 3-printer SV08 Max fleet; custom settings tagged `# UK`, Dreger tuning guide settings tagged `# DTG`):

### A. `UK_HEATSOAK` (`+1 °C` every `30 s`, zero-motion, Mainsail popup menu)
- **What it does:** Opens a Mainsail prompt (`TPU 50 °C`, `PLA 60 °C`, `PETG 80 °C`, `ABS/ASA 100 °C`, `UK Cooldown`, `Cancel`) and ramps the 500×500 mm bed slowly from live temperature in **`+1 °C` steps every `30 s`** (`2.0 °C/min`), keeping hotend & fans off, throttling console output to every `5 °C`, then holding 10 minutes at target and reporting `HEATSOAK COMPLETE`.
- **Why we added it & why it is designed this way:**
  1. **Named `UK_HEATSOAK`:** Prevents macro name collision with Wingman's adaptive `HEAT_SOAK`, letting both coexist cleanly (and keeping button names consistent across all 3 SV08 Maxes).
  2. **100% zero-motion (no `G28` / centering):** We often place a spool of filament directly on the 500 mm bed to dry it while heat-soaking — homing or moving to `Z50` would collide with a spool on the plate.
  3. **Gentle thermal ramp (`+1 °C / 30 s`) & dramatically lower AC electrical draw:** Eliminates center-to-edge thermal shock on the 500 mm aluminum bed, avoids PID sawtooth spikes on the AC SSR, stays well under Klipper's `5 °C` `[verify_heater]` hysteresis, and pre-expands the bed before pressing Print (so Wingman's adaptive soak afterwards finishes faster).
     - **Measured on M01 (`1300 W` AC bed, `47 -> 60 °C` ramp):** averaged **`30.4%` PWM (~395 W / ~3.6 A)** with a brief peak of **`53.0%` (~690 W / ~6.0 A)** — never even approaching the `0.8` (`~1040 W`) or stock `1.0` (`~1300 W`) ceiling.
     - **Multi-printer 15 A circuit safety:** Keeps two SV08 Maxes ramping simultaneously around **~800–1100 W (~7–9 A)** average (well under the 15 A / 1800 W breaker limit and 12 A / 1440 W NEC continuous limit), making it practical to run two SV08 Maxes on a single 15 A circuit without tripping the breaker (as long as cold direct starts are staggered and two active chamber heaters aren't run simultaneously on the same 15 A circuit).
  4. **Safe cancellation hook:** `SV08Max_Print_Mainline.cfg`'s `START_PRINT` automatically stops `[delayed_gcode _UK_HEATSOAK_RAMP]` before calling `_SVMAX_PRINT_START` so a running stepped soak never fights Wingman's print start.

### B. `UK_COOLDOWN`
- **What it does:** Immediately cancels any active `_UK_HEATSOAK_RAMP` timer, turns off all heaters (`TURN_OFF_HEATERS`), turns off part cooling fans (`M107`), and updates display status.
- **Why:** Single-click safe abort/cooldown button accessible from both the Mainsail dashboard and the `UK_HEATSOAK` popup footer without risking a delayed ramp timer turning the bed back on later.

### C. `UK_PRESENT_TOOLHEAD` (`X251 Y24 Z200`, in `source/UK_Macros.cfg`)
- **What it does:** Blocks itself while printing, auto-homes if needed, lifts Z first when below target height, and parks the toolhead front-center at `X251 Y24 Z200` (customizable `X`/`Y`/`Z`/`SPEED`) for loading filament, manually cleaning or swapping the nozzle, and general maintenance.
- **Why:** Convenient standalone toolhead-park macro consistent across all three SV08 Maxes with a comfortable `Z=200 mm` working clearance.

---

*(Updated live as M01 completes full end-to-end PLA & ABS/ASA test prints.)*
