# Wingman-SV08-Max-Mainline-Unofficial — Mainline Klipper (`v0.14.0+`) Port (`0.9.0-mainline`)

> [!WARNING]
> **Unofficial Beta Mainline Klipper Port by Wayne Bronikowski.**
> Brian Dreger has **NOT** tested this Mainline version and is staying on Sovol's Klipper (`2.1.9`) for now. Please direct all Mainline Klipper questions and bug reports to **Wayne Bronikowski** in [this repository's Issues](https://github.com/waynebronikowski/Wingman-SV08-Max-Mainline-Unofficial/issues) or via **Discord: `dex3d_prints`**, not to Brian Dreger.
> **Config comment tags:** Anything from **Brian Dreger's Tuning Guide** is commented as **`# DTG`**, and anything from this **Unofficial Klipper** port/setup is marked as **`# UK`**.

This `mainline-klipper` branch adapts Brian Dreger's **Wingman-SV08-Max (`v0.9.0`)** to run natively on **Mainline Klipper `v0.14.0+`** with zero modifications to Klipper core files.

## What Changed vs. Upstream `v0.9.0` (Sovol `2.1.9`)

- **`source/sv08max_print.py` (`0.9.0-mainline`)**:
  - Uses Mainline Klipper's native `EddyTap` (`METHOD=tap` / `TapBestFit` via `eddy.eddy_tap_session`) for Touch Check, Hot Touch-Off, Touch & Go (`zero_check`), and `NOZZLE_GROWTH_CALIBRATE` (preserving backwards compatibility with Sovol's `run_contact_probe` when `[z_offset_calibration]` is present).
  - Adds `touch_xy` (default `250, 251`) for touch-spot rotation without Sovol's `[z_offset_calibration]`.
  - Adds `zero_fix_max` (default `0.50 mm` on Mainline EddyTap to absorb cold-to-hot Eddy coil thermal drift).
  - Checks `eddy.calibration.cal_freqs` when `probe.get_status()` does not expose `is_calibrated`.
  - Drops Sovol-only `PGP=0` from `BED_MESH_CALIBRATE_BASE ... METHOD=rapid_scan`.
  - Whitelists verified Mainline `v0.14.0` `bed_mesh.py` SHA-256 (`8fd78574...`) in `FOLLOW_FILES` so `mesh_follow_step: 0.005` works natively.
  - Waits 5 continuous seconds within `±1.0 °C` inside `_growth_heat_to()` so fast ceramic hotend PID step overshoot settles cleanly before `_growth_hold()`.
  - Relaxes `_old_macros()` semver regex to accept suffixed tags like `0.9.0-mainline`.
- **`source/sv08max_chamber.py`**: Unmodified (100% compatible with Mainline Klipper).
- **`source/SV08Max_Print_Mainline.cfg`**: Mainline `0.9.0-mainline` config (`touch_xy`, `zero_fix_max: 0.50`, `soak_z: 1.0`, `UK_HEATSOAK` auto-cancel hook in `START_PRINT`).
- **`source/SV08Max_Macros_Mainline.cfg`**: Mainline macro file (removes Sovol-only `M9928` `G28` wrapper, `Z_OFFSET_CALIBRATION`, `PGP=0`, and `RUN_PROBE_VIR_CONTACT`; uses Mainline silicone-pad `CLEAN_NOZZLE`).
- **`source/wingman_toggle.py`**: Atomic `WINGMAN_ON` / `WINGMAN_OFF` / `WINGMAN_STATUS` mode switcher (replaces Ground Crew on Mainline; refuses while printing or hot; preserves `printer.cfg` and `SAVE_CONFIG` across toggles).
- **`source/UK_Macros.cfg`**: Optional companion `# UK` utility macros — zero-motion stepped bed heat-soak (`UK_HEATSOAK`, `+1 °C / 30 s`), **`UK_COOLDOWN`**, and **`UK_PRESENT_TOOLHEAD`** (`X251 Y24 Z200` for filament loading, manual nozzle cleaning, and maintenance).
- **`GEMINI_INSTALL_FORMULA.md`**: Complete end-to-end Stock Sovol → Mainline Klipper → Wingman Mainline AI installation formula with an interactive opt-in prompt for Brian Dreger's SV08 Max tuning (`# DTG`).
