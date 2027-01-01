# Wingman-SV08-Max — Modifications & Field Notes for Brian Dreger

Running log of all modifications, upstream edge-case fixes, Mainline Klipper `v0.14.0` port changes, and OrcaSlicer / hardware validation results from testing **`Wingman-SV08-Max` (`0.9.0-mainline`)** on Sovol SV08 Max (`M01`, hybrid SV08 Zero ceramic toolhead + Max dual part-cooling fan + Mainline Klipper `v0.14.0-20-g57330fa0a`).

Repository branch: `https://github.com/waynebronikowski/Wingman-SV08-Max/tree/mainline-klipper`

---

## 1. Upstream Edge-Case Fixes (Relevant to Stock Sovol 2.1.9 & Mainline Alike)

### A. `_growth_heat_to()` Fast-Hotend PID Overshoot Fix (`source/sv08max_print.py`, commit `6d3e8b5`)
- **Symptom:** During `NOZZLE_GROWTH_CALIBRATE` on the `130 °C -> 250 °C` ramp, the lightweight SV08 Zero ceramic hotend (tuned with `PID_CALIBRATE HEATER=extruder TARGET=250`, `Kp=19.449, Ki=2.494, Kd=37.924`) crossed `249.6 °C` while climbing at ~2–3 °C/s. `_growth_heat_to()` broke immediately on the first sample within `±1.0 °C`, and `_growth_hold()` immediately aborted 3 seconds later when the normal initial PID overshoot briefly touched `252.0–252.3 °C` (just `0.0–0.3 °C` past `GROWTH_TEMP_BAND = 2.0 °C`).
- **Fix:** Require the nozzle to stay within `±1.0 °C` for **5 consecutive seconds** inside `_growth_heat_to()` before entering `_growth_hold()`. Keeps `GROWTH_HEAT_TIMEOUT`, target-change checks, and the strict `±2.0 °C` hold/touch band completely intact while letting fast ceramic hotends settle cleanly.
- **Result after fix:** Full `NOZZLE_GROWTH_CALIBRATE` passed on **Try 1 of 11 for all 4 sets**:
  - Pair 1, 130 °C: median `0.2034 mm`, spread `0.0075 mm`
  - Pair 1, 250 °C: median `0.2931 mm`, spread `0.0089 mm`
  - Pair 2, 130 °C: median `0.1801 mm`, spread `0.0075 mm`
  - Pair 2, 250 °C: median `0.2858 mm`, spread `0.0045 mm`
  - **Approved growth:** **`0.0881 mm / 100 °C`** (Pair 1 `0.0747` vs Pair 2 `0.0881`, diff `0.0134` ≤ `0.015`).

### B. `_old_macros()` Version Regex (`source/sv08max_print.py`, commit `582b9fc`)
- **Finding:** `re.match(r'\d+\.\d+\.\d+$', version)` rejected semver pre-release/port suffixes like `0.9.0-mainline`.
- **Fix:** Relaxed to `re.match(r'\d+\.\d+\.\d+(-[a-zA-Z0-9._-]+)?$', version)` (still rejects pre-rename `P2.14.0` files).

---

## 2. Mainline Klipper `v0.14.0` Port (`0.9.0-mainline`)

**Key architectural findings:**
- **Zero changes to Klipper core files.**
- **`source/sv08max_chamber.py` required ZERO modifications** (100% Mainline-compatible out of the box).
- Mainline `v0.14.0` `probe_eddy_current.py` already matches Wingman's core interfaces:
  - `probe.add_client(cb)` streams `(samp_time, freq, zpos)` tuples identically.
  - `probe.start_probe_session(cmd)` with `METHOD=scan` / `SAMPLE_TIME=0.5` works verbatim for `PRIME_BLOB`.
  - `bed_mesh.py` `MoveSplitter.split_delta_z` still works identically for `mesh_follow_step: 0.005`.
  - Native `EddyTap` (`METHOD=tap` + `TapBestFit`) directly returns fitted contact Z (`z_contact - tap_z_offset`) with ~1 µm repeatability, eliminating the need for Sovol's `-0.2 mm` `internal_endstop_offset` and raw stream interception.

### Surgical Changes in `source/sv08max_print.py` (Backwards-Compatible with Sovol 2.1.9)
1. **`FOLLOW_FILES`:** Added verified Mainline `v0.14.0-20-g57330fa0a` `bed_mesh.py` SHA-256 (`8fd78574bf991035086a36f17c22886bff09c45a525ce4fe359db6f7c044ea60`) → `mesh_follow_step: 0.005` confirmed active.
2. **New Mainline helpers:** `_has_mainline_tap()`, `_has_contact_probe()`, `_probe_is_calibrated()` (checks `eddy.calibration.cal_freqs` since Mainline `probe.get_status()` omits `is_calibrated`), and `_tap_once(gcmd, retract_dist)` wrapping `eddy.eddy_tap_session` (`METHOD=tap`, `SAMPLES=1`, `SAMPLE_RETRACT_DIST=...`).
3. **Touch-off without `[z_offset_calibration]`:** Added optional `touch_xy: 250, 251` config setting and `_mainline_touch_off()` (moves to rotated spot within `touch_spot_radius`, runs 2–3 native `_tap_once()` taps, records `self.touch_spot`).
4. **Adaptive bed mesh:** Omitted Sovol-only `PGP=0` on Mainline (`BED_MESH_CALIBRATE_BASE ADAPTIVE=1 ADAPTIVE_MARGIN=%.1f METHOD=rapid_scan`).
5. **Touch & Go (`_zero_check` / `_zero_touch`):** On Mainline `EddyTap`, uses `pos[2]` (`TapBestFit` contact Z) directly with `room = 0.0` (skips redundant extra lift since `EddyTap.run_probe()` already lifts by `SAMPLE_RETRACT_DIST`). Added configurable `zero_fix_max` (default `0.50 mm` on Mainline to absorb cold-to-hot Eddy coil drift when `G28 Z` uses the cold curve; Sovol path remains `0.15 mm`).
6. **Unified contact guards:** Updated `_touch_values()`, `_touch_check()`, `NOZZLE_GROWTH_CALIBRATE`, and `_drift_preflight()` to use `_has_contact_probe()` / `_probe_is_calibrated()`.
7. **`SVMAX_SETTINGS`:** Reports Mainline `EddyTap` mode, `zero_fix_max`, and `touch_xy` cleanly.

### Supporting Mainline Files Added
- **`source/SV08Max_Print_Mainline.cfg`:** `0.9.0-mainline` config (`touch_xy`, `zero_fix_max: 0.50`, `nozzle_touch_temp: 130`, `mesh_follow_step: 0.005`).
- **`source/SV08Max_Macros_Mainline.cfg`:** Mainline port of `SV08Max_Macros.cfg` (removes Sovol-only `G28`/`M9928` wrapper, `Z_OFFSET_CALIBRATION`, `PGP=0`, and `RUN_PROBE_VIR_CONTACT`; uses Mainline silicone-pad `CLEAN_NOZZLE`).
- **`source/wingman_toggle.py`:** Safe atomic `WINGMAN_ON` / `WINGMAN_OFF` / `WINGMAN_STATUS` mode switcher replacing GroundCrew on Mainline (refuses while printing or hot, toggles Mainsail topbar badge, preserves `printer.cfg` & `SAVE_CONFIG` untouched).

---

## 3. Field Observations & Hardware Findings (Mainline + OrcaSlicer)

1. **OrcaSlicer Start G-code (Guide §6.5) — Verified Working:**
   - The 4-line OrcaSlicer block (`M104 S0`, `M140 S0`, `START_PRINT BED_TEMP=[bed_temperature_initial_layer_single] EXTRUDER_TEMP=[nozzle_temperature_initial_layer] CHAMBER_TEMP=[chamber_temperature] X0={first_layer_print_min[0]} Y0={first_layer_print_min[1]} X1={first_layer_print_max[0]} Y1={first_layer_print_max[1]}`, `SET_PRINT_STATS_INFO TOTAL_LAYER=[total_layer_count]`) expanded cleanly to real values (`bed 60 C, hotend 220 C, chamber off, first layer X9-111 Y9-111`) and passed all pre-flight checks on first try.
2. **Mainline `i2c_software` CPU Overload on `extra_mcu` (`STM32F103`):**
   - DKEU's Mainline guide recommends software bit-banged I2C (`i2c_software_scl_pin: PB10`, `sda_pin: PB11`) for the LDC1612. On Mainline `v0.14.0` at 400 Hz polling, bit-banging pegged `extra_mcu` at ~93% CPU (`mcu_awake=0.934`, `mcu_task_avg=916 µs`) with zero CAN errors, causing an intermittent `Communication timeout during homing` during `G28 Z`.
   - Next test: switch back to hardware `i2c_bus: i2c2` (`PB10, PB11`) to drop `extra_mcu` load to ~5–10%.
3. **Short Eddy Calibration Ceiling + `soak_z: 1.5`:**
   - When an Eddy coil's `calibrate` table ends early (e.g., `2.66 mm` after noise cutoff + offset shift), cold-to-60 °C soak drift (`+0.79 mm`, `1.87 -> 2.66 mm`) crossed the top of the table at minute 20.2 (`no eddy readings for 10 s (out of range at Z1.5?)`).
   - Mitigation: `soak_z: 1.0` adds `+0.50 mm` headroom, and re-calibrating the Eddy curve with clean hardware I2C / optimal drive current restores the full `0–4.0 mm` range.

---

*(Updated live as M01 completes full end-to-end PLA & ABS/ASA test prints.)*
