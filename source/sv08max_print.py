# sv08max_print.py | SV08 Max print assistant | 0.9.0
#
# What this file does
#   Everything that applies to EVERY print on the SV08 Max, chamber or not:
#
#   0. Only on an SV08 Max (P2.15.0): the X and Y travel in printer.cfg must
#      be the Max's. On any other printer, the standard SV08 included, the
#      print start, chamber heat and this file's commands that heat or move
#      refuse, and end, cancel and pause do not park. Sovol's own commands
#      and other G-code are not checked.
#   1. The print start. START_PRINT (SV08Max_Print.cfg) passes the slicer's
#      parameters to _SVMAX_PRINT_START, which runs every step in order:
#      pre-flight checks, heat-up with the probe pre-warming at the soak
#      spot, heat soak, Sovol's nozzle clean and touch-off, gantry leveling,
#      mesh, hotend heat, Z offset, prime blob. Any error in any step goes
#      through one abort path: heat off before any motion, temporary
#      changes put back, job closed.
#   2. HEAT_SOAK: waits until the eddy probe reading stops drifting, after
#      RatOS's Beacon adaptive heat soak. Quality levels 1-5 like RatOS.
#   3. Z accuracy:
#        - touch spot rotation: Sovol's nozzle touch-off lands on a
#          different spot (within touch_spot_radius of its configured spot)
#          each print, to spread PEI wear. (The firmware installed on this
#          SV08 Max picks a random spot within +-10 mm once per Klipper
#          start; this replaces it per print.) The spot is read back from
#          the touch itself;
#        - zero check: after the mesh, the last step that uses the probe,
#          the nozzle touches the bed again (zero_check_touches, 11) and the
#          average sets the print's zero. What the probe's reading did
#          since Sovol's touch-off (0.049 mm on Dec 22), a single unlucky
#          touch or a homing error no longer reaches the first layer;
#        - SAVE_CONFIG cleanup: Sovol's per-print probe recalibration is not
#          left pending, so the SAVE CONFIG button only lights for changes
#          worth saving;
#        - saved babystep: Z_OFFSET_SAVE (and Mainsail's Save button) keeps
#          your Z babystep for every later print;
#        - nozzle growth correction: the nozzle gets longer when hotter.
#          Sovol's fixed 0.2 mm fits a nozzle at about 215 C. With
#          nozzle_growth: auto, once NOZZLE_GROWTH_CALIBRATE has an
#          approved value, Z is corrected for the difference from there, at
#          the start and on every temperature change during the print.
#   4. Session log: one CSV per print (heat-up to the end of cooldown), files
#      older than log_keep_days deleted automatically.
#   5. Toolhead board protection: warns before the toolhead MCU reaches the
#      temperature where Klipper would shut down; during a print it lowers
#      the chamber goal (step by step, reassessed every 5 minutes, sooner on
#      a fast rise) and turns chamber heat off near the limit. The lower
#      goal holds for the rest of the print. TOOLHEAD_SENSOR_CALIBRATE
#      reports how far that sensor reads from room temperature (report
#      only).
#   6. Hotend fan watch while a long step holds the G-code queue, when
#      Sovol's own check cannot run.
#   7. Pressure advance tower (INITIALIZE_PA_TUNING): click any time after
#      pressing print; the tower starts at the first layer and is ended,
#      with the previous PA put back, when the print ends or is cancelled.
#   8. PROBE_DRIFT_MEASURE: records, at one bed point, how far the nozzle
#      really moves and how far the eddy probe says it moves while the
#      printer heats up. A measuring tool: it changes nothing.
#   9. Belt and input shaper graphs (GENERATE_BELT_TENSION_GRAPH,
#      GENERATE_SHAPER_GRAPHS): Klipper's own test and graph scripts, PNGs
#      in the config folder's input_shaper folder. Shaper settings stay
#      manual.
#
# What it does not do
#   It never touches the chamber heater directly: chamber goals go through
#   sv08max_chamber.py, which keeps all chamber safety rules. Motion is
#   sent as ordinary G-code, so Klipper's own limits apply.
#
# Install: copy to ~/klipper/klippy/extras/sv08max_print.py
# Settings: [sv08max_print] in SV08Max_Print.cfg (every option documented there).
#
# Credits: heat soak method, quality levels, prime blob shape, mesh zero
# reference and nozzle expansion correction follow RatOS (Rat Rig, GPLv3).
# This file may be distributed under the terms of the GNU GPLv3 license.
import collections, glob, hashlib, json, logging, math, os, random, re
import subprocess, sys, time

VERSION = '0.9.0-mainline'
TICK = 1.0                 # session log and toolhead watch period, s
PRINT_STATES = ('printing', 'paused')

# Heat soak. Drift thresholds (nm/s) per quality level, from RatOS's model
# for a 30-minute first layer: maximum Z change of 150/100/50/20/10 um.
SOAK_MODES = {'adaptive': 'adaptive', 'measure': 'measure', 'off': 'off'}
SOAK_QUALITY = {1: ('rough', 180.), 2: ('draft', 100.), 3: ('normal', 50.),
                4: ('high', 17.), 5: ('maximum', 12.5)}
SOAK_LEVELS = (100., 50., 30., 20., 15., 10.)   # reported by measure mode
EDDY_OUT_OF_RANGE = 99.    # Sovol's probe reports +-99.9 when out of range
SOAK_NO_DATA = 10.         # s without a usable second before the soak gives up
SOAK_SECOND_MIN = 10       # samples a second needs to count (~250 arrive)
SOAK_SECOND_AGE = 3.       # s: at the time limit the last second is this new
SOAK_SHOW_SPAN = 480       # s of drift averaged for the percentage shown: a
                           # shorter span jumps about (Dec 22 heat-ups)

# Touch check at the end of a print's heat soak (Astra, soak touch review,
# Dec 22; choices by Brian). The probe can drift by itself, so a still
# reading does not prove a still printer. The nozzle touches one bed point,
# waits, and touches it again: the averages must agree.
CHECK_FLOOR = 50.          # nm/s: never asks for less than quality 3, touches
                           # cannot show it (one touch repeats to ~14 um)
CHECK_SPREAD = 0.060       # mm: a set spreading more than this is no use
CHECK_TRIES = 2            # such a set is taken again once
CHECK_TEMP_HOLD = 30.      # s within 1 C before the first set
CHECK_TEMP_WAIT = 600.     # s allowed for that
CHECK_NOZZLE_BAND = 3.     # C: nozzle stays this close to the touch-off
CHECK_BED_BAND = 5.        # C: and the bed no colder than this below target
CHECK_ROOM = 60.           # s kept before the limit for a set and its moves
CHECK_EXTRA = 10.          # min, plus one wait: least time after the soak's max

# Prime blob: RatOS's blob (0.4 mm nozzle) at one fixed spot near the front
# right corner, then a short wipe line further in (P2.15.4; before that it
# went next to the part, where the print head passed over it). RatOS wipes in
# one go from the blob, coming down while the head is still over it. Here the
# nozzle goes up first and comes down only when the whole head is past the
# blob, on ground that the probe has just measured (Astra, P2.15.4).
PRIME_MODES = {'blob': 'blob', 'off': 'off'}
PRIME_WIPE = 20.           # mm of wipe line ...
PRIME_WIPE_E = 1.6         # ... with this much filament
PRIME_DRY = 5.             # mm further without filament: the line breaks off
PRIME_WIPE_Z = 0.2         # mm above the sheet
PRIME_ROOM = 10.           # mm, at least, between the head and the blob when
                           # the nozzle comes down for the wipe
PRIME_HALF = 4.            # mm: half width kept for the blob (it measures
                           # 2.5) and for the wipe line
PRIME_UP_Z = 10.           # mm: the nozzle's height over the spot while it
                           # heats up (a 7 mm blob may still be there) and on
                           # the way from the new blob to the wipe
PRIME_EXIT_Z = 3.          # mm: height of the move from the wipe to the part
PRIME_HEIGHT_MAX = 0.8     # mm: a corner further from the mesh than this is
                           # not believed, and the blob is left out
PRIME_AGREE = 0.05         # mm: the readings there must agree this well with
                           # each other and with the mesh, or they are not used
PRIME_SLOPE_MAX = 0.15     # mm: most the bed may rise along the 25 mm wipe
PRIME_CORNER_MAX = 0.3     # mm: more between the readings at the blob and at
                           # the wipe, and the sheet does not lie flat there
SKIRT_ROOM = 10.           # mm added around the object outlines when the
                           # slicer sent no first-layer area (skirt, brim)
# How far the stock SV08 Max print head reaches from the nozzle, in mm, seen
# from the front of the printer. Front and back measured on Dec 24, left and
# right taken from a photo. The eddy probe is on the left and hangs only
# 3-4 mm above the nozzle tip; the blob is about 7 mm tall.
HEAD_FRONT, HEAD_BACK, HEAD_LEFT, HEAD_RIGHT = 36., 62., 40., 40.

# Long steps hold Klipper's G-code queue, so Sovol's hotend fan check (a
# delayed G-code macro) cannot run during them. This module checks the fan
# on its own timer instead, with Sovol's rule (SV08Max_Macros.cfg).
HOTEND_FAN_MIN_TEMP = 60.  # C: the check applies above this nozzle temperature
HOTEND_FAN_SECONDS = 6.    # s below the RPM limit before acting
HOTEND_WAIT = 600.         # s allowed for the nozzle to reach print temperature

# Toolhead board protection (Astra, P2.8 design review). Warning at the
# limit minus toolhead_warn_margin (93 C), chamber heat off at the limit
# minus toolhead_heat_off_margin (96 C); Klipper itself shuts down at the
# limit (max_temp, 100 C).
TOOLHEAD_RECHECK = 300.    # s after a step: step again unless it cooled
TOOLHEAD_COOLED = 1.       # C below the reading at the last step = cooling
TOOLHEAD_FAST_RISE = 2.    # C within TOOLHEAD_FAST_WINDOW = a fast rise:
TOOLHEAD_FAST_WINDOW = 120.  # s   step again without waiting (min 60 s apart)
TOOLHEAD_FAST_GAP = 60.    # s between steps on a fast rise
TOOLHEAD_REARM = 2.        # C below the warning level re-arms the warning
TOOLHEAD_INVALID = 10.     # s without a valid reading during chamber heat
TOOLHEAD_LIMIT_MAX = 150.  # C; a shutdown limit above this protects nothing
BUFFER_SENSOR = 'filament_switch_sensor filament_sensor'   # Sovol's

# Pressure advance tower (INITIALIZE_PA_TUNING, after RatOS)
PA_PRINTED_E = 1.0         # mm of filament after the prime = printing began
PA_FIRST_Z = 1.0           # mm: with no layer progress reported, the nozzle
                           # must still be this low once printing has begun
PA_LAST_LAYER = 1          # last print_stats current_layer the tower may
                           # still start on (0 or none = first layer,
                           # 1 = second, as PrusaSlicer numbers them)

# Belt and shaper graphs: Klipper's TEST_RESONANCES writes raw data to /tmp
# from a background process; the graph scripts are Klipper's own.
GRAPH_TMP = '/tmp'
GRAPH_RAW_RE = re.compile(r'^raw_data_[A-Za-z0-9=.,_-]+\.csv$')
GRAPH_FILE_WAIT = 60.      # s for a raw data file to appear and stop growing
GRAPH_SCRIPT_WAIT = 300.   # s allowed for each graph script
GRAPH_HELP_WAIT = 60.      # s allowed for the script's --help
GRAPH_NOZZLE_MAX = 60.     # C: graphs only with a cold nozzle (hotend fan)

# Nozzle growth calibration, done the RatOS way (BEACON_CALIBRATE_NOZZLE_
# TEMP_OFFSET): LOW, HIGH, LOW, HIGH; each set is a few touches and its
# median; a set that spreads too far is thrown away and redone instead of
# failing the run; the first pair warms the hotend up and checks the second,
# which is the measurement. Sovol's contact repeats to about 0.006 mm
# (standard deviation, Dec 20) with an occasional late touch, so the spread
# limit is Sovol's own touch-off tolerance, 0.02 mm (Beacon: 0.005).
GROWTH_TOUCHES = 5               # touches per set (RatOS: 5)
GROWTH_SPREAD = 0.02             # mm: a set spreading more than this is redone
GROWTH_RETRIES = 10              # redos allowed per set (RatOS: 10)
GROWTH_SETTLE = 3                # touches at the start, not used (RatOS: 10 pokes)
GROWTH_HOLD = (30., 60.)         # s held at the low and high temperature
GROWTH_TEMP_BAND = 2.            # C: nozzle must stay this close to the target
GROWTH_HEAT_TIMEOUT = 600.       # s allowed to reach each temperature (cooling)
GROWTH_AGREE = 0.015             # mm per 100 C: pairs, or runs, agree within this
GROWTH_MIN = 0.01                # mm per 100 C: less than this is not a result
GROWTH_MAX = 0.3                 # mm per 100 C: nor is more than this
GROWTH_RUNS_KEPT = 5             # past results kept for comparison
Z_OFFSET_REV = 2                 # a babystep saved with P2.12's height has this mark
Z_OFFSET_MAX = 0.3               # mm: a first layer; no saved babystep is more
GROWTH_RUN_REV = 3               # runs with this mark can confirm a value (P2.7.6)
EPS = 1e-9                       # comparisons at an exact limit pass

# Probe drift measurement (PROBE_DRIFT_MEASURE; method from Astra's P2.8
# design review). The nozzle and then the probe coil go over the SAME bed
# point, again and again while the machine heats up. Changes are given as
# movement away from the bed at a fixed toolhead height:
#   probe says = change of the probe's reading
#   true       = change of the gap as the touches see it (minus the change
#                of the touch Z)
#   false      = probe says - true: what is left over. Mostly the probe's
#                own drift; also any heat effect on the touch trigger, a dent
#                in the sheet, or coil and nozzle moving apart (Astra, P2.9.0)
DRIFT_TOUCHES = 3          # nozzle touches per pair, median used
DRIFT_SPREAD = 0.02        # mm: a set spreading more than this is redone
DRIFT_RETRIES = 3          # redos before a pair is logged without a touch
DRIFT_BAD_PAIRS = 3        # pairs in a row without a good touch: stop
DRIFT_SETTLE_TOUCHES = 3   # touches at the start, not used
DRIFT_MAX_TOUCHES = 150    # touches at the spot, redone ones included
DRIFT_READ = 5.            # s of probe data averaged before and after
DRIFT_READ_SPAN = 4.8      # s the samples of a reading must span
DRIFT_READ_SAMPLES = 500   # samples it needs (the probe sends ~250 per s)
DRIFT_READ_GAP = 0.5       # s: no hole in the data longer than this
# P2.12.0, the zero check after the mesh (zero_check_touches)
ZERO_LIFT = 2.              # mm between two touches
ZERO_START = 5.             # mm above the bed: travel there, and the first touch
ZERO_SPREAD = 0.045         # mm between the middle touches; more: touch again
ZERO_WALK = 0.040           # mm from the first third to the last; the same
ZERO_NOZZLE = 2.            # C: nozzle this close to the touch-off's to begin
ZERO_FIX_MAX = 0.15         # mm; more than this: something is wrong, stop
# zero_from_contact: where the nozzle really met the sheet. Sovol's touch is
# noticed 0.02 to 0.06 s late and the nozzle goes on at 3 mm/s meanwhile. The
# probe's readings climb until the contact and are nearly flat after it: two
# lines through them cross at the contact (height check of 28 December, 339
# touches: repeats to 0.004 mm hot, 0.006 mm at 130 C, instead of 0.013).
CONTACT_FROM, CONTACT_TO = -0.100, -0.005   # s around the trigger: the fit
CONTACT_SPEED = (2.85, 3.15)  # mm/s: checked at Sovol's 3 mm/s only
CONTACT_LAG = (0.012, 0.070)  # s from contact to trigger that is believed
CONTACT_FLAT = 0.6          # climb after the contact, as a part of that before
CONTACT_NOISE = 0.0012      # s: scatter around the two lines, as time
CONTACT_HOLE = 0.007        # s: longest hole between two readings
CONTACT_SAMPLES = 2000      # readings per touch, whatever happens
CONTACT_TRAVEL = 0.060      # mm from trigger to stop, at most
CONTACT_MOTORS = 0.006      # mm: the four Z motors agree this well
CONTACT_CLEAR = 0.7         # part of the touches that must be clear
CONTACT_SPREAD = 0.030      # mm between the middle contacts
CONTACT_WALK = 0.030        # mm from the first third to the last
CONTACT_DIFF = 0.070        # mm: further from the old zero is not believed
Z_MOTORS = ('stepper_z', 'stepper_z1', 'stepper_z2', 'stepper_z3')
# head_warm: the extruder motor holds during heat-up and soak, which warms
# the print head as printing does. Steady is a rule, not a temperature.
HEAD_WINDOW = 180.          # s
HEAD_RISE = 0.5             # C climbed in that time, at most
HEAD_MEAN = 15.             # s averaged at both ends of it

DRIFT_READ_LIMIT = 30.     # s allowed to get a reading
DRIFT_WAIT = 2.            # s after a move before probe data counts
DRIFT_GAP = 90.            # s at least between two pairs
DRIFT_CLEAR = 5.           # mm: Z for the moves between nozzle and coil
DRIFT_LIFT = 10.           # mm: Z left at the end, or lift after a failed touch
DRIFT_BAND = 3.            # C: nozzle must stay this close to its target
DRIFT_NOZZLE_WAIT = 600.   # s allowed for the nozzle to settle at its target
DRIFT_NOZZLE_HOLD = 30.    # s within 1 C before the first touch
DRIFT_FLAT_PAIRS = 3       # pairs compared to see whether it has levelled off
DRIFT_FLAT_MM = 0.010      # mm: their touches agree within this,
DRIFT_FLAT_C = 0.6         # C: and the board within this
DRIFT_FIT_SPAN = 5.        # C of board range needed for a fit
DRIFT_COLUMNS = (
    'clock', 'seconds', 'state', 'freq_hz', 'freq_sd_hz', 'probe_z_mm',
    'probe_z_sd_um', 'samples',
    'board_c', 'nozzle_c', 'nozzle_power', 'hotend_fan_rpm',
    'bed_target_c', 'bed_c', 'bed_power', 'chamber_goal_c',
    'chamber_air_c', 'outlet_target_c', 'outlet_c', 'outlet_power',
    'duct_fans_pct', 'fan_in_rpm', 'fan_out_rpm', 'mainboard_c',
    'pair', 'pair_seconds', 'pair_board_c', 'touch_z_mm',
    'touch_spread_mm', 'touch_tries', 'touch_start_s', 'touch_end_s',
    'touches_total', 'pair_freq_hz', 'pair_probe_z_mm',
    'probe_moved_um', 'true_um', 'false_um',
    'read1_s', 'read1_n', 'read1_freq_hz', 'read1_freq_sd_hz',
    'read1_z_mm', 'read1_z_sd_um', 'read1_board_c',
    'read2_s', 'read2_n', 'read2_freq_hz', 'read2_freq_sd_hz',
    'read2_z_mm', 'read2_z_sd_um', 'read2_board_c', 'event')

# Session log files this module owns. Rotation only ever deletes these.
LOG_RE = re.compile(
    r'^(sv08max_session|sv08_session|chamber_soak)_\d{8}_\d{6}\.csv$')
LOG_COLUMNS = (
    'clock', 'seconds', 'phase', 'print_state', 'layer',
    'chamber_goal_c', 'chamber_air_c', 'outlet_target_c', 'outlet_c',
    'outlet_power', 'duct_fans_pct', 'fan_in_rpm', 'fan_out_rpm',
    'bed_target_c', 'bed_c', 'bed_power',
    'hotend_target_c', 'hotend_c', 'hotend_power',
    'toolhead_board_c', 'z_offset_mm', 'probe_z_mm', 'drift_nm_s', 'event')
STATE_FILE = 'sv08max_state.json'
STARTUP_DELAY = 10.              # s after ready: Mainsail listens again by then
OLD_STATE_FILE = 'sv08_state.json'    # up to P2.14: read once, never changed
STATE_NUMBERS = ('z_offset_mm', 'z_offset_rev', 'z_offset_old_mm',
                 'nozzle_growth_mm_per_100c', 'nozzle_growth_uncertainty')
STATE_KINDS = (('nozzle_growth_approved', dict), ('nozzle_growth_runs', list))

# The SV08 Max moves 502 x 505 mm in Sovol's printer.cfg, the standard SV08
# about 355 x 365 mm. Outside this range it is another printer (P2.15.0).
TRAVEL_MIN, TRAVEL_MAX = 450., 560.
MESH_PROFILE = 'bed_mesh default'
# mesh_follow_step: Klipper's config file takes nothing below 0.01 mm for
# split_delta_z, so Wingman sets the smaller step in memory. Only in the file
# that this was checked with, by its SHA-256 (klippy/extras/bed_mesh.py of
# Sovol 2.1.9): elsewhere the same name could mean something else.
FOLLOW_MIN, FOLLOW_MAX = 0.002, 0.01
FOLLOW_FILES = (
    'babab824dcf173e25ec2b4a13cc789e1fa0b23f438822f8e43c4f819034d9357',
    '8fd78574bf991035086a36f17c22886bff09c45a525ce4fe359db6f7c044ea60',)


def _median(vals):
    vals = sorted(vals)
    n = len(vals)
    return (vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2.)


def _slope(points):
    """Least-squares slope of (x, y) points."""
    n = len(points)
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    sxx = sum((p[0] - mx) ** 2 for p in points)
    if sxx <= 0.:
        return 0.
    return sum((p[0] - mx) * (p[1] - my) for p in points) / sxx


class SessionLog:
    """One CSV per print session: a row per second from START_PRINT until
    the chamber has cooled after the print (or 90 minutes after the end)."""

    def __init__(self, owner):
        self.owner = owner
        self.fh = None
        self.path = None
        self.start = 0.
        self.ended_at = None
        self.event = ''
        self.lines = 0

    def active(self):
        return self.fh is not None

    def open(self, now, reason):
        self.close()
        self.event = ''
        log_dir = self.owner.log_dir()
        self.owner.prune_logs()
        try:
            self.path = os.path.join(log_dir, time.strftime(
                "sv08max_session_%Y%m%d_%H%M%S.csv"))
            self.fh = open(self.path, 'w')
            self.fh.write(",".join(LOG_COLUMNS) + "\n")
        except (OSError, IOError):
            logging.exception("sv08max_print: session log not written")
            self.fh = self.path = None
            return
        self.start = now
        self.ended_at = None
        self.lines = 0
        self.mark(reason)

    def mark(self, event):
        """Attach an event text to the next row. With no session log open
        (between prints, e.g. during NOZZLE_GROWTH_CALIBRATE) the event goes
        to klippy.log instead, so nothing is carried into the next print's
        log (Astra, P2.7.6)."""
        if self.fh is None:
            logging.info("sv08max_print: %s", event)
            return
        self.event = (self.event + "; " + event) if self.event else event

    def end(self, now):
        if self.ended_at is None:
            self.ended_at = now

    def close(self):
        if self.fh is not None:
            try:
                self.fh.close()
            except (OSError, IOError):
                pass
        self.fh = None

    def row(self, now, values):
        if self.fh is None:
            return
        values = dict(values)
        values['clock'] = time.strftime("%H:%M:%S")
        values['seconds'] = "%.0f" % (now - self.start,)
        values['event'] = self.event.replace(",", ";")
        self.event = ''
        out = []
        for col in LOG_COLUMNS:
            v = values.get(col, '')
            if isinstance(v, float):
                v = "" if math.isnan(v) else ("%.3f" % (v,) if abs(v) < 10.
                                              else "%.1f" % (v,))
            out.append(str(v))
        try:
            self.fh.write(",".join(out) + "\n")
            self.lines += 1
            if self.lines % 15 == 0:
                self.fh.flush()
        except (OSError, IOError):
            logging.exception("sv08max_print: session log write failed")
            self.close()


class _ProbeSeconds:
    """Eddy probe samples to one mean height per second of sensor time, for
    the heat soak and the touch check's waits. Samples only count with a new,
    finite sensor time, a finite frequency above 0 and a finite height in
    range, and a second only with enough of them: data that merely keeps
    arriving does not pass for a live probe (Astra, P2.10.0)."""
    def __init__(self, now):
        self.first = self.prev = self.sec = None
        self.total = 0.
        self.count = 0
        self.last_sample = now         # last sample that counted
        self.last_second = now         # last completed second

    def feed(self, samples, now):
        """Returns the seconds completed by these samples: (second, mean)."""
        done = []
        for samp in samples:
            try:
                st, freq, z = (float(v) for v in samp[:3])
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(st) and math.isfinite(freq)
                    and math.isfinite(z) and freq > 0.
                    and abs(z) < EDDY_OUT_OF_RANGE
                    and (self.prev is None or st > self.prev)):
                continue
            self.prev = st
            self.last_sample = now
            if self.first is None:
                self.first = st
            sec = int(st - self.first)
            if sec != self.sec:
                if self.count >= SOAK_SECOND_MIN:
                    done.append((self.sec, self.total / self.count))
                self.sec, self.total, self.count = sec, 0., 0
            self.total += z
            self.count += 1
        if done:
            self.last_second = now
        return done


class _SoakPercent:
    """Heat soak progress for the status line. The drift dies away roughly
    exponentially, so its logarithm falls about evenly with time: 0% at the
    fastest average drift of this soak, 99% at the limit. Never goes back. A
    soak that starts within the limit counts the hold time instead. Display
    only: nothing decides on it."""
    def __init__(self, threshold, hold):
        self.threshold = max(threshold, 1.)
        self.hold = max(hold, 1.)
        self.rates = collections.deque()
        self.total = 0.
        self.top = 0.
        self.value = 0.

    def add(self, rate):
        """One second's drift, nm/s."""
        self.rates.append(abs(rate))
        self.total += abs(rate)
        if len(self.rates) > SOAK_SHOW_SPAN:
            self.total -= self.rates.popleft()
        mean = max(self.total / len(self.rates), 1.)
        self.top = max(self.top, mean)
        if self.top > self.threshold:
            self._raise(math.log(self.top / mean)
                        / math.log(self.top / self.threshold))

    def held(self, seconds):
        if self.top <= self.threshold:
            self._raise(seconds / self.hold)

    def _raise(self, part):
        self.value = max(self.value, min(99., 100. * part))


class SV08Print:
    # Help text shown by Klipper's HELP command and in Mainsail
    cmd_HEAT_SOAK_help = (
        "Heat soak: park the eddy probe over the bed and wait until its "
        "reading stops drifting. MODE=adaptive|measure|off QUALITY=1-5 "
        "THRESHOLD=nm/s MIN=/MAX=minutes TRUTH=1 (nozzle-touch check)")
    cmd_Z_OFFSET_SAVE_help = (
        "Save the current Z babystep for every later print (Mainsail's Z "
        "offset Save button does the same). During or after a print")
    cmd_Z_OFFSET_CLEAR_help = "Forget the saved Z babystep (back to 0)"
    cmd_NOZZLE_GROWTH_CALIBRATE_help = (
        "Measure how much the nozzle grows when hot (RatOS-style: touches at "
        "LOW, HIGH, LOW, HIGH). Unload filament and purge ooze first. "
        "LOW=130 HIGH=250 COUNT=%d TOLERANCE=%.2f RETRIES=%d"
        % (GROWTH_TOUCHES, GROWTH_SPREAD, GROWTH_RETRIES))
    cmd_PROBE_DRIFT_MEASURE_help = (
        "Measure true and false probe movement while the printer heats up. "
        "Records only, 60-90 min, EMPTY BED, stay nearby. BED=105 CHAMBER=60 "
        "NOZZLE=150 MIN=/MAX=minutes STEP=C EVERY=minutes")
    cmd_TOOLHEAD_SENSOR_CALIBRATE_help = (
        "Cold start only: report how far the toolhead board reading is from "
        "room temperature. Report only, nothing is changed. "
        "REFERENCE=room temperature C (default: chamber air)")
    cmd_PRIME_BLOB_help = (
        "Prime blob near the front right corner (START_PRINT runs it). "
        "X=/Y= place it by hand")
    cmd_SVMAX_SETTINGS_help = (
        "Show every chamber and print-assistant setting in use, with units")

    # Command names. Klipper reads a command name up to the first digit that
    # is followed by a letter: "_SV08_HEAT" is read as "_SV08" and fails as
    # an unknown command (Astra, P2.7.0). Hence SVMAX. _check_command_names
    # refuses to start if any name here would be misread.
    PUBLIC_COMMANDS = ('HEAT_SOAK', 'Z_OFFSET_SAVE', 'Z_OFFSET_CLEAR',
                       'NOZZLE_GROWTH_CALIBRATE', 'TOOLHEAD_SENSOR_CALIBRATE',
                       'PROBE_DRIFT_MEASURE', 'PRIME_BLOB', 'SVMAX_SETTINGS')
    # Internal steps (leading underscore = hidden from Mainsail's list)
    INTERNAL_COMMANDS = ('_SVMAX_PRINT_START', '_SVMAX_PRINT_END',
                         '_SVMAX_NOZZLE_TEMP', '_SVMAX_Z_SYNC',
                         '_SVMAX_PA_TOWER', '_SVMAX_PA_STEP',
                         '_SVMAX_BELT_GRAPH', '_SVMAX_SHAPER_GRAPHS')
    # These move or heat: refused on another printer, like the print start
    # (P2.15.0). The rest only report, save or put things back.
    MOVING_COMMANDS = ('HEAT_SOAK', 'NOZZLE_GROWTH_CALIBRATE',
                       'TOOLHEAD_SENSOR_CALIBRATE', 'PROBE_DRIFT_MEASURE',
                       'PRIME_BLOB', '_SVMAX_PA_TOWER', '_SVMAX_BELT_GRAPH',
                       '_SVMAX_SHAPER_GRAPHS')

    def __init__(self, config):
        self.printer = printer = config.get_printer()
        self.reactor = printer.get_reactor()
        self.gcode = printer.lookup_object('gcode')
        self.name = config.get_name()
        self.config_version = config.get('config_version', 'none')
        # --- Print start ---
        self.prewarm_temp = config.getfloat('prewarm_temp', 150.,
                                            minval=0., maxval=200.)
        self.heat_wait = config.getfloat('heat_wait_minutes', 60., above=0.)
        self.settle = config.getfloat('hotend_settle_seconds', 0., minval=0.,
                                      maxval=600.)
        self.preflight = config.getboolean('preflight_checks', True)
        self.hotend_fan = config.get('hotend_fan', 'hotend_fan')
        self.hotend_fan_rpm = config.getfloat('hotend_fan_min_rpm', 5000.,
                                              minval=0.)
        # --- Heat soak ---
        self.soak_mode = config.getchoice('soak_mode', SOAK_MODES, 'adaptive')
        self.soak_quality = config.getint('soak_quality', 3, minval=1,
                                          maxval=5)
        self.soak_threshold = config.getfloat('soak_threshold', 0., minval=0.)
        self.soak_min = config.getfloat('soak_min_minutes', 0., minval=0.)
        self.soak_max = config.getfloat('soak_max_minutes', 45., above=0.)
        self.soak_hold = config.getfloat('soak_hold_seconds', 120., minval=10.)
        self.soak_window = config.getfloat('soak_window_seconds', 120.,
                                           minval=30.)
        self.soak_xy = config.getfloatlist('soak_xy', (250., 250.), count=2)
        self.soak_z = config.getfloat('soak_z', 1.5, minval=1., maxval=10.)
        self.soak_truth = config.getboolean('soak_truth_check', False)
        self.check_on = config.getboolean('soak_touch_check', False)
        self.check_count = config.getint('soak_touch_count', 9, minval=5,
                                         maxval=15)
        self.check_gap = config.getfloat('soak_touch_minutes', 5., minval=3.,
                                         maxval=15.)
        self.check_max = config.getfloat('soak_touch_max_minutes', 60.,
                                         above=0.)
        if self.soak_min > self.soak_max:
            raise config.error("sv08max_print: soak_min_minutes must not exceed "
                               "soak_max_minutes")
        # --- Z accuracy ---
        self.zero_touches = config.getint('zero_check_touches', 11, minval=0,
                                          maxval=30)
        if 0 < self.zero_touches < 5:
            raise config.error("zero_check_touches must be 0 (no zero check) "
                               "or 5 to 30")
        self.zero_must = config.getboolean('zero_check_required', True)
        self.touch_radius = config.getfloat('touch_spot_radius', 20., minval=0.,
                                            maxval=60.)
        self.mesh_anchor = config.getboolean('mesh_anchor', False)
        self.mesh_margin = config.getfloat('mesh_margin', 30., minval=0.,
                                           maxval=100.)
        self.follow_step = config.getfloat('mesh_follow_step', .005)
        if (self.follow_step != 0. and not       # "nan" lands here too
                FOLLOW_MIN <= self.follow_step <= FOLLOW_MAX):
            raise config.error("sv08max_print: mesh_follow_step must be 0 (off) "
                               "or %.3f to %.2f mm" % (FOLLOW_MIN, FOLLOW_MAX))
        self.discard_cal = config.getboolean('discard_probe_recalibration', True)
        self.babystep_save = config.getboolean('babystep_save', True)
        growth = config.get('nozzle_growth', '0').strip().lower()
        if growth == 'auto':
            self.growth_cfg = None
        else:
            try:
                self.growth_cfg = float(growth)
            except ValueError:
                raise config.error("sv08max_print: nozzle_growth must be 'auto' "
                                   "or a number in mm per 100 C")
            if not 0. <= self.growth_cfg <= 0.3:
                raise config.error("sv08max_print: nozzle_growth must be between "
                                   "0 and 0.3 mm per 100 C")
        self.growth_stock = config.getfloat('nozzle_growth_stock', 0.,
                                            minval=0., maxval=0.3)
        if 0. < self.growth_stock < GROWTH_MIN:
            raise config.error("sv08max_print: nozzle_growth_stock must be 0 "
                               "(off) or 0.01-0.3 mm per 100 C")
        self.touch_temp = config.getfloat('nozzle_touch_temp', 130., above=0.)
        self.touch_xy = config.getfloatlist('touch_xy', None, count=2)
        self.zero_fix_max = config.getfloat('zero_fix_max', 0., minval=0.,
                                            maxval=1.0)
        self.touch_req_spot = None
        # Zero is internal_endstop_offset (0.2 mm) above the point where the
        # 130 C nozzle stopped on the sheet. That room covers how far the
        # touch presses in and the nozzle's growth up to about this
        # temperature; only the difference from here is corrected (P2.12.0).
        self.growth_zero = config.getfloat(
            'nozzle_growth_zero_temp', 215., minval=100., maxval=300.)
        # Zero from the contact itself instead of 0.2 mm above the stop, and
        # the print head warmed before it (Brian, 29 December)
        self.zero_contact = config.getboolean('zero_from_contact', True)
        self.head_warm = config.getboolean('head_warm', True)
        self.head_max = config.getfloat('head_warm_max', 5., minval=0.,
                                        maxval=30.)
        self.touch_rec = None      # the record of the touch in progress
        self.touch_last = 0.       # trigger time of the last good record
        self.zero_from = None      # 'contact' or 'stop', this print
        self.head_on = False       # this start switched the motor on
        self.head_hist = []        # (time, C) of the last HEAD_WINDOW
        self.printer.register_event_handler('homing:homing_move_begin',
                                            self._touch_begin)
        self.printer.register_event_handler('homing:homing_move_end',
                                            self._touch_end)
        # --- Prime ---
        self.prime_mode = config.getchoice('prime', PRIME_MODES, 'blob')
        self.prime_x = config.getfloat('prime_x', 495., minval=0.,
                                       maxval=510.)
        self.prime_y = config.getfloat('prime_y', 1., minval=-5.,
                                       maxval=510.)
        self.prime_gap = config.getfloat('prime_gap', 5., minval=0.,
                                         maxval=50.)
        self.prime_fan = config.getfloat('prime_fan_speed', 0.4, minval=0.,
                                         maxval=1.)
        # --- Toolhead board protection ---
        # toolhead_sensor: the short name (Toolhead_Temp, meaning
        # [temperature_sensor Toolhead_Temp]) or the full object name.
        # Resolved once, here; every use goes through self.toolhead_obj
        # (Astra, P2.8 design review).
        sensor = config.get('toolhead_sensor', 'Toolhead_Temp').strip()
        self.toolhead_obj = (' '.join(sensor.split()) if ' ' in sensor
                             else 'temperature_sensor ' + sensor)
        self.toolhead_sensor = self.toolhead_obj.split()[-1]
        self.toolhead_margin = config.getfloat('toolhead_warn_margin', 7.,
                                               minval=2., maxval=30.)
        self.toolhead_off_margin = config.getfloat(
            'toolhead_heat_off_margin', 4., minval=1., maxval=29.)
        if self.toolhead_off_margin >= self.toolhead_margin:
            raise config.error("sv08max_print: toolhead_heat_off_margin must be "
                               "smaller than toolhead_warn_margin")
        self.toolhead_protect = config.getboolean('toolhead_protect', True)
        self.toolhead_step = config.getfloat('toolhead_protect_step', 5.,
                                             minval=1., maxval=20.)
        self.toolhead_floor = config.getfloat('toolhead_protect_min_goal', 45.,
                                              minval=20.)
        # --- Belt and shaper graphs ---
        self.graph_python = config.get('graph_python', '/usr/bin/python3')
        # --- Session log ---
        self.log_session = config.getboolean('log_session', True)
        self.log_keep_days = config.getfloat('log_keep_days', 30., minval=1.)
        # --- State ---
        self.state = {}
        self.job = None            # the current START_PRINT parameters
        self.phase = 'idle'
        self.start_active = False  # _SVMAX_PRINT_START is running
        self.watching = None       # what the hotend fan watch guards, or None
        self.fan_low_since = None
        self.last_print = None     # {'growth': mm} after a print that printed
        self.snaps = {}            # SAVE_CONFIG snapshots, by section
        self.touch_base = None     # Sovol's touch spot at startup (restored)
        self.touch_spot = None     # where the nozzle touched this print
        self.touch_seen = []       # (x, y, z) of each touch-off contact
        self.contact_wrapped = False
        self.contact_prior = None  # an instance override found when wrapping
        self.zero_fix = 0.         # mm: what the zero check changes (P2.12.0)
        self.park_blocked = False  # Z reference not trusted: no lift or park
        self.z_doubt = False       # a clean or touch of the check is running
        self.show_fault = False    # the status line failed once
        self.shown = None          # our text in Mainsail's status line
        self.prime_plan = None
        self.growth_applied = 0.   # mm now in the Z offset that are not babystep:
                                   # zero check + nozzle growth
        self.soak_z_now = None     # live soak values for the session log
        self.soak_rate_now = None
        self.toolhead_warned = False
        self.toolhead_limit = None
        self.toolhead_problem = None   # why the protection reading is invalid
        self.th_hist = []          # (time, C) of the last TOOLHEAD_FAST_WINDOW
        self.th_step_at = None     # time of the last protection step
        self.th_step_temp = None   # reading at the last protection step
        self.th_off_done = False   # heat-off level acted on (until re-armed)
        self.th_floor_said = False  # floor message shown (until re-armed)
        self.th_invalid_since = None
        self.tick_faults = set()   # timer jobs whose error was reported
        self.file_seq = 0          # counts files loaded (virtual_sdcard)
        self.sd_started = False    # a file was started and has not ended
        self.pa_req = None         # {'start', 'factor'}: tower asked for
        self.pa_active = False     # the tower this module started is running
        self.pa_before = None      # PA in effect before the tower changed it
        self.pa_restore = None     # PA to put back at the next print start
        self.pa_stuck = False      # tower could not be detached: no parking
        self.prime_e = None        # extruder position after the prime
        self.prime_done = None     # (x, y) of the blob on the sheet
        self.seen_printing = False  # the print file has started running
        self.refused = None        # why nothing may start on this printer
        self.follow_was = None     # Klipper's own step; None: left alone
        self.state_from_old = False
        self.state_problems = []   # what of the saved calibration is unreadable
        self.notes = []            # (text, repeat at every print start)
        self.log = SessionLog(self)
        self.chamber = self.probe = self.eddy = self.toolhead = None
        self.print_stats = self.zoc = self.bed_mesh = None
        printer.register_event_handler('klippy:connect', self._connect)
        printer.register_event_handler('klippy:ready', self._ready)
        printer.register_event_handler('klippy:shutdown', self._shutdown)
        printer.register_event_handler('virtual_sdcard:reset_file',
                                       self._new_file)
        printer.register_event_handler('klippy:start_print', self._sd_start)
        printer.register_event_handler('homing:home_rails_end',
                                       self._homed_rails)
        for name in self.PUBLIC_COMMANDS:
            self.gcode.register_command(
                name, self._guarded(name, getattr(self, 'cmd_' + name)),
                desc=getattr(self, 'cmd_%s_help' % name))
        for name in self.INTERNAL_COMMANDS:
            self.gcode.register_command(name, self._guarded(
                name, getattr(self, 'cmd' + name.lower())))
        self._check_command_names(config)

    def _guarded(self, name, func):
        if name not in self.MOVING_COMMANDS:
            return func

        def run(gcmd):
            if self.refused:
                raise gcmd.error(self.refused)
            func(gcmd)
        return run

    def _check_command_names(self, config):
        """Refuse to start if Klipper's G-code parser would read any of this
        module's command names as something else."""
        args_r = getattr(self.gcode, 'args_r', None)
        if args_r is None:
            return
        for name in self.PUBLIC_COMMANDS + self.INTERNAL_COMMANDS:
            parts = args_r.split(name.upper())
            got = (parts[1] + parts[2].strip()) if len(parts) >= 3 else ''
            if got != name:
                raise config.error("sv08max_print: Klipper would read the command "
                                   "%s as %s" % (name, got or '(nothing)'))

    # ------------------------------------------------------------------
    # Startup
    # ------------------------------------------------------------------
    def _connect(self):
        lookup = self.printer.lookup_object
        self.toolhead = lookup('toolhead')
        self.chamber = lookup('sv08max_chamber', None)
        self.probe = lookup('probe', None)
        self.eddy = lookup('probe_eddy_current eddy', None)
        self.print_stats = lookup('print_stats', None)
        self.zoc = lookup('z_offset_calibration', None)
        self.bed_mesh = lookup('bed_mesh', None)
        if self.zoc is not None and hasattr(self.zoc, 'endstop_x_pos'):
            self.touch_base = (self.zoc.endstop_x_pos, self.zoc.endstop_y_pos)
        old_macros = self._old_macros()
        if old_macros:
            # Klipper stops here, as with the old Print and Chamber files. Up
            # to P2.15.1 only the start was refused, and the old CANCEL_PRINT
            # does not see park_blocked, so it parked (Astra).
            raise self.printer.config_error(old_macros)
        self.refused = self._wrong_printer()
        self.state = self._load_state()
        if self.chamber is not None:
            self.chamber.set_guard(self._heat_refusal)

    def _ready(self):
        logging.info("sv08max_print %s, SV08Max_Print.cfg %s",
                     VERSION, self.config_version)
        if self.config_version != VERSION:
            self.notes.append((
                "!! sv08max_print.py is %s but SV08Max_Print.cfg is %s. Copy "
                "both from the same release." % (VERSION, self.config_version),
                True))
        if self.refused:
            logging.warning("sv08max_print: %s", self.refused)
            self.notes.append(("!! " + self.refused, False))
        if self.state_from_old:
            text = ("Calibration taken over from %s: %s. That file stays as it "
                    "was, for going back." % (OLD_STATE_FILE,
                                              self._state_text()))
            logging.info("sv08max_print: %s", text)
            self.notes.append((text, False))
        if self.state_problems:
            logging.warning("sv08max_print: %s", "; ".join(self.state_problems))
            self.notes.append((
                "!! Saved calibration: %s. In use now: %s. Put a good copy of "
                "the file back and restart Klipper, or measure and save again. "
                "The next save writes a new %s."
                % ("; ".join(self.state_problems), self._state_text(),
                   STATE_FILE), True))
        self._follow_mesh()
        self.toolhead_limit = self._toolhead_limit()
        self.toolhead_problem = self._toolhead_static_problem()
        if self.toolhead_problem:
            msg = ("Toolhead board protection has no valid reading: %s.%s"
                   % (self.toolhead_problem, " Chamber prints are refused "
                      "until this is fixed." if self.toolhead_protect else ""))
            logging.warning("sv08max_print: %s", msg)
            # Without the chamber heater there is no chamber heat to stop:
            # SVMAX_SETTINGS shows it, no alarm at every restart.
            if self.chamber is not None:
                self.notes.append(("!! " + msg, False))
        self.prune_logs()
        now = self.reactor.monotonic()
        self.reactor.register_timer(self._tick, now + TICK)
        self.reactor.register_timer(self._startup_notes, now + STARTUP_DELAY)

    # ------------------------------------------------------------------
    # Following the bed mesh in smaller steps
    # ------------------------------------------------------------------
    def _follow_mesh(self):
        """mesh_follow_step: how far the mesh height may run away from the
        nozzle within a line before Klipper corrects it. Set once, when
        Klipper is ready, and the same for every move until the next restart,
        which makes a new [bed_mesh] with Klipper's own value. So there is
        nothing to put back after a print, a cancel or an error. Never in the
        way of a start: without it the print goes on in Klipper's step."""
        if not self.follow_step:
            return
        try:
            why = self._follow_problem()
            if why is None:
                splitter = self.bed_mesh.splitter
                was = float(splitter.split_delta_z)
                splitter.split_delta_z = self.follow_step
                self.follow_was = was
        except Exception:
            logging.exception("sv08max_print: mesh_follow_step")
            why = "an error, see klippy.log"
        if why is None:
            text = ("Bed mesh: height followed in steps of %.3f mm "
                    "(mesh_follow_step), not %.3f" % (self.follow_step, was))
            logging.info("sv08max_print: %s", text)
            self.notes.append((text, False))
        else:
            logging.warning("sv08max_print: mesh_follow_step not used: %s", why)
            self.notes.append(("!! mesh_follow_step is not used: %s. Klipper's "
                               "own step stays, prints go on with it."
                               % (why,), True))

    def _follow_problem(self):
        """Why the step is left alone, or None."""
        if self.refused:
            return "this is not an SV08 Max"
        splitter = getattr(self.bed_mesh, 'splitter', None)
        was = getattr(splitter, 'split_delta_z', None)
        if type(was) not in (int, float) or not 0. < was < 1.:
            return "this Klipper has no such step"
        path = getattr(sys.modules.get(type(splitter).__module__), '__file__',
                       None)
        with open(path, 'rb') as f:
            if hashlib.sha256(f.read()).hexdigest() not in FOLLOW_FILES:
                return ("bed_mesh.py does not match a verified Sovol 2.1.9 or "
                        "Mainline v0.14.0 release")
        return None

    def _startup_notes(self, eventtime):
        """What the restart found. Sent a little later: at the moment Klipper
        is ready Mainsail does not listen yet, and Brian never saw the line
        about his calibration (P2.15.4)."""
        self._say_notes()
        return self.reactor.NEVER

    def _say_notes(self, repeat_only=False):
        for text, repeat in self.notes:
            if repeat or not repeat_only:
                if text.startswith('!! '):
                    self.gcode.respond_raw(text)
                else:
                    self.gcode.respond_info(text)

    def _homed_rails(self, homing_state, rails):
        # Homing Z gives a trusted Z reference again (see _abort).
        try:
            axes = list(homing_state.get_axes())
        except Exception:
            return
        if 2 in axes and self.park_blocked:
            self.park_blocked = False
            self.log.mark("Z homed: lift and park allowed again")

    def _shutdown(self):
        self.log.mark("klipper shutdown")
        self._log_row(self.reactor.monotonic())
        self.log.close()

    # ------------------------------------------------------------------
    # Is this the right printer, with the right files? (P2.15.0)
    # ------------------------------------------------------------------
    def _wrong_printer(self):
        """Why this is not an SV08 Max, or None. Brian: a file name only
        warns a person who reads it. preflight_checks does not turn it off."""
        settings = self._status(
            'configfile', self.reactor.monotonic()).get('settings', {})
        travel = []
        for axis in ('x', 'y'):
            try:
                top = float(settings['stepper_' + axis]['position_max'])
            except (KeyError, TypeError, ValueError):
                top = float('nan')
            travel.append(top)
        if all(TRAVEL_MIN <= t <= TRAVEL_MAX for t in travel):
            return None
        return ("WRONG PRINTER: Wingman is only for the Sovol SV08 Max, which "
                "moves about 500 x 500 mm. This one moves %s x %s mm "
                "(position_max of stepper_x and stepper_y in printer.cfg). "
                "The standard SV08 is not supported. Nothing is started."
                % tuple("?" if t != t else "%.0f" % t for t in travel))

    def _old_macros(self):
        """A macro file from before the new names asks for the old module, so
        it would not see that parking is blocked."""
        macros = self.printer.lookup_object(
            'gcode_macro _SVMAX_MACROS_VERSION', None)
        if macros is None:
            return None
        got = getattr(macros, 'variables', None) or {}
        # By version: with both files included Klipper mixes their settings,
        # and files up to P2.14.0 did not name themselves. Public versions
        # are plain numbers and start at 0.9.0, the P belongs to those before.
        version = str(got.get('version', ''))
        number = [int(n) for n in re.findall(r'\d+', version)]
        if re.match(r'\d+\.\d+\.\d+(-[a-zA-Z0-9._-]+)?$', version) or number >= [2, 15]:
            return None
        return ("OLD MACRO FILE: the macros loaded are %s, from before the "
                "files were renamed, and do not work with sv08max_print %s. "
                "At the top of printer.cfg, remove [include SV08_Macros.cfg] or "
                "[include SV08_Macros_Stock.cfg] and keep one of "
                "[include SV08Max_Macros.cfg] (buffer bypassed) or "
                "[include SV08Max_Macros_Stock.cfg] (buffer connected). Then "
                "restart Klipper." % (version or "of unknown version", VERSION))

    def _state_text(self):
        coef = self.state.get('nozzle_growth_mm_per_100c')
        babystep = self.state.get('z_offset_mm')
        return "nozzle growth %s, saved babystep %s" % (
            "%.4f mm per 100 C" % coef if coef else "not measured yet",
            "%+.3f mm" % babystep if babystep else "none")

    # ------------------------------------------------------------------
    # Small helpers
    # ------------------------------------------------------------------
    def log_dir(self):
        """Folder next to klippy.log (Mainsail's logs folder)."""
        args = self.printer.get_start_args()
        log_file = args.get('log_file')
        if log_file:
            return os.path.dirname(os.path.abspath(log_file))
        cfg = args.get('config_file')
        if cfg:
            return os.path.join(os.path.dirname(os.path.dirname(
                os.path.abspath(cfg))), 'logs')
        return '/tmp'

    def prune_logs(self):
        """Delete this module's own CSV logs older than log_keep_days.
        Only files named sv08max_session_*.csv (sv08_session_*.csv up to
        P2.14) or chamber_soak_*.csv."""
        folder = self.log_dir()
        cutoff = time.time() - self.log_keep_days * 86400.
        try:
            names = os.listdir(folder)
        except OSError:
            return
        for name in names:
            if not LOG_RE.match(name):
                continue
            path = os.path.join(folder, name)
            try:
                if os.path.getmtime(path) < cutoff:
                    os.remove(path)
                    logging.info("sv08max_print: removed old log %s", name)
            except OSError:
                pass

    def _state_path(self, name=STATE_FILE):
        cfg = self.printer.get_start_args().get('config_file')
        folder = os.path.dirname(os.path.abspath(cfg)) if cfg else '/tmp'
        return os.path.join(folder, name)

    def _load_state(self):
        path = self._state_path()
        # P2.15.0: the first start under the new name takes over what the old
        # file holds. The old file is only read, so going back finds it as it
        # was. A new file that is there but cannot be read is not replaced.
        old = not os.path.exists(path)
        if old:
            path = self._state_path(OLD_STATE_FILE)
        if not os.path.exists(path):
            return {}
        name = os.path.basename(path)
        try:
            with open(path) as fh:
                data = json.load(fh)
        except (OSError, IOError, ValueError) as e:
            logging.warning("sv08max_print: %s: %s", name, e)
            data = None
        if not isinstance(data, dict):
            self.state_problems.append("%s cannot be read" % (name,))
            return {}
        data = self._migrate_state(self._clean_state(data, name))
        if old and data:
            self.state_from_old = True
            if self.state_problems:
                # Not written: the message comes back at every start, and a
                # repaired old file is taken over (P2.15.3)
                return data
            self.state = {}
            try:
                self._save_state(data)
            except self.printer.command_error:
                # used from memory; tried again at the next start
                logging.warning("sv08max_print: %s not written", STATE_FILE)
        return data

    def _clean_state(self, data, name):
        """The entries that are used, in the form they are used in: a number
        in quotes counts as that number, anything else that is no number is
        left out and reported. NaN would be passed on to the Z offset.
        P2.15.2 (Astra: a babystep in quotes stopped the first start)."""
        data = dict(data)
        for key in STATE_NUMBERS:
            value = data.get(key)
            if value is None:
                continue
            number = self._number(value)
            if number is None:
                del data[key]
                self.state_problems.append(
                    "%s in %s is not a number" % (key, name))
            elif (key == 'nozzle_growth_mm_per_100c' and not
                  GROWTH_MIN - EPS <= number <= GROWTH_MAX + EPS):
                # The calibration saves nothing outside this range, so a
                # value like this was not measured (P2.15.3, Astra)
                del data[key]
                self.state_problems.append(
                    "%s in %s is %g, outside %.2f to %.2f"
                    % (key, name, number, GROWTH_MIN, GROWTH_MAX))
            elif not isinstance(value, (int, float)):
                data[key] = number
        # P2.15.3 (Astra found it, Brian set 0.30 mm): a babystep fine-tunes a
        # first layer of about 0.3 mm. More than that is no fine-tuning, and
        # downward it would press the nozzle into the bed. One from before
        # P2.12 is set aside anyway (_migrate_state).
        babystep = data.get('z_offset_mm') or 0.
        if (data.get('z_offset_rev') == Z_OFFSET_REV
                and abs(babystep) > Z_OFFSET_MAX + EPS):
            del data['z_offset_mm']
            self.state_problems.append(
                "the saved babystep in %s is %+.3f mm, more than %.2f, and is "
                "not used" % (name, babystep, Z_OFFSET_MAX))
        if 'z_offset_mm' not in data:
            data.pop('z_offset_saved', None)
        for key, kind in STATE_KINDS:
            if data.get(key) is not None and not isinstance(data[key], kind):
                del data[key]
                self.state_problems.append(
                    "%s in %s has the wrong form" % (key, name))
        # P2.15.3 (Astra): the past runs are compared at the end of a
        # calibration, after all its touches
        runs = data.get('nozzle_growth_runs')
        if runs:
            good = [r for r in runs if self._run_ok(r)]
            if len(good) < len(runs):
                data['nozzle_growth_runs'] = good
                self.state_problems.append(
                    "%d of %d past nozzle growth runs in %s left out"
                    % (len(runs) - len(good), len(runs), name))
        approved = data.get('nozzle_growth_approved')
        if approved:
            # Only shown, never calculated with: the value itself stays
            fixed = dict(approved)
            times = fixed.get('runs', ['?'])
            if not (isinstance(times, list)
                    and all(isinstance(t, str) for t in times)):
                fixed['runs'] = ['?']
            if not isinstance(fixed.get('time', ''), str):
                fixed['time'] = '?'
            if fixed != approved:
                data['nozzle_growth_approved'] = fixed
                self.state_problems.append(
                    "the date of the nozzle growth approval in %s cannot be "
                    "read (the value is used)" % (name,))
        return data

    @staticmethod
    def _number(value):
        """A finite number, or None. Text counts when it reads as one."""
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if math.isfinite(number) else None

    def _run_confirms(self, run):
        """Can this past run, together with a new one, replace the value in
        use? Only if it still shows two pairs that agree and gave this
        result. P2.15.4 (Astra): an entry without pairs, or with "false" in
        quotes, counted as a yes."""
        pairs = run.get('pairs')
        return (run.get('rev', 0) >= GROWTH_RUN_REV
                and run.get('consistent') is True
                and isinstance(pairs, list) and len(pairs) == 2
                and all(self._number(v) is not None
                        for v in pairs + [run.get('coef')])
                and abs(pairs[0] - pairs[1]) <= GROWTH_AGREE + 2e-6
                and abs(run['coef'] - pairs[1]) <= 2e-6)

    def _run_ok(self, run):
        """A past growth run in a form the calibration and SVMAX_SETTINGS can
        use, runs from before P2.7.6 (without pairs) included."""
        def number(value):
            return (isinstance(value, (int, float))
                    and self._number(value) is not None)
        if not isinstance(run, dict) or not number(run.get('coef')):
            return False
        pairs = run.get('pairs')
        return (isinstance(run.get('time'), str)
                and number(run.get('rev', 0))
                and number(run.get('unc') or 0.)
                and (not pairs or (isinstance(pairs, list) and len(pairs) == 2
                                   and all(number(p) for p in pairs))))

    @staticmethod
    def _migrate_state(data):
        """P2.7.4 and earlier saved every calibration run straight into
        nozzle_growth_mm_per_100c, the value auto uses. From P2.7.5 that value
        is set only when a run is approved. A value without that
        approval record came from one run: it is taken out of use (kept as
        nozzle_growth_unapproved for reference), and the old runs stay in the
        history but cannot approve a value. In memory only; the file follows
        at the next save."""
        if ('nozzle_growth_mm_per_100c' in data
                and not data.get('nozzle_growth_approved')):
            data = dict(data)
            data['nozzle_growth_unapproved'] = {
                'coef': data.pop('nozzle_growth_mm_per_100c'),
                'unc': data.pop('nozzle_growth_uncertainty', None),
                'measured': data.get('nozzle_growth_measured')}
            logging.info("sv08max_print: nozzle growth %s from a single run "
                         "(saved before P2.7.5) is not used; run "
                         "NOZZLE_GROWTH_CALIBRATE",
                         data['nozzle_growth_unapproved']['coef'])
        # P2.12.0: the growth correction counts from another temperature and
        # the mesh is no longer anchored, so a babystep saved before made up
        # for a height that is gone. It is set aside, not applied.
        try:
            old_z = float(data.get('z_offset_mm') or 0.)
        except (TypeError, ValueError):
            old_z = 0.
        if old_z and data.get('z_offset_rev') != Z_OFFSET_REV:
            data = dict(data)
            data.pop('z_offset_mm')
            data['z_offset_old_mm'] = old_z
            logging.info("sv08max_print: the saved babystep %+.4f mm is from "
                         "before P2.12 and is not used", old_z)
        return data

    def _save_state(self, updates=None):
        """Write the state file with these updates, and only then use them:
        if the write fails, the live state and the file both stay as they
        were (Astra, P2.7.3)."""
        new = dict(self.state)
        new.update(updates or {})
        path = self._state_path()
        try:
            tmp = path + '.tmp'
            with open(tmp, 'w') as fh:
                json.dump(new, fh, indent=1, sort_keys=True)
            os.rename(tmp, path)
        except (OSError, IOError):
            logging.exception("sv08max_print: state not saved")
            raise self.printer.command_error(
                "Could not write %s; nothing changed" % (path,))
        self.state = new

    def _status(self, name, now):
        obj = self.printer.lookup_object(name, None)
        if obj is None or not hasattr(obj, 'get_status'):
            return {}
        try:
            return obj.get_status(now)
        except Exception:
            return {}

    def _temp(self, name, now):
        try:
            return float(self._status(name, now).get('temperature', 'nan'))
        except (TypeError, ValueError):
            return float('nan')

    def _printing(self, now):
        if self.print_stats is None:
            return False
        return self.print_stats.get_status(now).get('state') in PRINT_STATES

    def _run(self, lines):
        self.gcode.run_script_from_command("\n".join(lines))

    def _homed(self, now):
        homed = self.toolhead.get_status(now).get('homed_axes', '')
        return all(a in homed for a in 'xyz')

    def _probe_offsets(self):
        if self.probe is None or not hasattr(self.probe, 'get_offsets'):
            return (0., 0., 0.)
        return self.probe.get_offsets()

    def _set_phase(self, phase, now=None):
        self.phase = phase
        if self.log.active():
            self.log.mark("phase " + phase)

    def _limits(self):
        """Nozzle XY range that is on the bed and inside the mesh area
        (bed_mesh mesh_min/mesh_max, 2 mm inside)."""
        lo = hi = None
        # orig_config holds the configured area; bmc.mesh_min/max shrink to
        # the part during an adaptive mesh, so they are not used here.
        orig = getattr(getattr(self.bed_mesh, 'bmc', None), 'orig_config', None)
        if isinstance(orig, dict) and orig.get('mesh_max') not in (None, (0., 0.)):
            lo, hi = orig.get('mesh_min'), orig.get('mesh_max')
        if lo is None:
            st = self._status('configfile', self.reactor.monotonic())
            mesh = st.get('settings', {}).get('bed_mesh', {})
            lo = mesh.get('mesh_min', (15., 15.))
            hi = mesh.get('mesh_max', (475., 485.))
        def pair(v, default):
            try:
                if isinstance(v, str):
                    v = [float(x) for x in v.split(',')]
                return float(v[0]), float(v[1])
            except (TypeError, ValueError, IndexError):
                return default
        lx, ly = pair(lo, (15., 15.))
        hx, hy = pair(hi, (475., 485.))
        return (lx + 2., ly + 2., hx - 2., hy - 2.)

    def _travel(self):
        """Nozzle travel from [stepper_x] / [stepper_y] position_min and
        position_max (the pre-flight check for the first-layer area)."""
        st = self._status('configfile', self.reactor.monotonic())
        settings = st.get('settings', {})
        out = []
        for axis in ('x', 'y'):
            sec = settings.get('stepper_' + axis, {})
            try:
                out.append((float(sec['position_min']),
                            float(sec['position_max'])))
            except (KeyError, TypeError, ValueError):
                out.append(None)
        if None in out:
            lx0, ly0, lx1, ly1 = self._limits()
            return (lx0, ly0, lx1, ly1)
        return (out[0][0], out[1][0], out[0][1], out[1][1])

    def _has_macro(self, name):
        return self.printer.lookup_object('gcode_macro ' + name,
                                          None) is not None

    def _restore_touch_spot(self):
        if self.zoc is not None and self.touch_base is not None:
            self.zoc.endstop_x_pos, self.zoc.endstop_y_pos = self.touch_base

    def _paused(self):
        st = self._status('pause_resume', self.reactor.monotonic())
        return bool(st.get('is_paused'))

    # ------------------------------------------------------------------
    # Timer: hotend fan watch, toolhead board watch, session log rows
    # ------------------------------------------------------------------
    def _tick(self, eventtime):
        if self.printer.is_shutdown():
            return self.reactor.NEVER
        # Each job by itself: a fault in one must not keep the next from its
        # work, and the owner reads it once (P2.15.5, stabilization review)
        for name, job, guards in (
                ("hotend fan watch", self._watch_hotend_fan, True),
                ("toolhead board protection", self._watch_toolhead, True),
                ("watch for the end of the print", self._watch_print_end,
                 False),
                ("print head warm-up", self._head_sample, False),
                ("session log", self._log_tick, False)):
            try:
                job(eventtime)
            except Exception:
                logging.exception("sv08max_print: error in the %s", name)
                # Counts as said only when the console took it (Astra)
                if name not in self.tick_faults and self._report(
                        "!! Wingman: error in the %s, see klippy.log. %s" % (
                            name, "It may not protect the printer now: "
                            "cancel the print. Let it cool down until the "
                            "duct fans have stopped, then restart Klipper."
                            if guards else
                            "After this print, when the duct fans have "
                            "stopped, restart Klipper.")):
                    self.tick_faults.add(name)
        return eventtime + TICK

    def _log_tick(self, now):
        if self.log.active():
            self._log_row(now)
            self._log_maybe_close(now)

    def _report(self, raw=None, mark=None):
        """What a protection says: to the console, to the session log. A
        fault in here never reaches the caller, so words can never keep a
        protection from acting (P2.15.5). False if something was not said."""
        done = True
        for say, text in ((self.gcode.respond_raw, raw),
                          (self.log.mark, mark)):
            try:
                if text is not None:
                    say(text)
            except Exception:
                done = False
                logging.exception("sv08max_print: not reported: %s", text)
        return done

    def _watch_hotend_fan(self, now):
        """While START_PRINT, HEAT_SOAK, NOZZLE_GROWTH_CALIBRATE or
        PROBE_DRIFT_MEASURE holds the G-code queue, Sovol's hotend fan check cannot run. Same rule here:
        fan on, nozzle above 60 C, under hotend_fan_min_rpm for 6 s. Klipper
        is then shut down, which turns every heater off at once. Turning only
        the nozzle off from here could leave one of Sovol's temperature waits
        (inside CLEAN_NOZZLE or the touch-off) waiting for ever."""
        if self.watching is None or self.hotend_fan_rpm <= 0.:
            self.fan_low_since = None
            return
        fan = self._status('heater_fan ' + self.hotend_fan, now)
        rpm = fan.get('rpm')
        ext = self._temp('extruder', now)
        if (fan.get('speed', 0.) > 0. and rpm is not None
                and not math.isnan(ext) and ext > HOTEND_FAN_MIN_TEMP
                and rpm < self.hotend_fan_rpm):
            if self.fan_low_since is None:
                self.fan_low_since = now
            elif now - self.fan_low_since >= HOTEND_FAN_SECONDS:
                msg = ("Hotend fan at %.0f RPM (under %.0f) during %s. Klipper "
                       "stopped to turn all heaters off."
                       % (rpm, self.hotend_fan_rpm, self.watching))
                self._report(mark=msg)
                # _shutdown writes the last row, with this message
                self.printer.invoke_shutdown(msg)
        else:
            self.fan_low_since = None

    def _log_row(self, now):
        if not self.log.active():
            return
        cs = self._status('sv08max_chamber', now)
        hout = self._status('heater_generic chamber_outlet', now)
        fin = self._status('fan_generic chamber_in', now)
        fout = self._status('fan_generic chamber_out', now)
        bed = self._status('heater_bed', now)
        ext = self._status('extruder', now)
        ps = self._status('print_stats', now)
        gm = self._status('gcode_move', now)
        info = ps.get('info') or {}
        origin = gm.get('homing_origin')
        nan = float('nan')
        self.log.row(now, {
            'phase': self.phase,
            'print_state': ps.get('state', ''),
            'layer': info.get('current_layer') or '',
            'chamber_goal_c': cs.get('goal', nan),
            'chamber_air_c': self._temp('temperature_sensor chamber_air', now),
            'outlet_target_c': hout.get('target', nan),
            'outlet_c': hout.get('temperature', nan),
            'outlet_power': hout.get('power', nan),
            'duct_fans_pct': fin.get('speed', nan) * 100. if fin else nan,
            'fan_in_rpm': fin.get('rpm') or 0.,
            'fan_out_rpm': fout.get('rpm') or 0.,
            'bed_target_c': bed.get('target', nan),
            'bed_c': bed.get('temperature', nan),
            'bed_power': bed.get('power', nan),
            'hotend_target_c': ext.get('target', nan),
            'hotend_c': ext.get('temperature', nan),
            'hotend_power': ext.get('power', nan),
            'toolhead_board_c': self._temp(self.toolhead_obj, now),
            'z_offset_mm': float(origin[2]) if origin is not None else nan,
            'probe_z_mm': (self.soak_z_now if self.soak_z_now is not None
                           else nan),
            'drift_nm_s': (self.soak_rate_now if self.soak_rate_now is not None
                           else nan)})

    def _log_maybe_close(self, now):
        # After the print ends, keep logging the cooldown until the chamber
        # duct fans have stopped (or 90 minutes, whichever comes first).
        if self.log.ended_at is None or self.phase not in ('end', 'idle'):
            return
        cs = self._status('sv08max_chamber', now)
        cooling = cs.get('fans_on') or cs.get('goal', 0.) > 0.
        if not cooling or now - self.log.ended_at > 5400.:
            self.log.mark("log closed")
            self._log_row(now)
            self.log.close()
            self._set_phase('idle')

    def _watch_print_end(self, now):
        # A print that stops on an error never runs END_PRINT. Treat the
        # print leaving the printing state as its end, so the session log
        # still records the cooldown and closes, the job is closed and
        # Sovol's touch spot is put back.
        state = (self.print_stats.get_status(now).get('state')
                 if self.print_stats is not None else None)
        if self.pa_req is not None and state not in PRINT_STATES:
            # Asked for in a file that ended before START_PRINT finished:
            # it must not reach the next file (Astra, P2.8.0).
            self.pa_req = None
            self.gcode.respond_info("PA tower: the print ended before the "
                                    "first layer; request dropped.")
        # The job alone decides (Astra, P2.8.1): the log's end time belongs to
        # an earlier print when no new log was opened (log_session: False, or
        # the file could not be written).
        if self.job is None or self.start_active:
            return
        if state in PRINT_STATES:
            self.seen_printing = True
        elif self.seen_printing and state in ('error', 'cancelled',
                                              'complete'):
            self.log.mark("print " + state)
            self.log.end(now)
            self._pa_stop(None, "print " + state)
            self._finish_job(keep_save=(state == 'complete'))

    def _sd_start(self):
        """SDCARD_PRINT_FILE or M24: a file is running from here on."""
        self.sd_started = True

    def _new_file(self):
        """virtual_sdcard loaded or cleared a file: a different print from
        here on. Nothing of the last one may carry over: its chamber heat
        and RESUME goal, its job, its pause (the position RESUME returns to,
        the 30 min heater timer and the bed and nozzle targets saved for
        RESUME), the bed and nozzle heat of an abandoned print, a PA tower
        or request, the protection cap, a latched warning (Astra, P2.8.0 to
        P2.8.2). A manual pre-heat goes on, and with it the time already
        counted against a missing board reading. This is the only place a print from a file gets a fresh
        protection state, so a second START_PRINT in one file cannot lift
        the cap. M24 resumes the same file and does not come here."""
        # A bare M25 stops the file without PAUSE's flag or timer, and Sovol
        # clears print_stats before this event, so ask virtual_sdcard itself.
        # must_pause_work also stays set after a cancel: sd_started tells the
        # two apart, so a manual pre-heat after a cancel goes on (Astra,
        # P2.8.3).
        sd = self.printer.lookup_object('virtual_sdcard', None)
        raw_pause = self.sd_started and getattr(sd, 'must_pause_work', False)
        self.sd_started = False
        self.file_seq += 1
        now = self.reactor.monotonic()
        if self.chamber is not None:
            self.chamber.file_reset()
        paused = self._paused()
        abandoned = (self.job is not None and self.seen_printing
                     and not self.start_active)
        if abandoned:
            self.log.mark("file replaced or cleared")
            self.log.end(now)
            self._finish_job(keep_save=False)
        if abandoned or paused or raw_pause:
            # An unfinished print is given up here: its bed and nozzle heat
            # goes too. (The timer that would end it is cancelled below.)
            self._try_run(["M104 S0", "M140 S0"])
        if paused:
            # Klipper keeps the old pause across a file change: PAUSE would be
            # ignored and RESUME would move to the old file's position.
            self._try_run(["CLEAR_PAUSE"])
            self._try_run(["UPDATE_DELAYED_GCODE ID=_pause_heater_off "
                           "DURATION=0"])
        for macro, var in (('_PAUSE_HEAT_OFF', 'active'),
                           ('PAUSE', 'is_pausing')):
            # is_pausing stays True if a PAUSE failed half way; every later
            # PAUSE would then be skipped.
            obj = self.printer.lookup_object('gcode_macro ' + macro, None)
            if getattr(obj, 'variables', {}).get(var):
                self._try_run(["SET_GCODE_VARIABLE MACRO=%s VARIABLE=%s "
                               "VALUE=False" % (macro, var)])
        tower = self._tower()
        running = tower is not None and tower.is_active()
        self._pa_stop(None, "new file")
        if running and not self.pa_stuck:
            try:
                self.gcode.respond_info(
                    "A tuning tower from an earlier print was still running: "
                    "ended. For a PA tower, click INITIALIZE_PA_TUNING after "
                    "pressing print.")
            except Exception:
                logging.exception("sv08max_print: end of tower not reported")
        since = self.th_invalid_since
        self._toolhead_reset()
        if self._chamber_heat_on(now):
            self.th_invalid_since = since

    def _finish_job(self, keep_save):
        """Close the current job. A babystep can still be saved after a
        print that ended normally, with the nozzle growth that was in the
        offset; not after a cancel, an error, or a start that never reached
        printing."""
        job = self.job
        printed = job is not None and job.get('started') is not None
        self.last_print = ({'growth': self.growth_applied}
                           if keep_save and printed else None)
        self.job = None
        self.growth_applied = self.zero_fix = 0.
        self._set_phase('end')
        self._restore_touch_spot()

    def _toolhead_limit(self):
        """Klipper's shutdown limit (max_temp) for the toolhead sensor, or
        None when it has none to go by. Without max_temp in printer.cfg, as
        in Sovol's file, the sensor's default is 99999999.9 C, and Klipper
        reports it like a real limit (Astra, P2.13.0)."""
        st = self._status('configfile', self.reactor.monotonic())
        sec = st.get('settings', {}).get(self.toolhead_obj.lower(), {})
        try:
            value = float(sec.get('max_temp'))
        except (TypeError, ValueError):
            return None
        return value if 0. < value <= TOOLHEAD_LIMIT_MAX else None

    def _toolhead_static_problem(self):
        """Why the configured sensor cannot protect anything, or None."""
        if self.printer.lookup_object(self.toolhead_obj, None) is None:
            # Sovol's 2.1.9 printer.cfg has no toolhead sensor at all
            return ("no [%s] section: add it to printer.cfg with sensor_type: "
                    "temperature_mcu, sensor_mcu: extra_mcu, min_temp: 0 and "
                    "max_temp: 100" % (self.toolhead_obj,))
        if self.toolhead_limit is None:
            return ("[%s] has no usable max_temp: add min_temp: 0 and "
                    "max_temp: 100 to it in printer.cfg"
                    % (self.toolhead_obj,))
        return None

    def _toolhead_valid(self, now):
        """(ok, reading or nan, problem text)."""
        if self.toolhead_problem:
            return False, float('nan'), self.toolhead_problem
        temp = self._temp(self.toolhead_obj, now)
        if math.isnan(temp) or temp <= -50. or temp > 200.:
            return False, temp, "%s has no valid reading" % (
                self.toolhead_sensor,)
        return True, temp, None

    def _toolhead_levels(self):
        lim = self.toolhead_limit
        return lim - self.toolhead_margin, lim - self.toolhead_off_margin

    def _toolhead_reset(self):
        """A new print starts with a fresh protection state: a warning
        latched before the print does not hide this print's first
        crossing (Astra, P2.8 design review)."""
        self.toolhead_warned = False
        self.th_step_at = self.th_step_temp = None
        self.th_off_done = False
        self.th_floor_said = False
        self.th_invalid_since = None
        self.th_hist = []

    def _chamber_heat_on(self, now):
        """Chamber heat is wanted: a goal, a goal saved for RESUME, or a
        native outlet tune."""
        if self.chamber is None:
            return False
        st = self.chamber.get_status(now)
        return (st.get('goal', 0.) > 0. or st.get('resume_goal', 0.) > 0.
                or bool(st.get('tuning')))

    def _heat_refusal(self, now):
        """Why new chamber heat must not start, or None: the toolhead board
        has no valid reading or is at its heat-off level. Called by
        sv08max_chamber before a session starts from off, before RESUME
        restores one and before an outlet tune (Astra, P2.8.0)."""
        if self.refused:
            return self.refused
        if not self.toolhead_protect:
            return None
        ok, temp, problem = self._toolhead_valid(now)
        if not ok:
            return "toolhead board protection: %s" % (problem,)
        off_at = self._toolhead_levels()[1]
        if temp >= off_at:
            return ("toolhead board at %.1f C (heat-off level %.0f C)"
                    % (temp, off_at))
        return None

    def _outlet_text(self, now):
        """What the outlet was doing, for the protection log lines. Asked
        for before the heat goes down, so it must not fail (P2.15.5)."""
        st = self._status('heater_generic chamber_outlet', now)
        try:
            return "outlet %.1f/%.1f C, power %.0f%%" % (
                st.get('temperature', float('nan')), st.get('target', 0.),
                st.get('power', 0.) * 100.)
        except Exception:
            return "outlet not known"

    def _watch_toolhead(self, now):
        """Toolhead board protection, every second.
        - Warning at limit - toolhead_warn_margin (93 C), always.
        - During a print, with toolhead_protect: the chamber goal drops by
          toolhead_protect_step at the warning, never below
          toolhead_protect_min_goal. 5 minutes after a step it steps again
          unless the board is below the warning level and at least 1 C
          cooler than at that step (a hot plateau counts as hot); a rise of
          2 C within 2 minutes steps again at once (at most once a minute).
          The lower goal holds for the rest of the print, pause and resume
          included (sv08max_chamber cap).
        - At limit - toolhead_heat_off_margin (96 C): chamber heat off for
          the rest of the print, with an alert. Klipper's own shutdown at
          the limit (100 C) stays the backstop.
        - No valid reading for 10 s while chamber heat is on: chamber heat
          off, every time it happens (protected heating needs a valid
          reading). New heat is refused meanwhile (_heat_refusal).
        - Crossing the warning level with no chamber heat on: the first step
          is taken when heat is asked for, if the board is still that hot.
        - An outlet PID tune counts as chamber heat; stopping one shuts
          Klipper down (sv08max_chamber.protect_cap).
        Below the warning level by TOOLHEAD_REARM the warning re-arms."""
        ok, temp, problem = self._toolhead_valid(now)
        protect = self.toolhead_protect and self.chamber is not None
        if not ok:
            if not (protect and self._chamber_heat_on(now)):
                self.th_invalid_since = None
                return
            if self.th_invalid_since is None:
                self.th_invalid_since = now
            # No one-shot flag: heat still on after the allowance is always
            # acted on; ending the session stops the repeats (Astra, P2.8.0).
            if now - self.th_invalid_since >= TOOLHEAD_INVALID:
                self._toolhead_heat_off(now, problem)
            return
        self.th_invalid_since = None
        self.th_hist.append((now, temp))
        while self.th_hist and self.th_hist[0][0] < now - TOOLHEAD_FAST_WINDOW:
            self.th_hist.pop(0)
        warn_at, off_at = self._toolhead_levels()
        limit = self.toolhead_limit
        # At the heat-off level, act once, and again whenever chamber heat
        # is on (a manual session started while this hot is ended at once).
        if temp >= off_at and (not self.th_off_done or (
                protect and self._chamber_heat_on(now))):
            self.th_off_done = True
            msg = ("Toolhead board %.1f C, %.0f C from its %.0f C shutdown "
                   "limit" % (temp, limit - temp, limit))
            if protect:
                self._toolhead_heat_off(now, msg)
            else:
                self._report("!! %s (toolhead_protect off: chamber "
                             "unchanged)" % (msg,), msg)
        if temp >= warn_at and not self.toolhead_warned:
            self.toolhead_warned = True
            msg = ("Toolhead board %.1f C reached its %.0f C warning level "
                   "(Klipper shuts down at %.0f C)" % (temp, warn_at, limit))
            self._report("!! " + msg, msg)
            self._protect_step(now, temp, "reached %.1f C" % (temp,))
        elif self.toolhead_warned:
            if temp < warn_at - TOOLHEAD_REARM:
                self.toolhead_warned = False
                self.th_step_at = self.th_step_temp = None
                self.th_off_done = False
                self.th_floor_said = False
                self.log.mark("toolhead board %.1f C: warning re-armed"
                              % (temp,))
            elif self.th_step_at is not None:
                since = now - self.th_step_at
                # rise within the window, counted only since the last step
                low = min([t for tt, t in self.th_hist
                           if tt >= self.th_step_at] or [temp])
                if since >= TOOLHEAD_FAST_GAP and temp - low >= TOOLHEAD_FAST_RISE:
                    self._protect_step(now, temp, "still rising fast, %+.1f C "
                                       "in %.0f s" % (temp - low,
                                                      TOOLHEAD_FAST_WINDOW))
                elif since >= TOOLHEAD_RECHECK and (
                        temp >= warn_at
                        or temp > self.th_step_temp - TOOLHEAD_COOLED):
                    self._protect_step(now, temp, "still %.1f C after %.0f "
                                       "min" % (temp, since / 60.))
            elif temp >= warn_at and self._chamber_heat_on(now):
                # The warning came while no chamber heat was on: first step
                # now that there is a goal to lower (Astra, P2.8.0).
                self._protect_step(now, temp, "already %.1f C when chamber "
                                   "heat was asked for" % (temp,))

    def _protect_step(self, now, temp, why):
        """One protection step: lower the chamber goal cap by
        toolhead_protect_step, not below the floor. Only during a print."""
        if not (self.toolhead_protect and self.chamber is not None
                and self._printing(now)):
            return
        base = self.chamber.protect_base()
        if base <= 0.:
            # Nothing to lower: the step waits until heat is asked for.
            self.th_step_at = self.th_step_temp = None
            return
        self.th_step_at = now
        self.th_step_temp = temp
        new = max(self.toolhead_floor, base - self.toolhead_step)
        if new >= base:
            # Nothing to lower, but the step is used: hold the print at the
            # floor, so a higher goal asked for next does not skip it
            # (Astra, P2.8.1).
            self.chamber.protect_cap(new, "toolhead board protection")
            msg = ("Toolhead board %.1f C (%s): chamber goal %.0f C is already "
                   "at or below the %.0f C protection floor, so it is not "
                   "lowered. Goals above %.0f C are held at %.0f C for the "
                   "rest of this print"
                   % (temp, why, base, new, new, new))
            if not self.th_floor_said:      # once, not every 5 minutes
                self.th_floor_said = True
                self.gcode.respond_raw("!! " + msg)
            self.log.mark(msg)
            return
        reason = "toolhead board %.1f C, %s" % (temp, why)
        outlet = self._outlet_text(now)
        self.chamber.protect_cap(new, reason)
        self.log.mark("chamber goal capped at %.0f C: %s (%s)"
                      % (new, reason, outlet))

    def _toolhead_heat_off(self, now, why):
        """Chamber heat off: for the rest of the print when printing, or
        the manual session ends. sv08max_chamber reports it."""
        if self.chamber is None:
            return
        outlet = self._outlet_text(now)
        if self.chamber.protect_cap(0., why):
            if self.toolhead_limit and not self.printer.is_shutdown():
                self.gcode.respond_raw(
                    "!! If the toolhead board keeps rising, Klipper shuts the "
                    "printer down at %.0f C." % (self.toolhead_limit,))
        else:
            self.gcode.respond_raw("!! %s. Chamber heat is already off."
                                   % (why,))
        self.log.mark("chamber heat off: %s (%s)" % (why, outlet))

    # ------------------------------------------------------------------
    # Print start
    # ------------------------------------------------------------------
    def cmd_svmax_print_start(self, gcmd):
        """_SVMAX_PRINT_START: the whole print start, called by START_PRINT
        with the slicer's parameters. Every step runs inside one try block,
        so an error from any step, Sovol's own steps included, goes through
        _abort: heat off before any motion, temporary changes put back, job
        closed, then the error is raised. The same happens for a console
        start and for a file print (where Mainsail's on_error_gcode runs
        CANCEL_PRINT afterwards)."""
        if self.start_active:
            raise gcmd.error("START_PRINT is already running")
        if self.refused:
            # Before anything else. A slicer may have heated already: off,
            # with no motion. The cancel that Mainsail runs after a failed
            # file does not lift or park either: get_status reports
            # park_blocked for as long as this printer is refused.
            self._heat_off()
            raise gcmd.error(self.refused)
        now = self.reactor.monotonic()
        if (self.job is not None and self._printing(now)
                and self.job.get('file') == self.file_seq):
            # The same file sent START_PRINT twice. Refused before anything
            # is reset, so it cannot lift a protection cap (Astra, P2.8.0).
            raise gcmd.error("START_PRINT was already run for this print")
        job = self._parse_job(gcmd)
        self._say_notes(repeat_only=True)
        job['file'] = self.file_seq
        self.job = job
        self.last_print = None
        self.seen_printing = self._printing(now)
        self.touch_spot = self.prime_plan = None
        self.growth_applied = self.zero_fix = 0.
        self.snaps = {}
        self.prime_e = None
        self.z_doubt = False
        if not self._printing(now):
            # Started from the console. A print from a file got its fresh
            # protection state when the file was loaded (_new_file).
            self._toolhead_reset()
            if self.chamber is not None:
                self.chamber.clear_cap()
        if self.log_session:
            self.log.open(now, "START_PRINT bed %.0f hotend %.0f chamber %.0f"
                          % (job['bed'], job['hotend'], job['chamber']))
        self.start_active = True
        self.watching = "the print start"
        try:
            self._pa_leftover(gcmd)
            self._start_sequence(gcmd, job)
        except Exception as e:
            self.pa_req = None
            self._abort(gcmd, e)
            raise
        finally:
            self.start_active = False
            self.watching = None
            self.fan_low_since = None

    def _parse_job(self, gcmd):
        job = {
            'bed': gcmd.get_float('BED_TEMP', 0., minval=0.),
            'hotend': gcmd.get_float('EXTRUDER_TEMP', 0., minval=0.),
            'chamber': gcmd.get_float('CHAMBER_TEMP', 0., minval=0.),
            'soak': gcmd.get_int('SOAK', 1),
            'touch_check': gcmd.get_int('TOUCH_CHECK', 1),
            'area': None, 'started': None}
        vals = [gcmd.get_float(k, None) for k in ('X0', 'Y0', 'X1', 'Y1')]
        if all(v is not None for v in vals):
            x0, y0, x1, y1 = vals
            if x1 > x0 and y1 > y0:
                job['area'] = (x0, y0, x1, y1)
        return job

    def _start_sequence(self, gcmd, job):
        self._set_phase('preflight')
        if self.preflight:
            self._preflight(gcmd, job)
        area = ("first layer X%.0f-%.0f Y%.0f-%.0f"
                % (job['area'][0], job['area'][2], job['area'][1],
                   job['area'][3])
                if job['area'] else "no first-layer area from the slicer")
        gcmd.respond_info(
            "Print start: bed %.0f C, hotend %.0f C, chamber %s, soak %s%s, %s"
            % (job['bed'], job['hotend'],
               ("%.0f C" % job['chamber']) if job['chamber'] > 0. else "off",
               "on" if (job['soak'] and self.soak_mode != 'off') else "off",
               " with touch check" if self._check_wanted(job) else "", area))
        saved = self._saved_offset()
        if saved:
            gcmd.respond_info("Saved Z babystep %+.3f mm will be applied"
                              % (saved,))
        coef, source = self._growth_source()
        gcmd.respond_info("Nozzle growth: %s" % (
            ("%.4f mm per 100 C, %s: %+.3f mm at %.0f C"
             % (coef, source, self._growth_for(job['hotend']),
                job['hotend'])) if coef > 0. else source))
        if coef <= 0. and self.growth_cfg is None:
            gcmd.respond_info(
                "NOT MEASURED YET: how much this nozzle grows when hot. The "
                "first-layer height is not adjusted for the print temperature, "
                "so PLA and ASA will not both be right. Run "
                "NOZZLE_GROWTH_CALIBRATE once.")
        old_z = self.state.get('z_offset_old_mm')
        if old_z:
            gcmd.respond_info(
                "The Z babystep %+.3f mm saved before P2.12 is NOT used: the "
                "height is worked out differently now. Watch the first layer. "
                "Z_OFFSET_SAVE or Z_OFFSET_CLEAR ends this message." % (old_z,))
        self._buffer_start(gcmd)
        # Sovol's own first steps
        first = ["CLEAR_PAUSE"]
        if self._has_macro('_PAUSE_HEAT_OFF'):
            first.append("SET_GCODE_VARIABLE MACRO=_PAUSE_HEAT_OFF "
                         "VARIABLE=active VALUE=False")
        if self.chamber is not None:
            first.append("CHAMBER_RESUME CLEAR=1")
        first += ["BED_MESH_CLEAR", "SET_GCODE_OFFSET Z=0", "G28"]
        self._run(first)
        # Bed, chamber and hotend pre-warm together, then the soak
        self._head_start(gcmd, job)
        self._heat(gcmd, job)
        self._soak_guard(gcmd, job, "at the end of heat-up")
        clean = False              # the touch check left the nozzle clean
        if job['soak'] and self.soak_mode != 'off':
            threshold, origin = self._soak_threshold(self.soak_quality, 0.)
            verify = self._check_wanted(job)
            began = self.reactor.monotonic()
            soak = self._heat_soak(
                gcmd, self.soak_mode, threshold, origin,
                self.soak_min * 60., self.soak_max * 60.,
                self.soak_truth and not verify,
                check=lambda: self._soak_guard(gcmd, job),
                after="The touches decide." if verify else "Continuing.",
                strict=True)
            self._soak_guard(gcmd, job)
            self._head_wait(gcmd, job)
            if verify:
                clean = self._touch_check(gcmd, job, began, threshold,
                                          soak['result'] == 'done')
        self._show(None)
        # Sovol's nozzle clean and touch-off, on this print's touch spot
        self._checkpoint(gcmd, "before the touch-off")
        self._touch_prep(gcmd)
        if not clean:
            self._run(["CLEAN_NOZZLE"])
        self._handoff_guard(gcmd, job, clean)
        if self._has_mainline_tap():
            self._mainline_touch_off(gcmd, job)
        else:
            self._wrap_contact()       # record only the touch-off's contacts
            self._run(["SET_GCODE_OFFSET Z=0",
                       "Z_OFFSET_CALIBRATION METHOD=force_overlay BED_TEMP=%.1f "
                       "EXTRUDER_TEMP=%.1f" % (job['bed'], self.touch_temp)])
        self._touch_done(gcmd)
        self._checkpoint(gcmd, "after the touch-off")
        # Sovol's gantry leveling and Z home, then the mesh
        self._set_calibrated(True)
        self._run(["M400", "QUAD_GANTRY_LEVEL", "G28 Z"])
        self._mesh(gcmd)
        self._set_calibrated(False)
        self._checkpoint(gcmd, "after the mesh")
        # Print temperature, Z offset, prime. Both heaters must still be as
        # Sovol's touch-off left them: setting the nozzle here would turn it
        # on again after somebody turned it off (Astra, P2.12 design review).
        self._touch_guard(gcmd, job, "before the print temperature",
                          steady=False)
        self._heat_hotend(gcmd, job['hotend'])
        self._z_apply(gcmd)
        if self.settle > 0.:
            gcmd.respond_info("Hotend settling for %.0f s" % (self.settle,))
            self._run(["G4 P%d" % (int(self.settle * 1000.),)])
        self._checkpoint(gcmd, "before the prime")
        self._prime_for_print(gcmd)
        self._checkpoint(gcmd, "after the prime")
        if self._has_macro('_SVMAX_AFTER_START'):
            # Sovol's clog check. Still part of the start: a fault here turns
            # the heat off, and both targets are looked at again after it.
            self._run(['_SVMAX_AFTER_START'])
            self._checkpoint(gcmd, "after the clog check was started")
        self._set_phase('printing')
        self.head_on = False       # from here the print keeps the motor on
        job['started'] = self.reactor.monotonic()
        self.prime_e = self.toolhead.get_position()[3]
        if self.pa_req is not None:
            req, self.pa_req = self.pa_req, None
            self._pa_start(gcmd, req['start'], req['factor'])

    def _show(self, text):
        """The status line in Mainsail, where M117 writes too. None clears
        it, unless someone else has written there since. A fault here never
        reaches the caller: it is logged once and the line stays off until
        Klipper restarts (Astra, P2.10.2)."""
        if self.show_fault:
            return
        try:
            self._show_write(text)
        except Exception:
            self.show_fault = True
            self.shown = None
            logging.exception("sv08max_print: status line off until restart")

    def _show_write(self, text):
        ds = self.printer.lookup_object('display_status', None)
        if ds is None:
            return
        if text is not None:
            ds.message = text
        elif (self.shown is not None
              and getattr(ds, 'message', None) == self.shown):
            ds.message = None
        self.shown = text

    def _checkpoint(self, gcmd, where):
        """Stop the start if Klipper shut down, or if a print that asked for
        chamber heat no longer has a chamber session. Brief duct fan dips
        that the supervisor rides through, and goal reductions, do not stop
        it: only the session ending (goal 0) does. From print heat to the
        end of the prime both heater targets must stay as this start set them
        (Astra, P2.12.0)."""
        if self.printer.is_shutdown():
            raise gcmd.error("Klipper shut down")
        job = self.job
        if job and self.phase in ('hotend', 'prime'):
            self._need_target(gcmd, 'heater_bed', job['bed'], where)
            self._need_target(gcmd, 'extruder', job['hotend'], where)
        if job and job['chamber'] > 0. and self.chamber is not None:
            ready, air, goal, msg = self.chamber.ready(
                self.reactor.monotonic())
            if goal <= 0.:
                raise gcmd.error("Chamber heat stopped %s%s"
                                 % (where, (": " + msg) if msg else ""))

    def _buffer_start(self, gcmd):
        """A printer that still uses Sovol's filament buffer
        (SV08Max_Macros_Stock.cfg): there must be filament, then the buffer is
        filled. Inside the protected start and after its checks, so a double
        or wrong START_PRINT moves nothing and a fault turns the heat off
        (Astra, P2.13.0)."""
        if not self._has_macro('_SVMAX_BEFORE_START'):
            return
        if self.printer.lookup_object(BUFFER_SENSOR, None) is None:
            raise gcmd.error(
                "SV08Max_Macros_Stock.cfg needs Sovol's filament buffer: put "
                "[include buffer_stepper.cfg] back in printer.cfg, or use "
                "SV08Max_Macros.cfg if yours is bypassed")
        sensor = self._status(BUFFER_SENSOR, self.reactor.monotonic())
        if sensor.get('enabled', True) and not sensor.get('filament_detected'):
            # A runout is a change from filament to none: with none at the
            # start, Sovol's runout never comes and the print runs dry.
            raise gcmd.error(
                "No filament in the buffer. Load it and start again (to print "
                "without the sensor, turn it off in Mainsail)")
        self._run(['_SVMAX_BEFORE_START'])

    def _need_target(self, gcmd, obj, want, where):
        """A heater target still as this start set it. want None: any value,
        but on. A heater turned off meanwhile stops the start: later steps
        set the targets again, and it would heat up unnoticed (Astra,
        P2.10.0)."""
        goal = self._status(obj, self.reactor.monotonic()).get('target')
        good = type(goal) in (int, float) and math.isfinite(goal)
        if good:
            good = goal > 0. if want is None else abs(goal - want) <= 0.01
        if not good:
            raise gcmd.error("%s target is %s %s (%s)" % (
                "Bed" if obj == 'heater_bed' else "Nozzle",
                "%.0f C" % goal if type(goal) in (int, float) else "missing",
                where, "it should be on" if want is None
                else "set to %.0f C" % (want,)))

    def _soak_guard(self, gcmd, job, where="during the heat soak"):
        self._checkpoint(gcmd, where)
        if not self._homed(self.reactor.monotonic()):
            # The nozzle clean would home again and hide it (Astra, P2.10.1)
            raise gcmd.error("The toolhead lost its home position " + where)
        self._need_target(gcmd, 'heater_bed', job['bed'], where)
        self._need_target(gcmd, 'extruder', min(
            self.prewarm_temp, job['hotend']) if job['hotend'] else 0., where)

    def _handoff_guard(self, gcmd, job, clean):
        """Last look before Sovol's touch-off, which sets both heater targets
        itself. clean: straight from the touch check, so the nozzle is still
        at its temperature; otherwise the nozzle clean has just set it."""
        where = "before the touch-off"
        self._checkpoint(gcmd, where)
        if not self._homed(self.reactor.monotonic()):
            raise gcmd.error("The toolhead lost its home position " + where)
        self._need_target(gcmd, 'heater_bed', job['bed'], where)
        self._need_target(gcmd, 'extruder', self.touch_temp if clean else None,
                          where)

    def _heat_off(self):
        pheaters = self.printer.lookup_object('heaters', None)
        for name in ('extruder', 'heater_bed'):
            try:
                pheaters.lookup_heater(name).set_temp(0.)
            except Exception:
                logging.exception("sv08max_print: could not turn %s off", name)
        if self.chamber is not None:
            self._try_run(["CHAMBER_SET S=0 QUIET=1"])

    def _abort(self, gcmd, exc):
        """The one way out of a failed print start."""
        reason = str(exc) or exc.__class__.__name__
        now = self.reactor.monotonic()
        live = not self.printer.is_shutdown()
        phase = self.phase
        if live:
            # 1. Heat off first, with no motion: nozzle and bed directly,
            #    then the chamber (its fans keep running to cool down).
            self._heat_off()
        self._show(None)
        # 1b. During the touch-off Sovol's firmware sets a made-up Z (z max
        #    + 15) and marks Z homed; after a failed touch that reference is
        #    false. Mark Z not homed and block the lift and park in
        #    END_PRINT / CANCEL_PRINT / PAUSE until Z is homed again, so a
        #    following CANCEL_PRINT (Mainsail's on_error_gcode) moves nothing
        #    (Astra, P2.7.3). The same if Z reads outside its travel.
        #    The touch check's own clean and touches are the same case.
        distrust = (phase == 'calibrate' or self.z_doubt
                    or not self._z_in_travel())
        self.z_doubt = False
        if distrust:
            self.park_blocked = True
            if live:
                self._invalidate_z()
        # 2. Put back what this start changed for this print only
        self._unwrap_contact()
        self._restore_touch_spot()
        for section in list(self.snaps):
            try:
                self._unsnap(section)
            except Exception:
                logging.exception("sv08max_print: SAVE_CONFIG snapshot not "
                                  "restored")
        if live and self.head_on:
            self._try_run(["SET_STEPPER_ENABLE STEPPER=extruder ENABLE=0"])
        self.head_on = False
        if live:
            self._try_run(["SET_GCODE_OFFSET Z=0"])
            if self._has_macro('_global_var'):
                self._try_run(["SET_GCODE_VARIABLE MACRO=_global_var "
                               "VARIABLE=has_z_offset_calibrated VALUE=False"])
        self.growth_applied = self.zero_fix = 0.
        self.last_print = None
        # 3. Close the job. The session log keeps recording the cooldown.
        self.log.mark("start stopped: " + reason)
        self.log.end(now)
        self.job = None
        self._set_phase('end')
        try:
            gcmd.respond_raw(
                "!! Print start stopped: %s. Bed, hotend and chamber heat are "
                "off.%s" % (reason, " Z is no longer trusted: home (G28) "
                            "before moving the toolhead." if distrust else ""))
        except Exception:
            pass

    def _z_in_travel(self):
        st = self._status('configfile', self.reactor.monotonic())
        sec = st.get('settings', {}).get('stepper_z', {})
        try:
            lo = float(sec['position_min'])
            hi = float(sec['position_max'])
        except (KeyError, TypeError, ValueError):
            return True
        z = self.toolhead.get_position()[2]
        return lo - 1. <= z <= hi + 1.

    def _invalidate_z(self):
        """Mark Z as not homed with the kinematics' own helper (Klipper's
        note_z_not_homed, or clear_homing_state in newer Klipper). If neither
        exists, park_blocked alone keeps Sovol's macros from moving."""
        try:
            kin = self.toolhead.get_kinematics()
        except Exception:
            kin = None
        for name, args in (('note_z_not_homed', ()),
                           ('clear_homing_state', ("z",))):
            fn = getattr(kin, name, None)
            if fn is None:
                continue
            try:
                fn(*args)
                self.log.mark("Z marked not homed (%s)" % (name,))
                return True
            except Exception:
                logging.exception("sv08max_print: %s failed", name)
        logging.info("sv08max_print: no kinematics helper to unhome Z; park "
                     "blocked instead")
        return False

    def _try_run(self, lines):
        try:
            self._run(lines)
        except Exception:
            logging.exception("sv08max_print: %s failed during abort",
                              "; ".join(lines))

    def _set_calibrated(self, value):
        # Sovol's BED_MESH_CALIBRATE macro skips its own touch-off while
        # this flag is True. Sovol's START_PRINT set it the same way.
        if self._has_macro('_global_var'):
            self._run(["SET_GCODE_VARIABLE MACRO=_global_var "
                       "VARIABLE=has_z_offset_calibrated VALUE=%s"
                       % ("True" if value else "False",)])

    def _preflight(self, gcmd, job):
        now = self.reactor.monotonic()
        problems = []
        if job['bed'] <= 0. or job['hotend'] <= 0.:
            problems.append(
                "START_PRINT needs BED_TEMP and EXTRUDER_TEMP (check the "
                "slicer start G-code)")
        for name in ('heater_bed', 'extruder'):
            if math.isnan(self._temp(name, now)):
                problems.append("%s has no temperature reading" % (name,))
        if job['chamber'] > 0.:
            if self.chamber is None:
                problems.append("CHAMBER_TEMP is set but sv08max_chamber "
                                "is not loaded")
            else:
                cs = self.chamber.get_status(now)
                air = self._temp('temperature_sensor chamber_air', now)
                if math.isnan(air) or air <= 0.:
                    problems.append("chamber air sensor has no reading")
                elif air >= cs.get('air_cutoff', 63.) - 1.:
                    problems.append("chamber air %.1f C is at its cutoff"
                                    % (air,))
                if job['chamber'] > cs.get('max_goal', 60.):
                    gcmd.respond_info(
                        "Chamber %.0f C will be capped at %.0f C"
                        % (job['chamber'], cs.get('max_goal', 60.)))
        needs_probe = ((job['soak'] and self.soak_mode != 'off')
                       or self.mesh_anchor)
        if needs_probe and (self.probe is None or self.eddy is None):
            problems.append("eddy probe not found")
        if job['area'] is not None:
            x0, y0, x1, y1 = job['area']
            tx0, ty0, tx1, ty1 = self._travel()
            if x0 < tx0 or y0 < ty0 or x1 > tx1 or y1 > ty1:
                problems.append(
                    "first layer area X%.1f-%.1f Y%.1f-%.1f is outside the "
                    "printer's travel X%.0f-%.0f Y%.0f-%.0f"
                    % (x0, x1, y0, y1, tx0, tx1, ty0, ty1))
        ok, th, why = self._toolhead_valid(now)
        if ok and th >= self._toolhead_levels()[0]:
            problems.append("toolhead board is already at %.1f C (warning at "
                            "%.0f C)" % (th, self._toolhead_levels()[0]))
        elif not ok and job['chamber'] > 0. and self.toolhead_protect:
            problems.append("chamber heat needs toolhead board protection, "
                            "which has no valid reading: %s" % (why,))
        if problems:
            raise gcmd.error("Pre-flight: " + "; ".join(problems))
        gcmd.respond_info("Pre-flight checks passed")

    def _heat(self, gcmd, job):
        """Bed, chamber and hotend pre-warm together, with the probe parked
        at the soak spot; one console line per minute."""
        self._set_phase('heat')
        pheaters = self.printer.lookup_object('heaters')
        bed_heater = pheaters.lookup_heater('heater_bed')
        ext_heater = pheaters.lookup_heater('extruder')
        prewarm = min(self.prewarm_temp, job['hotend']) if job['hotend'] else 0.
        pheaters.set_temperature(bed_heater, job['bed'], wait=False)
        pheaters.set_temperature(ext_heater, prewarm, wait=False)
        if job['chamber'] > 0.:
            self._run(["CHAMBER_SET S=%.1f" % (job['chamber'],)])
        elif self.chamber is not None:
            self._run(["CHAMBER_SET S=0 QUIET=1"])
        now = self.reactor.monotonic()
        soak_on = job['soak'] and self.soak_mode != 'off'
        if soak_on and self.probe is not None and self._homed(now):
            self._park_soak()
            gcmd.respond_info("Probe parked at the soak spot to warm up with "
                              "the machine")
        start = next_report = now
        chamber_goal = job['chamber']
        while True:
            self._checkpoint(gcmd, "during heat-up")
            bed_t = bed_heater.get_temp(now)[0]
            ext_t = ext_heater.get_temp(now)[0]
            bed_ok = job['bed'] - 1. <= bed_t <= job['bed'] + 2.
            ext_ok = prewarm <= 0. or ext_t >= prewarm - 2.
            air = float('nan')
            ch_ok = True
            if chamber_goal > 0. and self.chamber is not None:
                ch_ok, air, chamber_goal, msg = self.chamber.ready(now)
            if bed_ok and ext_ok and ch_ok:
                break
            self._show("Heating %.0f min | bed %.0f/%.0f C%s%s" % (
                (now - start) / 60., bed_t, job['bed'],
                (", chamber %.0f/%.0f C" % (air, chamber_goal))
                if chamber_goal > 0. else "",
                "" if ext_ok else ", nozzle %.0f/%.0f C" % (ext_t, prewarm)))
            # Keep the toolhead's clock current during a long wait, as
            # Klipper's own M190/M109 wait does.
            self.toolhead.get_last_move_time()
            if now - start >= self.heat_wait * 60.:
                raise gcmd.error(
                    "Heat-up did not finish within %.0f min (bed %.1f/%.0f C"
                    "%s)" % (self.heat_wait, bed_t, job['bed'],
                             (", chamber %.1f/%.0f C" % (air, chamber_goal))
                             if chamber_goal > 0. else ""))
            if now >= next_report:
                if now > start:
                    gcmd.respond_info(self._heat_line(
                        (now - start) / 60., bed_t, job['bed'], air,
                        chamber_goal, ext_t, prewarm))
                next_report = now + 60.
            now = self.reactor.pause(now + 0.5)
        gcmd.respond_info("Heat-up done in %.1f min: %s" % (
            (now - start) / 60., self._heat_line(
                None, bed_t, job['bed'], air, chamber_goal, ext_t, prewarm)))
        self.log.mark("heat-up done")

    @staticmethod
    def _heat_line(minutes, bed_t, bed_goal, air, ch_goal, ext_t, ext_goal):
        parts = ["bed %.1f/%.0f C" % (bed_t, bed_goal)]
        if ch_goal > 0.:
            parts.append("chamber %.1f/%.0f C" % (air, ch_goal))
        parts.append("hotend %.0f/%.0f C" % (ext_t, ext_goal))
        text = ", ".join(parts)
        if minutes is None:
            return text
        return "Heat-up %.0f min: %s" % (minutes, text)

    def _heat_hotend(self, gcmd, target):
        """Print temperature. A wait of this module's own (not M109), so the
        chamber check keeps running and a time limit applies."""
        self._set_phase('hotend')
        pheaters = self.printer.lookup_object('heaters')
        ext = pheaters.lookup_heater('extruder')
        pheaters.set_temperature(ext, target, wait=False)
        now = start = self.reactor.monotonic()
        while True:
            self._checkpoint(gcmd, "while the hotend heated")
            temp = ext.get_temp(now)[0]
            if target - 1. <= temp <= target + 2.:
                break
            self.toolhead.get_last_move_time()
            if now - start >= HOTEND_WAIT:
                raise gcmd.error("Hotend did not reach %.0f C within %.0f min "
                                 "(%.1f C)" % (target, HOTEND_WAIT / 60.,
                                               temp))
            now = self.reactor.pause(now + 0.5)
        self.log.mark("hotend at %.0f C" % (target,))

    def _park_soak(self):
        off = self._probe_offsets()
        nozzle_xy = (self.soak_xy[0] - off[0], self.soak_xy[1] - off[1])
        self._move_z(self.soak_z, nozzle_xy)

    def _move_z(self, z, xy=None):
        lines = ["SAVE_GCODE_STATE NAME=_svmax_move", "G90"]
        cur_z = self.toolhead.get_position()[2]
        if xy is not None:
            if cur_z < z + 5.:
                lines.append("G1 Z%.3f F600" % (z + 5.,))
            lines.append("G1 X%.3f Y%.3f F6000" % xy)
        lines.append("G1 Z%.3f F600" % (z,))
        lines += ["M400", "RESTORE_GCODE_STATE NAME=_svmax_move MOVE=0"]
        self._run(lines)

    def _touch_center(self):
        """Centre for the touch spot rotation: Sovol's configured
        endstop_xy_position, or touch_xy / (250, 251) on Mainline Klipper."""
        st = self._status('configfile', self.reactor.monotonic())
        v = st.get('settings', {}).get('z_offset_calibration', {}).get(
            'endstop_xy_position')
        try:
            if isinstance(v, str):
                v = [float(x) for x in v.split(',')]
            return float(v[0]), float(v[1])
        except (TypeError, ValueError, IndexError):
            if self.touch_base is not None:
                return self.touch_base
            if self.touch_xy is not None:
                return float(self.touch_xy[0]), float(self.touch_xy[1])
            return (250., 251.)

    def _touch_prep(self, gcmd):
        """Ask Sovol's touch-off for this print's spot, and remember the
        SAVE_CONFIG state so the per-print probe recalibration can be
        undone. Contacts are recorded from _wrap_contact, called just before
        Z_OFFSET_CALIBRATION (after the nozzle clean, which touches too)."""
        self._set_phase('calibrate')
        self.touch_spot = None
        self.touch_seen = []
        self._snap_cal()
        self.touch_req_spot = None
        if self.zoc is not None and self.touch_radius > 0.:
            spot = self._random_spot()
            if spot is not None:
                self.zoc.endstop_x_pos, self.zoc.endstop_y_pos = spot
                gcmd.respond_info("Touch-off spot requested: X%.1f Y%.1f"
                                  % spot)
        elif self._has_mainline_tap():
            spot = (self._random_spot() if self.touch_radius > 0.
                    else self._touch_center())
            self.touch_req_spot = spot or self._touch_center()
            if self.touch_req_spot is not None:
                gcmd.respond_info("Touch-off spot requested: X%.1f Y%.1f"
                                  % self.touch_req_spot)

    def _mainline_touch_off(self, gcmd, job):
        """Mainline Klipper v0.14.0 native EddyTap touch-off at the rotated
        touch spot (replaces Sovol's Z_OFFSET_CALIBRATION)."""
        self._run(["SET_GCODE_OFFSET Z=0"])
        spot = self.touch_req_spot or self._touch_center()
        self._move_z(5., spot)
        self._zero_settle(gcmd, job)
        self.z_doubt = True
        try:
            pos1 = self._tap_once(gcmd, retract_dist=4.0)
            self.touch_seen.append(pos1)
            pos2 = self._tap_once(gcmd, retract_dist=4.0)
            self.touch_seen.append(pos2)
            if abs(pos2[2] - pos1[2]) > 0.025:
                pos3 = self._tap_once(gcmd, retract_dist=4.0)
                self.touch_seen.append(pos3)
        finally:
            self.z_doubt = False
        self.printer.lookup_object('gcode_move').reset_last_position()

    def _snap_cal(self):
        """Once per print start, before the first step that touches."""
        if self.discard_cal and self._cal_section() not in self.snaps:
            self._snap(self._cal_section(), self.CAL_OPTIONS)

    def _random_spot(self):
        """A point within touch_spot_radius of Sovol's configured touch
        spot, on the bed. None when there is no such centre."""
        center = self._touch_center()
        if center is None:
            return None
        cx, cy = center
        lx0, ly0, lx1, ly1 = self._limits()
        r = self.touch_radius * math.sqrt(random.random())
        a = 2. * math.pi * random.random()
        return (min(lx1, max(lx0, cx + r * math.cos(a))),
                min(ly1, max(ly0, cy + r * math.sin(a))))

    def _wrap_contact(self):
        """Record every contact Sovol's touch-off makes, by wrapping the eddy
        probe's run_contact_probe for the duration of Z_OFFSET_CALIBRATION.
        Its result is the toolhead position at the contact, so the touch
        spot is where the nozzle really touched. The installed firmware
        goes to the spot set in _touch_prep; reading it back stays right
        if a firmware update changes that."""
        run = getattr(self.eddy, 'run_contact_probe', None)
        if run is None or self.contact_wrapped:
            return
        # Keep any instance override already there (a future firmware may
        # add one) and put it back afterwards (Astra, P2.7.3).
        self.contact_prior = vars(self.eddy).get('run_contact_probe')
        seen = self.touch_seen

        def wrapped(gcmd, run=run):
            pos = run(gcmd)
            try:
                seen.append((float(pos[0]), float(pos[1]), float(pos[2])))
            except (TypeError, ValueError, IndexError):
                pass
            return pos
        self.eddy.run_contact_probe = wrapped
        self.contact_wrapped = True

    def _unwrap_contact(self):
        if self.contact_wrapped:
            if self.contact_prior is not None:
                self.eddy.run_contact_probe = self.contact_prior
            else:
                try:
                    del self.eddy.run_contact_probe
                except AttributeError:
                    pass
            self.contact_prior = None
            self.contact_wrapped = False

    def _touch_done(self, gcmd):
        """Read back where the nozzle touched, and undo the SAVE_CONFIG
        entries Sovol's per-print probe recalibration left pending."""
        self._unwrap_contact()
        if self.touch_seen:
            x, y, z = self.touch_seen[-1]
            zs = [t[2] for t in self.touch_seen]
            self.touch_spot = (x, y)
            # Sovol resets its Z reference after the first contact, so the
            # first value is on another scale; the check touches after it
            # are comparable (Astra, P2.7.3).
            if self._has_mainline_tap() and len(zs) > 1:
                msg = ("Touch-off (Mainline EddyTap) at X%.1f Y%.1f: %d "
                       "taps %s (last two differ by %.4f mm)"
                       % (x, y, len(zs), ", ".join("%.4f" % v for v in zs),
                          abs(zs[-1] - zs[-2])))
            elif len(zs) > 1:
                checks = zs[1:]
                msg = ("Touch-off at X%.1f Y%.1f: first touch %.4f (before "
                       "Sovol resets Z), then %d check%s %s%s"
                       % (x, y, zs[0], len(checks),
                          "" if len(checks) == 1 else "s",
                          ", ".join("%.4f" % v for v in checks),
                          (" (last two differ by %.4f mm)"
                           % abs(checks[-1] - checks[-2]))
                          if len(checks) > 1 else ""))
            else:
                msg = "Touch-off at X%.1f Y%.1f: one touch %.4f" % (x, y, zs[0])
            gcmd.respond_info(msg)
            self.log.mark(msg)
        elif self.zoc is not None:
            self.touch_spot = (self.zoc.endstop_x_pos, self.zoc.endstop_y_pos)
            self.log.mark("touch-off spot from Sovol's setting (no contact "
                          "recorded)")
        if self._unsnap(self._cal_section()):
            logging.info("sv08max_print: per-print probe recalibration not left "
                         "pending for SAVE_CONFIG")
        self.log.mark("touch-off done")

    # SAVE_CONFIG bookkeeping. Klipper keeps pending SAVE_CONFIG changes in
    # one of two places depending on its version: configfile.autosave
    # (ConfigAutoSave, newer) or configfile itself (older, Sovol's fork).
    # Both are handled; if neither is found this step is skipped and logged.
    CAL_OPTIONS = ('calibrate', 'reg_drive_current')

    def _cal_store(self):
        cf = self.printer.lookup_object('configfile', None)
        if cf is None:
            return None, None
        auto = getattr(cf, 'autosave', None)
        if auto is not None and hasattr(auto, 'save_config_pending'):
            store = auto
        elif hasattr(cf, 'save_config_pending'):
            store = cf
        else:
            return None, None
        fileconfig = getattr(store, 'fileconfig', None)
        if fileconfig is None and auto is not None:
            fileconfig = getattr(auto, 'fileconfig', None)
        if fileconfig is None:
            return None, None
        return store, fileconfig

    def _cal_section(self):
        name = getattr(self.eddy, 'name', None) or 'eddy'
        name = name.split()[-1]
        return 'probe_eddy_current ' + name

    def _snap(self, section, options=None):
        """Remember a section's saved values and the pending SAVE_CONFIG
        state. options None = the whole section (a mesh profile)."""
        store, fc = self._cal_store()
        if store is None:
            logging.info("sv08max_print: SAVE_CONFIG state not found, %s will "
                         "stay pending", section)
            return
        has = fc.has_section(section)
        opts = options if options is not None else (
            fc.options(section) if has else [])
        values = {}
        for opt in opts:
            values[opt] = (fc.get(section, opt)
                           if has and fc.has_option(section, opt) else None)
        self.snaps[section] = {'values': values, 'whole': options is None,
                               'had_section': has,
                               'pending': dict(store.status_save_pending),
                               'flag': bool(store.save_config_pending)}

    def _unsnap(self, section):
        """Put a section back as it was at _snap time, if this print left it
        pending. Other pending SAVE_CONFIG items are kept. Exception: after
        an eddy sensor error the installed Sovol firmware stages
        reg_drive_current = 0 on purpose, so the probe's drive current is
        calibrated again; that is left pending."""
        snap = self.snaps.pop(section, None)
        store, fc = self._cal_store()
        if snap is None or store is None:
            return False
        pending = dict(store.status_save_pending)
        if section not in pending:
            return False
        staged = pending.get(section)
        if (section == self._cal_section() and isinstance(staged, dict)
                and str(staged.get('reg_drive_current', '')).strip() == '0'):
            logging.info("sv08max_print: Sovol's sensor-error drive current "
                         "reset left pending for SAVE_CONFIG")
            return False
        if snap['whole'] and fc.has_section(section):
            for opt in fc.options(section):
                if opt not in snap['values']:
                    fc.remove_option(section, opt)
        for opt, val in snap['values'].items():
            if val is None:
                if fc.has_section(section) and fc.has_option(section, opt):
                    fc.remove_option(section, opt)
            else:
                if not fc.has_section(section):
                    fc.add_section(section)
                fc.set(section, opt, val)
        if (not snap['had_section'] and fc.has_section(section)
                and not fc.options(section)):
            fc.remove_section(section)
        if section in snap['pending']:
            pending[section] = snap['pending'][section]
        else:
            del pending[section]
        store.status_save_pending = pending
        store.save_config_pending = snap['flag'] or bool(pending)
        return True

    def _mesh(self, gcmd):
        """Plan the prime blob, size the adaptive mesh so it covers the first
        layer, scan, and read the bed's height at the blob's spot.
        mesh_anchor (off): the mesh is zeroed at the touch spot."""
        self._set_phase('mesh')
        self.prime_plan = self._plan_prime(gcmd)
        margin = self._mesh_margin()
        pm = None
        saved_ref = None
        if self.mesh_anchor and self.touch_spot is not None:
            bmc = getattr(self.bed_mesh, 'bmc', None)
            pm = getattr(bmc, 'probe_mgr', None)
            if pm is not None and hasattr(pm, 'zero_ref_pos'):
                saved_ref = pm.zero_ref_pos
                pm.zero_ref_pos = tuple(self.touch_spot)
            else:
                pm = None
                gcmd.respond_info("Mesh anchor not available on this Klipper;"
                                  " mesh not anchored")
        if self.discard_cal:
            # Without object outlines Sovol meshes the whole bed and saves it
            # as the default profile, which leaves SAVE_CONFIG pending.
            self._snap(MESH_PROFILE)
        scv = self.toolhead.get_status(
            self.reactor.monotonic()).get('square_corner_velocity', 5.)
        try:
            mesh_cmd = (
                "BED_MESH_CALIBRATE_BASE ADAPTIVE=1 ADAPTIVE_MARGIN=%.1f "
                "METHOD=rapid_scan" % (margin,)
                if self._has_mainline_tap() else
                "BED_MESH_CALIBRATE_BASE ADAPTIVE=1 ADAPTIVE_MARGIN=%.1f "
                "PGP=0 METHOD=rapid_scan" % (margin,))
            self._run([
                "SET_VELOCITY_LIMIT SQUARE_CORNER_VELOCITY=1",
                mesh_cmd])
        finally:
            if pm is not None:
                pm.zero_ref_pos = saved_ref
            self._restore_touch_spot()
            if not self.printer.is_shutdown():
                self._try_run(["SET_VELOCITY_LIMIT SQUARE_CORNER_VELOCITY=%.3f"
                               % (scv,)])
            try:
                self._unsnap(MESH_PROFILE)
            except Exception:
                logging.exception("sv08max_print: mesh profile snapshot not "
                                  "restored")
        if pm is not None:
            gcmd.respond_info("Mesh anchored at the touch spot X%.1f Y%.1f"
                              % tuple(self.touch_spot))
        self.log.mark("mesh done, margin %.0f mm" % (margin,))
        if self.prime_plan is not None:
            # the probe's last use before the check
            why = self._prime_heights(self.prime_plan)
            if why is not None:
                self.prime_plan = self._prime_skip(
                    gcmd, why + ". The skirt has to prime the nozzle: 2 loops "
                    "or more")
        self._zero_check(gcmd)
        # Park over the prime spot while the hotend heats to print
        # temperature, so any ooze lands where the blob goes. No prime: lift
        # clear of the bed.
        if self.prime_plan is not None:
            self._move_z(PRIME_UP_Z, (self.prime_plan['x'],
                                      self.prime_plan['y']))
        else:
            self._move_z(10.)

    def _zero_spot(self):
        """Where the zero check touches: this print's touch spot, moved into
        the mesh if the print is elsewhere (outside it Klipper silently uses
        the edge's height), and only where the nozzle can go and the probe's
        coil is over the bed too (it feels the contact). None: no such
        point."""
        params = self.bed_mesh.z_mesh.get_mesh_params()
        x0, y0, x1, y1 = self._limits()
        lo, hi = (x0, y0), (x1, y1)
        off = self._probe_offsets()
        spot = self.touch_spot or self._touch_center()
        out = []
        reach = self._travel()
        for i, ax in enumerate('xy'):
            m0, m1 = float(params['min_' + ax]), float(params['max_' + ax])
            inset = min(2., (m1 - m0) / 2.)
            a = max(m0 + inset, lo[i], lo[i] - off[i], reach[i])
            b = min(m1 - inset, hi[i], hi[i] - off[i], reach[i + 2])
            if not a <= b:                # NaN lands here too
                return None
            out.append(min(max(float(spot[i]), a), b))
        return tuple(out)

    def _zero_check(self, gcmd):
        """P2.12.0: the print's zero from nozzle touches after the mesh.

        Sovol's touch-off is followed by gantry leveling, a Z homing with the
        probe and the mesh, and the probe's reading moves meanwhile: on
        Dec 22 by 0.049 mm during the leveling, and by 0.044 mm in the
        minutes before it while the nozzle touches agreed to 0.003 mm. So
        the bed is touched again when nothing that uses the probe is left to
        do. The nozzle should stop internal_endstop_offset (0.2 mm) below
        the print's zero, as in Sovol's touch-off; the difference is
        zero_fix."""
        self.zero_fix = 0.
        self.zero_from = None
        if not self.zero_touches:
            return
        job = self.job or {}
        why = spot = None
        mainline_tap = self._has_mainline_tap()
        room = 0.0 if mainline_tap else getattr(self.zoc,
                                                'internal_endstop_offset', None)
        fix_limit = (self.zero_fix_max if self.zero_fix_max > 0. else
                     (0.50 if mainline_tap else ZERO_FIX_MAX))
        if not self._has_contact_probe():
            why = "no contact probe"
        elif (not mainline_tap and
              (type(room) not in (int, float) or not 0.05 <= -room <= 1.)):
            why = "no usable internal_endstop_offset in [z_offset_calibration]"
        else:
            try:
                spot = self._zero_spot()
                if spot is None:
                    why = "no point of the mesh that the probe can reach"
                elif not math.isfinite(
                        float(self.bed_mesh.z_mesh.calc_z(*spot))):
                    why = "the mesh gives no height there"
            except Exception:
                logging.exception("sv08max_print: zero check")
                why = "the mesh cannot be read"
        if why is not None and self.zero_must:
            raise gcmd.error(
                "Zero check after the mesh not possible: %s. "
                "zero_check_required: False prints without it" % (why,))
        if why is not None:
            msg = ("Zero check after the mesh SKIPPED: %s. Zero is from "
                   "Sovol's touch-off alone: watch the first layer" % (why,))
            gcmd.respond_info(msg)
            self.log.mark(msg)
            return
        where = "at the zero check"
        self._touch_guard(gcmd, job, where, steady=False)
        self.toolhead.manual_move([None, None, ZERO_START], 10.)
        self.toolhead.manual_move([spot[0], spot[1]], 150.)
        self.toolhead.wait_moves()
        self._zero_settle(gcmd, job)
        want = self.zero_touches
        drop = max(1, want // 5)          # left out at each end: 2 of 11
        third = want // 3
        for attempt in (1, 2):
            recs = []
            stops = [self._zero_touch(gcmd, job, recs) for _ in range(want)]
            # Every touch is released by now; only then are they judged
            self._touch_guard(gcmd, job, "after the zero check's touches")
            middle = sorted(stops)[drop:want - drop]
            spread = middle[-1] - middle[0]
            walk = _median(stops[-third:]) - _median(stops[:third])
            good = (spread <= ZERO_SPREAD + EPS
                    and abs(walk) <= ZERO_WALK + EPS)
            if good:
                break
            if attempt == 1:
                gcmd.respond_info(
                    "Zero check: the middle %d of %d touches are %.0f um "
                    "apart (limit %.0f), first to last %+.0f um (limit "
                    "%.0f); touching again" % (
                        len(middle), want, spread * 1000., ZERO_SPREAD * 1000.,
                        walk * 1000., ZERO_WALK * 1000.))
                self.log.mark("zero check, first try: " + " ".join(
                    "%.4f" % v for v in stops))
        # The mesh at the point where the nozzle really is
        x, y = self.toolhead.get_position()[:2]
        mesh_z = float(self.bed_mesh.z_mesh.calc_z(x, y))
        average = sum(middle) / len(middle)
        coef = self._growth_coef() if mainline_tap else 0.
        growth_shift = (coef * (self.growth_zero - self.touch_temp) / 100.
                        if (mainline_tap and coef > 0.) else 0.)
        fix = (average - (mesh_z + room)) + growth_shift
        data = ("zero check data: X%.2f Y%.2f stops %s average %.5f spread "
                "%.4f walk %+.4f mesh %+.5f room %.3f growth_shift %+.5f "
                "correction %+.5f board %.1f C"
                % (x, y, " ".join("%.4f" % v for v in stops), average,
                   spread, walk, mesh_z, room, growth_shift, fix,
                   self._board_temp()))
        logging.info("sv08max_print: %s", data)
        self.log.mark(data)
        # A steady trend, or scatter? Take the trend out and look again
        trend = _slope(list(enumerate(stops)))
        rest = sorted(v - trend * i for i, v in enumerate(stops))[
            drop:want - drop]
        if abs(walk) > ZERO_WALK + EPS and rest[-1] - rest[0] <= ZERO_SPREAD:
            bad = ("each touch lands %s than the one before (%+.0f um from "
                   "first to last)" % ("higher" if walk > 0. else "lower",
                                       walk * 1000.))
        else:
            bad = "the touches are scattered (%.0f um)" % (spread * 1000.,)
        if not good and self.zero_must:
            raise gcmd.error(
                "Zero check: %s, twice. Clean the nozzle tip and the sheet, "
                "then start again. zero_check_required: False prints anyway"
                % (bad,))
        if not abs(fix) <= fix_limit + EPS:         # NaN lands here too
            raise gcmd.error(
                "Zero check: the nozzle touches the bed %.3f mm %s than the "
                "probe says (limit %.2f). Clean the nozzle tip and the sheet, "
                "then start again"
                % (abs(fix), "lower" if fix < 0. else "higher", fix_limit))
        self.zero_fix = fix
        if mainline_tap:
            self.zero_from = 'contact'
            if coef <= 0.:
                gcmd.respond_info(
                    "Print zero from Mainline EddyTap contact (nozzle growth "
                    "not calibrated yet; run NOZZLE_GROWTH_CALIBRATE to add "
                    "thermal expansion compensation)")
            else:
                gcmd.respond_info(
                    "Print zero from Mainline EddyTap contact: %+.3f mm "
                    "(includes %+.3f mm growth %.0f->%.0f C)"
                    % (fix, growth_shift, self.touch_temp, self.growth_zero))
        else:
            self.zero_from = 'stop'
            # Only now, from the very touches that passed every check above, and
            # never a reason to touch again (Astra, cc4)
            try:
                contact = (self._contact_set(stops, recs) if good else
                           {'why': "the touches are not reliable"})
                self._contact_apply(gcmd, contact, mesh_z, fix)
            except Exception as e:          # never in the way of a print start
                logging.exception("sv08max_print: zero from the contact")
                self.zero_fix, self.zero_from = fix, 'stop'
                self._report("!! Print zero the OLD way: an error, see "
                             "klippy.log (%s)" % (e,))
        msg = ("Zero check after the mesh at X%.1f Y%.1f: %d touches, the "
               "middle %d within %.0f um. The print's zero was %.3f mm too "
               "%s; corrected"
               % (x, y, want, len(middle), spread * 1000., abs(fix),
                  "high" if fix < 0. else "low"))
        if not good:
            msg += (". NOT RELIABLE: %s. Watch the first layer, and clean the "
                    "nozzle tip" % (bad,))
        gcmd.respond_info(msg)
        # The raw moves above went past the mesh: the next G-code move has to
        # start from where the toolhead is (Astra, P2.12 design review)
        self.printer.lookup_object('gcode_move').reset_last_position()

    def _zero_settle(self, gcmd, job):
        """The nozzle at the touch-off's temperature. Sovol's routine left it
        there; a moment is allowed, but nothing is switched on again."""
        start = now = self.reactor.monotonic()
        ext = self.printer.lookup_object('heaters').lookup_heater('extruder')
        while True:
            self._touch_guard(gcmd, job, "before the zero check",
                              steady=False)
            if abs(ext.get_temp(now)[0] - self.touch_temp) <= ZERO_NOZZLE:
                return
            if now - start > CHECK_TEMP_WAIT:
                raise gcmd.error("Nozzle did not settle at %.0f C within "
                                 "%.0f s" % (self.touch_temp, CHECK_TEMP_WAIT))
            self.toolhead.get_last_move_time()
            now = self.reactor.pause(now + 0.5)

    def _zero_touch(self, gcmd, job, recs):
        """Look around with the nozzle up, touch, note where it stopped, and
        let go before anything is judged."""
        self._touch_guard(gcmd, job, "during the zero check")
        self.z_doubt = True               # until the nozzle is up again
        if self._has_mainline_tap():
            pos = self._tap_once(gcmd, retract_dist=ZERO_LIFT)
            if self.printer.is_shutdown():
                raise gcmd.error("Klipper shut down during a touch of the zero "
                                 "check")
            if not self._homed(self.reactor.monotonic()):
                raise gcmd.error("The toolhead lost its home position during a "
                                 "touch of the zero check")
            if not math.isfinite(float(pos[2])):
                raise gcmd.error("A nozzle touch gave no valid height")
            self.z_doubt = False
            return float(pos[2])
        rec = {'on': True, 'raw': [], 'motors': None, 'time': None,
               'speed': None, 'begins': 0, 'ends': 0, 'why': None,
               'lost': None}
        recs.append(rec)
        self.touch_rec = rec if self.zero_contact else None
        try:
            pos = self.eddy.run_contact_probe(gcmd)
        finally:
            self.touch_rec = None
            rec['on'] = False
        if self.printer.is_shutdown():
            raise gcmd.error("Klipper shut down during a touch of the zero "
                             "check")
        stop = float(self.toolhead.get_position()[2])
        if not math.isfinite(stop):
            raise gcmd.error("A nozzle touch gave no valid height")
        if not self._homed(self.reactor.monotonic()):
            raise gcmd.error("The toolhead lost its home position during a "
                             "touch of the zero check")
        self.toolhead.manual_move([None, None, stop + ZERO_LIFT], 5.)
        self.toolhead.wait_moves()
        if not math.isfinite(float(pos[2])):
            raise gcmd.error("A nozzle touch gave no valid height")
        self.z_doubt = False
        return stop

    # ------------------------------------------------------------------
    # The contact itself (zero_from_contact)
    # ------------------------------------------------------------------
    # Klipper calls these two at the start and end of EVERY homing and
    # probing move, before the head is released. So: nothing unless a touch
    # of the zero check is under way, numbers are only copied, and no fault
    # of the recorder reaches the move. The same recorder as in the height
    # check HC3, which ran on the printer.
    def _touch_begin(self, hmove):
        rec = self.touch_rec
        if rec is None:
            return
        try:
            if self.eddy.mcu_probe not in hmove.get_mcu_endstops():
                rec['why'] = "another move began"
                return
            rec['begins'] += 1
            if rec['begins'] > 1:
                return

            def on_batch(msg):
                try:                # no fault may reach the probe's stream
                    if not rec['on']:
                        return False
                    lost = ((msg or {}).get('errors'),
                            (msg or {}).get('overflows'))
                    if rec['lost'] not in (None, lost):
                        rec['why'] = "the probe lost readings"
                    rec['lost'] = lost
                    for s in (msg or {}).get('data') or ():
                        if len(rec['raw']) >= CONTACT_SAMPLES:
                            rec['why'] = "too many readings"
                            return False
                        rec['raw'].append((float(s[0]), float(s[1])))
                    return True
                except Exception as e:
                    rec['why'] = "bad readings: %s" % (e,)
                    return False
            # The probe already streams here (Sovol's touch started it), so
            # one more listener starts and stops nothing.
            self.probe.add_client(on_batch)
        except Exception as e:
            rec['why'] = "no readings: %s" % (e,)

    def _touch_end(self, hmove):
        rec = self.touch_rec
        if rec is None:
            return
        try:
            if self.eddy.mcu_probe not in hmove.get_mcu_endstops():
                rec['why'] = "another move ended"
                return
            rec['ends'] += 1
            t = float(self.eddy.mcu_probe._trigger_time)
            if not (math.isfinite(t) and t > self.touch_last):
                rec['why'] = "no new trigger time"
                return
            motors = {}
            for sp in hmove.stepper_positions:
                motors[sp.stepper.get_name()] = (
                    (sp.trig_pos - sp.halt_pos) * sp.stepper.get_step_dist())
            st = hmove.stepper_positions[0].stepper
            past = [st.get_past_mcu_position(t - s) * st.get_step_dist()
                    for s in (.2, .1)]
            rec['speed'] = (past[0] - past[1]) / .1
            rec['motors'], rec['time'] = motors, t
            self.touch_last = t
        except Exception as e:
            rec['why'] = "no trigger: %s" % (e,)

    @staticmethod
    def _contact_fit(points):
        """Two free lines through (s, Hz); every place to part them is tried
        and the one with the least scatter counts. Returns the time where
        they cross, both slopes and the scatter in Hz."""
        def line(p):
            n = float(len(p))
            mt, mf = sum(q[0] for q in p) / n, sum(q[1] for q in p) / n
            k = (sum((t - mt) * (f - mf) for t, f in p)
                 / sum((t - mt) ** 2 for t, f in p))
            b = mf - k * mt
            return k, b, sum((f - k * t - b) ** 2 for t, f in p)
        best = None
        for i in range(5, len(points) - 3):
            a, c = line(points[:i]), line(points[i:])
            if best is None or a[2] + c[2] < best[0]:
                best = (a[2] + c[2], a, c)
        err, a, c = best
        return ((c[1] - a[1]) / (a[0] - c[0]), a[0], c[0],
                math.sqrt(err / len(points)))

    def _contact_of(self, rec):
        """How far the nozzle went on after it met the sheet, in mm: from
        the contact to the trigger, and from there to the stop. ValueError
        with the reason when this touch does not show it clearly."""
        if rec['why']:
            raise ValueError(rec['why'])
        m = rec['motors']
        if rec['begins'] != 1 or rec['ends'] != 1 or not m:
            raise ValueError("no record of the touch")
        v = list(m.values())
        if (sorted(m) != sorted(Z_MOTORS)
                or not all(math.isfinite(x) for x in v)
                or max(v) - min(v) > CONTACT_MOTORS + EPS):
            raise ValueError("the Z motors do not agree")
        travel = sum(v) / len(v)
        if not -0.002 <= travel <= CONTACT_TRAVEL:
            raise ValueError("%.3f mm from trigger to stop" % (travel,))
        if not CONTACT_SPEED[0] <= rec['speed'] <= CONTACT_SPEED[1]:
            raise ValueError("%.2f mm/s" % (rec['speed'],))
        near = [(t - rec['time'], f) for t, f in rec['raw']
                if CONTACT_FROM - .02 <= t - rec['time'] <= CONTACT_TO + .02]
        times = [q[0] for q in near]
        if (len(near) < 15 or times[0] > CONTACT_FROM
                or times[-1] < CONTACT_TO
                or not all(math.isfinite(f) and f > 0. for t, f in near)
                or not all(0. < b - a <= CONTACT_HOLE
                           for a, b in zip(times, times[1:]))):
            raise ValueError("holes in the probe's readings")
        at, up, flat, noise = self._contact_fit(
            [q for q in near if CONTACT_FROM <= q[0] <= CONTACT_TO])
        if not (up > 0. and flat <= CONTACT_FLAT * up
                and noise <= CONTACT_NOISE * up):
            raise ValueError("no clear contact in the readings")
        if not CONTACT_LAG[0] <= -at <= CONTACT_LAG[1]:
            raise ValueError("contact %.0f ms before the trigger"
                             % (-at * 1000.,))
        return travel - at * rec['speed'], up

    def _contact_set(self, stops, recs):
        """The contacts of one set of touches: {'z': height, ...} or
        {'why': reason}."""
        if not self.zero_contact:
            return {'why': "zero_from_contact is off"}
        found, reasons, ups = [], [], []
        for i, (stop, rec) in enumerate(zip(stops, recs)):
            try:
                past, up = self._contact_of(rec)
                found.append((stop + past, past))
                ups.append(up)
                note = "%.4f" % (past,)
            except Exception as e:
                reasons.append(str(e))
                note = "not clear: %s" % (e,)
            try:                    # everything for a later look
                logging.info(
                    "sv08max_print: contact %d stop %.5f past %s speed %s "
                    "readings %s", i + 1, stop, note, rec['speed'], " ".join(
                        "%.1f:%.0f" % (1000. * (t - rec['time']), f)
                        for t, f in rec['raw'] if rec['time'] is not None
                        and -.15 <= t - rec['time'] <= .05))
            except Exception:
                logging.exception("sv08max_print: contact not logged")
        n = len(found)
        if n < math.ceil(CONTACT_CLEAR * len(stops) - EPS) or n < 5:
            return {'why': "only %d of %d touches show the contact clearly "
                    "(%s)" % (n, len(stops), reasons[-1] if reasons
                              else "?")}
        mid = _median(ups)
        if not all(abs(u - mid) <= .15 * mid for u in ups):
            return {'why': "the probe's readings climb differently from touch "
                    "to touch"}
        z = [q[0] for q in found]
        drop, third = max(1, n // 5), max(1, n // 3)
        middle = sorted(z)[drop:n - drop]
        spread = middle[-1] - middle[0]
        walk = _median(z[-third:]) - _median(z[:third])
        if spread > CONTACT_SPREAD + EPS or abs(walk) > CONTACT_WALK + EPS:
            return {'why': "the contacts are scattered (%.0f um, first to "
                    "last %+.0f)" % (spread * 1000., walk * 1000.)}
        return {'z': sum(middle) / len(middle), 'spread': spread,
                'walk': walk, 'clear': n, 'of': len(stops),
                'kept': len(middle), 'past': _median([q[1] for q in found])}

    def _contact_apply(self, gcmd, contact, mesh_z, old):
        """zero_fix so that the print's zero is the contact, moved by what
        the nozzle grows from the touch's temperature to the print's. The
        growth is counted from nozzle_growth_zero_temp everywhere else, so
        the part from the touch to there goes in here, once."""
        coef = self._growth_coef()
        why = contact.get('why')
        if why is None and coef <= 0.:
            why = "the nozzle's growth is not calibrated"
        if why is None:
            new = (contact['z'] - mesh_z
                   + coef * (self.growth_zero - self.touch_temp) / 100.)
            if not abs(new - old) <= CONTACT_DIFF + EPS:
                why = ("the contact is %.3f mm from the old zero (limit %.2f)"
                       % (new - old, CONTACT_DIFF))
            elif not abs(new) <= ZERO_FIX_MAX + EPS:
                why = ("it would move the zero by %+.3f mm (limit %.2f)"
                       % (new, ZERO_FIX_MAX))
        if why is not None:
            if self.zero_contact:
                text = ("Print zero the OLD way, 0.2 mm above the stop: %s. "
                        "The first layer may be about 0.04 mm higher" % (why,))
                gcmd.respond_raw("!! " + text)
                self.log.mark(text)
            return
        self.zero_fix, self.zero_from = new, 'contact'
        text = ("Print zero from the contact: the nozzle met the sheet %.3f mm "
                "above its stop (%d of %d touches clear, the middle %d within "
                "%.0f um). Zero is %.3f mm %s than the old way"
                % (contact['past'], contact['clear'], contact['of'],
                   contact['kept'], contact['spread'] * 1000.,
                   abs(new - old), "lower" if new < old else "higher"))
        gcmd.respond_info(text)
        self.log.mark(text)
        logging.info("sv08max_print: contact %.5f mesh %+.5f growth %.4f "
                     "zero_fix %+.5f, old %+.5f", contact['z'], mesh_z, coef,
                     new, old)

    # ------------------------------------------------------------------
    # A warm print head before the zero (head_warm)
    # ------------------------------------------------------------------
    def _head_start(self, gcmd, job):
        """Hold the extruder motor. It pushes no filament, it only gets
        warm. Without it the start goes on as before."""
        self.head_on, self.head_hist = False, []
        if (not self.head_warm or not job['soak']
                or self.soak_mode != 'adaptive'):
            return
        lines = getattr(self.printer.lookup_object('stepper_enable', None),
                        'enable_lines', {})
        if 'extruder' not in lines:
            gcmd.respond_info("Print head not warmed: no extruder motor found")
            return
        if not math.isfinite(self._board_temp()):
            gcmd.respond_info("Print head not warmed: its temperature cannot "
                              "be read")
            return
        self.head_on = True            # also if the next line fails
        try:
            self._run(["SET_STEPPER_ENABLE STEPPER=extruder ENABLE=1"])
        except Exception as e:
            if self.printer.is_shutdown():
                raise
            logging.exception("sv08max_print: extruder motor not switched on")
            self.head_on = False
            gcmd.respond_info("Print head not warmed: %s" % (e,))
            return
        gcmd.respond_info("Print head: extruder motor on, it warms the head "
                          "(%.1f C now)" % (self._board_temp(),))

    def _head_sample(self, now):
        if self.head_on:
            temp = self._board_temp()
            if math.isfinite(temp):
                self.head_hist.append((now, temp))
            while (self.head_hist and self.head_hist[0][0]
                    < now - HEAD_WINDOW - HEAD_MEAN):
                self.head_hist.pop(0)

    def _head_rise(self, now):
        """C that the head climbed in the last HEAD_WINDOW, or None."""
        new = [c for t, c in self.head_hist if t >= now - HEAD_MEAN]
        old = [c for t, c in self.head_hist
               if t <= now - HEAD_WINDOW + EPS]
        if len(new) < 5 or len(old) < 5:
            return None
        return sum(new) / len(new) - sum(old) / len(old)

    def _head_wait(self, gcmd, job):
        """After the soak: go on when the head has stopped climbing, or
        after head_warm_max minutes."""
        if not self.head_on:
            return
        start = now = self.reactor.monotonic()
        while True:
            self._soak_guard(gcmd, job, "while the print head warms up")
            rise = self._head_rise(now)
            done = rise is not None and rise < HEAD_RISE
            if done or now - start >= self.head_max * 60.:
                break
            self._show("Print head warming | %.1f C" % (self._board_temp(),))
            self.toolhead.get_last_move_time()
            now = self.reactor.pause(now + 1.)
        job['head_waited'] = now - start
        text = "Print head at %.1f C, %s in 3 min%s" % (
            self._board_temp(),
            "climb not known" if rise is None else "%+.1f C" % (rise,),
            ": steady" if done else
            ". NOT steady after %.0f extra min, going on: the first layer may "
            "creep up a little" % (self.head_max,))
        if done and now - start >= 5.:
            text += " (%.1f extra min)" % ((now - start) / 60.,)
        gcmd.respond_info(text)
        self.log.mark(text)

    def _board_temp(self):
        """The toolhead board's reading, for the records; NaN without it."""
        return self._temp(self.toolhead_obj, self.reactor.monotonic())

    def _object_bounds(self):
        st = self._status('exclude_object', self.reactor.monotonic())
        xs, ys = [], []
        for obj in st.get('objects', []) or []:
            for pt in obj.get('polygon', []) or []:
                xs.append(float(pt[0]))
                ys.append(float(pt[1]))
        if not xs:
            return None
        return (min(xs), min(ys), max(xs), max(ys))

    def _part_area(self):
        """What the first layer and the object outlines cover: (x0, y0, x1,
        y1), or None if neither is known."""
        area = (self.job or {}).get('area')
        objs = self._object_bounds()
        if area is None and objs is None:
            return None
        if area is None:
            # outlines only: the skirt and brim lie outside them
            return (objs[0] - SKIRT_ROOM, objs[1] - SKIRT_ROOM,
                    objs[2] + SKIRT_ROOM, objs[3] + SKIRT_ROOM)
        if objs is None:
            return tuple(area)
        return (min(area[0], objs[0]), min(area[1], objs[1]),
                max(area[2], objs[2]), max(area[3], objs[3]))

    def _probe_range(self):
        """Bed points the probe can read: inside the mesh area, with the
        nozzle within its travel. ((x0, y0), (x1, y1))"""
        lx0, ly0, lx1, ly1 = self._limits()
        off = self._probe_offsets()
        tx0, ty0, tx1, ty1 = self._travel()
        return ((max(lx0, tx0 + off[0]), max(ly0, ty0 + off[1])),
                (min(lx1, tx1 + off[0]), min(ly1, ty1 + off[1])))

    def _prime_path(self, x, y):
        """The blob at (x, y) and its wipe line, or a reason why not. The
        wipe goes to the side the probe is on, so the probe leads. It starts
        where the rest of the head is past the blob, and it runs on points
        that the probe can read: at least 17 mm from the front edge."""
        dx = 1. if self._probe_offsets()[0] > 0. else -1.
        behind = HEAD_LEFT if dx > 0. else HEAD_RIGHT
        start = x + dx * (behind + PRIME_HALF + max(self.prime_gap, PRIME_ROOM))
        end = start + dx * (PRIME_WIPE + PRIME_DRY)
        lo, hi = self._probe_range()
        tx0, ty0, tx1, ty1 = self._travel()
        wy = min(max(y, lo[1]), hi[1])
        if not (max(tx0, 0.) <= x <= tx1 and ty0 <= y <= ty1
                and lo[0] <= min(start, end) and max(start, end) <= hi[0]):
            return ("the nozzle cannot go to X%.0f Y%.0f and wipe from X%.0f "
                    "to X%.0f" % (x, y, start, end))
        return {'x': x, 'y': y, 'z0': 0., 'z': [0., 0., 0.],
                'wipe': [(start, wy), ((start + end) / 2., wy), (end, wy)]}

    def _plan_prime(self, gcmd=None):
        """The blob at (prime_x, prime_y), or None with the reason in the
        console. It is left out when the head could reach it while the first
        layers are printed, when the first layer lies on it, or when the
        nozzle cannot go there."""
        if self.prime_mode == 'off':
            return None
        part = self._part_area()
        if part is None:
            return self._prime_skip(gcmd, "no first-layer area from the "
                                    "slicer and no object outlines")
        x, y = self.prime_x, self.prime_y
        plan = self._prime_path(x, y)
        if not isinstance(plan, dict):
            return self._prime_skip(gcmd, plan + " (prime_x, prime_y)")
        x0, y0, x1, y1 = part
        g, r = self.prime_gap, PRIME_HALF
        # The nozzle can be anywhere in the part's area; the head around it
        # must stay clear of the blob, and the area clear of the wipe line
        # and of the thread between the two
        head = (x - r < x1 + HEAD_RIGHT + g and x + r > x0 - HEAD_LEFT - g
                and y - r < y1 + HEAD_BACK + g and y + r > y0 - HEAD_FRONT - g)
        xs = [x] + [w[0] for w in plan['wipe']]
        ys = [y] + [w[1] for w in plan['wipe']]
        line = (min(xs) - r < x1 and max(xs) + r > x0
                and min(ys) - r < y1 and max(ys) + r > y0)
        if head or line:
            return self._prime_skip(
                gcmd, "the first layer X%.0f-%.0f Y%.0f-%.0f comes too close "
                "to the blob at X%.0f Y%.0f: %s. The skirt has to prime the "
                "nozzle: print it with 2 loops or more" % (
                    x0, x1, y0, y1, x, y,
                    "the print head would hit it" if head
                    else "it lies on the wipe line"))
        ex, ey = plan['wipe'][-1]
        plan['exit'] = (min(max(ex, x0), x1), min(max(ey, y0), y1))
        return plan

    def _prime_skip(self, gcmd, why):
        msg = "Prime blob skipped: %s" % (why,)
        if gcmd is not None:
            gcmd.respond_raw("!! " + msg)
        self.log.mark(msg)
        return None

    def _mesh_margin(self):
        """ADAPTIVE_MARGIN that makes Sovol's adaptive mesh (object outlines
        plus margin) cover the slicer's first-layer area too, however far
        apart the two are. Without object outlines Sovol meshes the whole
        bed and the margin is not used."""
        margin = self.mesh_margin
        bounds = self._object_bounds()
        area = (self.job or {}).get('area')
        if area is None or bounds is None:
            return margin
        # No upper cap: Sovol's bed_mesh clamps the adaptive area to its
        # mesh limits (Astra, P2.7.1).
        return max(margin, bounds[0] - area[0], bounds[1] - area[1],
                   area[2] - bounds[2], area[3] - bounds[3])

    def _scan_height(self, points):
        """Bed height at each bed point, read by the probe standing still
        over it (Klipper's PROBE METHOD=scan, the reading the mesh uses)."""
        off = self._probe_offsets()
        z = self._mesh_scan_z()
        out = []
        self.toolhead.manual_move([None, None, ZERO_START], 10.)
        for px, py in points:
            cmd = self.gcode.create_gcode_command(
                "PROBE", "PROBE", {'METHOD': 'scan', 'SAMPLE_TIME': '0.5'})
            self.toolhead.manual_move([px - off[0], py - off[1]], 150.)
            self.toolhead.manual_move([None, None, z], 10.)
            self.toolhead.wait_moves()
            session = self.probe.start_probe_session(cmd)
            try:
                session.run_probe(cmd)
                res = session.pull_probed_results()
            finally:
                session.end_probe_session()
            out.append(float(res[0][2]))
            self.toolhead.manual_move([None, None, ZERO_START], 10.)
        self.toolhead.wait_moves()
        return out

    def _mesh_scan_z(self):
        """The nozzle height the mesh scans at ([bed_mesh]
        horizontal_move_z), kept within what the probe reads well."""
        st = self._status('configfile', self.reactor.monotonic())
        try:
            z = float(st.get('settings', {})['bed_mesh']['horizontal_move_z'])
        except (KeyError, TypeError, ValueError):
            z = 1.5
        return min(max(z, 1.), 3.)

    def _prime_heights(self, plan):
        """How far the bed at the blob and along the wipe lies above or below
        what the mesh says there; returns a reason if it cannot be told. The
        mesh covers only the part's surroundings, and beyond its edge Klipper
        goes on with the edge's height; the corner can be 0.1 mm off that,
        and the wipe runs at 0.2 mm. RatOS reads two extra points for the
        same reason. The wipe is read exactly where it runs. The blob is up
        to 27 mm from the nearest point the probe can read; it is laid at
        0.5 mm, and a corner that is not flat gets none. Two readings inside
        the mesh tie the others to it, so a slow drift of the probe drops
        out. No single reading is trusted: they must agree, are taken once
        more if they do not, and then the blob is left out (Astra)."""
        try:
            if not hasattr(self.probe, 'start_probe_session'):
                raise ValueError("the probe has no scan reading")
            lo, hi = self._probe_range()

            def near(px, py, a=lo, b=hi):
                return (min(max(px, a[0]), b[0]), min(max(py, a[1]), b[1]))
            blob = near(plan['x'], plan['y'])
            points = [blob] + list(plan['wipe'])
            mesh = getattr(self.bed_mesh, 'z_mesh', None)
            if mesh is None:                      # by hand, without a mesh
                calc, ties = (lambda x, y: 0.), []
            else:
                calc, mp = mesh.calc_z, mesh.get_mesh_params()
                a = (max(lo[0], mp['min_x']), max(lo[1], mp['min_y']))
                b = (min(hi[0], mp['max_x']), min(hi[1], mp['max_y']))
                # the two corners of the mesh on the blob's side
                ties = [near(px, blob[1], a, b) for px in (a[0], b[0])]
            for attempt in (1, 2):
                read = self._scan_height(ties + points)
                shift = ([float(calc(*t)) - r for t, r in zip(ties, read)]
                         or [-self._probe_offsets()[2]])
                # The higher of the two: the nozzle then stays further up
                bed = [v + max(shift) for v in read[len(ties):]]
                why = self._prime_doubt(shift, bed)
                if why is None:
                    break
                self.log.mark("readings at the blob, try %d: %s" % (attempt,
                                                                    why))
            if why is not None:
                raise ValueError(why)
            z0 = bed[0] - float(calc(plan['x'], plan['y']))
            z = [b - float(calc(*w)) for b, w in zip(bed[1:], plan['wipe'])]
            if not all(abs(v) <= PRIME_HEIGHT_MAX for v in [z0] + z):
                raise ValueError("the probe reads the bed there %+.2f mm at "
                                 "the blob and %+.2f to %+.2f mm at the wipe, "
                                 "from the mesh" % (z0, min(z), max(z)))
        except Exception as e:
            if (self.printer.is_shutdown()
                    or not self._homed(self.reactor.monotonic())):
                raise
            logging.exception("sv08max_print: height at the prime blob")
            return ("no height for the bed at the blob's spot (%s)"
                    % (str(e) or e.__class__.__name__,))
        plan['z0'], plan['z'] = z0, z
        self.log.mark("bed at the blob %+.3f mm, along the wipe %s mm from "
                      "the mesh" % (z0, " ".join("%+.3f" % v for v in z)))
        return None

    def _prime_doubt(self, shift, bed):
        """What is wrong with the readings, or None. shift: mesh minus probe
        at the points inside the mesh. bed: the bed at the blob, and at the
        wipe's start, middle and end. Not-a-number fails every test."""
        if not max(shift) - min(shift) <= PRIME_AGREE or not all(
                math.isfinite(v) for v in shift + bed):
            return ("two readings inside the mesh are %.2f mm apart"
                    % (max(shift) - min(shift),))
        blob, a, b, c = bed
        if not abs(b - (a + c) / 2.) <= PRIME_AGREE:
            return ("the three readings along the wipe are not in line, by "
                    "%.2f mm" % (abs(b - (a + c) / 2.),))
        if not abs(a - c) <= PRIME_SLOPE_MAX:
            return ("the bed changes by %.2f mm along the wipe"
                    % (abs(a - c),))
        if not abs(blob - a) <= PRIME_CORNER_MAX:
            return ("the corner is %+.2f mm from the bed at the wipe: is the "
                    "sheet flat there?" % (blob - a,))
        return None

    def _prime_up(self):
        """A negative babystep brings the nozzle closer than the zero check
        found the sheet. The first layer needs that, the wipe at 0.2 mm does
        not: this much is added to its height, so that no babystep can push
        it into the sheet (Astra)."""
        origin = self._status('gcode_move',
                              self.reactor.monotonic()).get('homing_origin')
        if origin is None:
            return 0.
        return max(0., self.growth_applied - float(origin[2]))

    def _z_apply(self, gcmd):
        """Z offset for printing = saved babystep + nozzle growth for the
        print temperature + the zero check's result. The line always shows where the growth value
        comes from (Astra, P2.8 design review)."""
        self._set_phase('prime')
        job = self.job or {}
        saved = self._saved_offset()
        hotend = job.get('hotend', 0.)
        coef, source = self._growth_source()
        growth = self._growth_for(hotend)
        # What this module adds by itself; Z_OFFSET_SAVE leaves it out
        self.growth_applied = self.zero_fix + growth
        total = saved + self.growth_applied
        self._run(["SET_GCODE_OFFSET Z=%.4f" % (total,)])
        gcmd.respond_info(
            "Z offset %+.3f mm: saved babystep %+.3f mm, zero check %+.3f "
            "mm, nozzle growth %+.3f mm at %.0f C (%s)" % (
                total, saved, self.zero_fix, growth, hotend,
                ("%.4f mm per 100 C, %s" % (coef, source)) if coef > 0.
                else source))
        self.log.mark("z offset %+.3f (babystep %+.3f, zero check %+.3f, "
                      "growth %+.3f, %s) board %.1f C"
                      % (total, saved, self.zero_fix, growth,
                         source.split(':')[0].split(' (')[0],
                         self._board_temp()))

    def _prime_for_print(self, gcmd):
        plan = self.prime_plan
        if plan is None:
            return
        ext = self.printer.lookup_object('heaters').lookup_heater('extruder')
        if ext.get_temp(self.reactor.monotonic())[0] < 180.:
            self._prime_skip(gcmd, "hotend below 180 C")
            return
        self.prime_done = (plan['x'], plan['y'])
        self._run(self._prime_gcode(plan))
        gcmd.respond_info("Prime blob at X%.0f Y%.0f (bed there %+.3f mm "
                          "from the mesh)" % (plan['x'], plan['y'],
                                              plan['z0']))
        self.log.mark("prime at X%.0f Y%.0f" % (plan['x'], plan['y']))

    def cmd_svmax_print_end(self, gcmd):
        """_SVMAX_PRINT_END: called first thing in END_PRINT / CANCEL_PRINT.
        The session log keeps running through the cooldown."""
        now = self.reactor.monotonic()
        reason = gcmd.get('REASON', 'print end')
        self.sd_started = False
        self._pa_stop(gcmd, reason)
        self.log.end(now)
        self.log.mark(reason)
        if self.job is not None:
            # A cancel (by hand, or Mainsail's on_error_gcode after a print
            # error) ends save eligibility: save the babystep during the
            # print. Only a print that ends normally keeps it (Astra, P2.7.1).
            self._finish_job(keep_save=(reason != 'cancel'))
        elif self.phase != 'idle':
            self._set_phase('end')
        # Put Sovol's touch spot back in case a print stopped mid-start.
        self._restore_touch_spot()
        if self.prime_done is not None:
            gcmd.respond_info("Take the prime blob at X%.0f Y%.0f and its "
                              "wipe line off the sheet too: the next print "
                              "puts its own there"
                              % self.prime_done)
            self.prime_done = None

    # ------------------------------------------------------------------
    # Heat soak
    # ------------------------------------------------------------------
    def _soak_threshold(self, quality, forced):
        if forced:
            return forced, "forced"
        if self.soak_threshold > 0.:
            return self.soak_threshold, "soak_threshold"
        name, thr = SOAK_QUALITY[quality]
        return thr, "quality %d (%s)" % (quality, name)

    def cmd_HEAT_SOAK(self, gcmd):
        mode = gcmd.get('MODE', self.soak_mode).lower()
        if mode not in SOAK_MODES:
            raise gcmd.error("MODE must be adaptive, measure or off")
        if mode == 'off':
            gcmd.respond_info("Heat soak off (soak_mode: off)")
            return
        quality = gcmd.get_int('QUALITY', self.soak_quality, minval=1, maxval=5)
        threshold, origin = self._soak_threshold(
            quality, gcmd.get_float('THRESHOLD', 0., minval=0.))
        min_s = gcmd.get_float('MIN', self.soak_min, minval=0.) * 60.
        max_s = gcmd.get_float('MAX', self.soak_max, above=0.) * 60.
        truth = gcmd.get_int('TRUTH', 1 if self.soak_truth else 0)
        self._heat_soak(gcmd, mode, threshold, origin, min_s, max_s, truth)

    def _heat_soak(self, gcmd, mode, threshold, origin, min_s, max_s, truth,
                   check=None, after="Continuing.", strict=False):
        """strict (a print start): no probe data is an error, which stops
        the start; it is not taken as a settled printer (Astra, Dec 22)."""
        min_s = min(min_s, max_s)
        add_client = getattr(self.probe, 'add_client', None)
        if add_client is None or not hasattr(self.probe, 'get_offsets'):
            if strict:
                raise gcmd.error("The heat soak needs the eddy probe's data "
                                 "stream (soak_mode: off prints without a "
                                 "soak)")
            gcmd.respond_raw("!! Heat soak skipped: no eddy probe data stream")
            return
        now = self.reactor.monotonic()
        if not self._homed(now):
            raise gcmd.error("Heat soak needs X, Y and Z homed (G28)")
        own_log = False
        if self.log_session and not self.log.active():
            self.log.open(now, "HEAT_SOAK")
            own_log = True
        prev_phase = self.phase
        prev_watch = self.watching
        if self.watching is None:
            self.watching = "the heat soak"
        self._set_phase('soak')
        self._park_soak()
        truth_start = None
        try:
            if truth:
                self.z_doubt = True
                truth_start = self._touch_median(gcmd, 3)
                self.z_doubt = False
                self._move_z(self.soak_z)
            result = self._soak_run(gcmd, add_client, mode, threshold, origin,
                                    min_s, max_s, check, after, strict)
            if truth and truth_start is not None:
                self.z_doubt = True
                truth_end = self._touch_median(gcmd, 3)
                self.z_doubt = False
                moved_um = (truth_end - truth_start) * 1000.
                probe_um = result.get('moved', 0.)
                msg = ("Ground truth: nozzle touch moved %+.0f um during the "
                       "soak, the probe reported %+.0f um" % (moved_um,
                                                              probe_um))
                gcmd.respond_info(msg)
                self.log.mark(msg)
                logging.info("sv08max_print: %s (touch %.4f -> %.4f)", msg,
                             truth_start, truth_end)
        finally:
            self.soak_z_now = self.soak_rate_now = None
            self.watching = prev_watch
            # No blind lift after a touch that failed (Astra, Dec 22).
            # In a print start _abort deals with Z; HEAT_SOAK by hand here.
            if self.z_doubt:
                if not strict:
                    self.z_doubt = False
                    self.park_blocked = True
                    if not self.printer.is_shutdown():
                        self._invalidate_z()
            elif (not self.printer.is_shutdown()
                  and self._homed(self.reactor.monotonic())):
                self._try_run(self._move_z_lines(self.soak_z + 8.))
            self._show(None)
            self.phase = prev_phase
            if own_log:
                self.log.end(self.reactor.monotonic())
                self._log_row(self.reactor.monotonic())
                self.log.close()
        return result

    def _move_z_lines(self, z):
        return ["SAVE_GCODE_STATE NAME=_svmax_move", "G90",
                "G1 Z%.3f F600" % (z,), "M400",
                "RESTORE_GCODE_STATE NAME=_svmax_move MOVE=0"]

    def _has_mainline_tap(self):
        return bool(self.eddy is not None
                    and hasattr(self.eddy, 'eddy_tap_session')
                    and not hasattr(self.eddy, 'run_contact_probe'))

    def _has_contact_probe(self):
        return bool(self.eddy is not None
                    and (hasattr(self.eddy, 'run_contact_probe')
                         or hasattr(self.eddy, 'eddy_tap_session')))

    def _probe_is_calibrated(self, now):
        if self.probe is None:
            return False
        if self.probe.get_status(now).get('is_calibrated', False):
            return True
        cal = getattr(self.eddy, 'calibration', None)
        freqs = getattr(cal, 'cal_freqs', None)
        return bool(freqs is not None and len(freqs) > 2)

    def _tap_once(self, gcmd, retract_dist=2.0):
        """Perform a single native Mainline Klipper EddyTap probe and return
        (x, y, z_contact). EddyTap retracts automatically by retract_dist."""
        params = {
            'METHOD': 'tap',
            'SAMPLES': '1',
            'SAMPLE_RETRACT_DIST': '%.3f' % (retract_dist,),
        }
        tap_cmd = self.gcode.create_gcode_command('PROBE', 'PROBE', params)
        session = self.eddy.eddy_tap_session.start_probe_session(tap_cmd)
        try:
            session.run_probe(tap_cmd)
            res = session.pull_probed_results()[0]
        finally:
            session.end_probe_session()
        self.toolhead.wait_moves()
        return (float(res[0]), float(res[1]), float(res[2]))

    def _touch_values(self, gcmd, count, before=None, after=None):
        """Nozzle touches at the current XY; returns every contact Z. Uses
        Mainline EddyTap or Sovol's virtual contact. before() runs ahead of
        every touch and after() between a touch and its lift; both may raise
        to stop."""
        if not self._has_contact_probe():
            return None
        mainline_tap = self._has_mainline_tap()
        run = None if mainline_tap else getattr(self.eddy, 'run_contact_probe',
                                                None)
        zs = []
        for i in range(count):
            if self.printer.is_shutdown():
                raise gcmd.error("Klipper shut down; touches stopped")
            if before is not None:
                before()
            pos = (self._tap_once(gcmd, retract_dist=2.0) if mainline_tap
                   else run(gcmd))
            if not math.isfinite(float(pos[2])):
                raise gcmd.error("A nozzle touch gave no valid height")
            zs.append(float(pos[2]))
            if after is not None:
                after()
            if not mainline_tap:
                self.toolhead.manual_move([None, None, pos[2] + 2.], 5.)
                self.toolhead.wait_moves()
        return zs

    def _touch_median(self, gcmd, count):
        zs = self._touch_values(gcmd, count)
        if zs is None:
            gcmd.respond_info("Ground-truth check skipped: no contact probe")
            return None
        return _median(zs)

    def _soak_run(self, gcmd, add_client, mode, threshold, origin, min_s,
                  max_s, check=None, after="Continuing.", strict=False):
        buf = []
        state = {'stop': False}

        def on_batch(msg):
            if state['stop']:
                return False
            data = msg.get('data') if msg else None
            if data:
                buf.extend(data)
            return True

        start = self.reactor.monotonic()
        if mode == 'adaptive':
            plan = ("done when drift stays under %.1f nm/s [%s] for %.0f s, "
                    "%.0f-%.0f min" % (threshold, origin, self.soak_hold,
                                       min_s / 60., max_s / 60.))
        else:
            plan = "measuring drift for %.0f min" % (max_s / 60.,)
        gcmd.respond_info(
            "Heat soak (%s): eddy probe at Z%.1f over X%.0f Y%.0f, %s"
            % (mode, self.soak_z, self.soak_xy[0], self.soak_xy[1], plan))
        add_client(on_batch)
        seconds = _ProbeSeconds(start)
        percent = _SoakPercent(threshold, self.soak_hold)
        means = []
        first_z = last_z = slope = None
        last_sec = None
        next_report = start + 60.
        hold_since = {}        # per level, for the measure-mode report
        reached = {}
        live_since = None      # adaptive exit: start of the current run of
                               # valid, in-limit 1-second windows
        result = 'max'
        try:
            while True:
                now = self.reactor.pause(self.reactor.monotonic() + 0.5)
                if self.printer.is_shutdown():
                    raise gcmd.error("Heat soak ended by shutdown")
                if check is not None:
                    check()
                # Keep the toolhead's clock current, as Klipper's own heat
                # waits do (the probe is parked, nothing is moving).
                self.toolhead.get_last_move_time()
                samples = buf[:]
                del buf[:]
                for sec, zmean in seconds.feed(samples, now):
                    if last_sec is not None and sec - last_sec > 2:
                        live_since = None      # gap in the data
                    last_sec = sec
                    means.append((float(sec), zmean))
                    if first_z is None:
                        first_z = zmean
                    last_z = zmean
                    while means and means[0][0] <= sec - self.soak_window:
                        means.pop(0)
                    slope = None
                    if len(means) >= 0.8 * self.soak_window:
                        slope = _slope(means) * 1e6
                        percent.add(slope)
                        for lv in SOAK_LEVELS:
                            if abs(slope) <= lv:
                                hold_since.setdefault(lv, sec)
                                if (sec - hold_since[lv] >= self.soak_hold
                                        and lv not in reached):
                                    reached[lv] = now - start
                            else:
                                hold_since.pop(lv, None)
                    if slope is not None and abs(slope) <= threshold:
                        if live_since is None:
                            live_since = sec
                    else:
                        live_since = None
                    self.soak_z_now = zmean
                    self.soak_rate_now = slope
                elapsed = now - start
                if now - seconds.last_sample > 2.:
                    live_since = None          # no readings right now
                if now - seconds.last_second >= SOAK_NO_DATA:
                    result = 'nodata'
                    break
                if (mode == 'adaptive' and live_since is not None
                        and last_sec - live_since >= self.soak_hold
                        and elapsed >= min_s):
                    result = 'done'
                    break
                if (elapsed >= max_s
                        and now - seconds.last_second <= SOAK_SECOND_AGE):
                    # A gap right here: wait for data, or for the stop above.
                    # Enough time for a trend, and still none: the readings
                    # come and go, which is not a drifting probe.
                    if (strict and mode == 'adaptive' and slope is None
                            and max_s >= self.soak_window + 10.):
                        raise gcmd.error(
                            "The eddy probe's readings come and go: no usable "
                            "trend after %.0f min of soak" % (elapsed / 60.,))
                    break
                held = last_sec - live_since if live_since is not None else 0
                percent.held(held)
                self._show(self._soak_text(mode, elapsed, max_s, percent,
                                           slope, threshold, held))
                if now >= next_report:
                    next_report = now + 60.
                    moved = ((last_z - first_z) * 1000.
                             if first_z is not None else 0.)
                    air = self._temp('temperature_sensor chamber_air', now)
                    gcmd.respond_info(
                        "Heat soak %.0f min: Z drift %s, moved %+.0f um%s"
                        % (elapsed / 60., "settling" if slope is None
                           else "%+.0f nm/s" % (slope,), moved,
                           "" if math.isnan(air) else
                           ", chamber %.1f C" % (air,)))
        finally:
            state['stop'] = True
        elapsed = self.reactor.monotonic() - start
        moved = (last_z - first_z) * 1000. if first_z is not None else 0.
        drift = "n/a" if slope is None else "%+.0f nm/s" % (slope,)
        levels = "under " + ", ".join(
            "%.0f%s at %s" % (lv, " nm/s" if i == 0 else "",
                              ("%.1f" % (reached[lv] / 60.,)) if lv in reached
                              else "-")
            for i, lv in enumerate(SOAK_LEVELS)) + " min (- = not reached)"
        if result == 'nodata':
            text = ("Heat soak stopped after %.1f min: no eddy readings for "
                    "%.0f s (out of range at Z%.1f?)."
                    % (elapsed / 60., SOAK_NO_DATA, self.soak_z))
            if strict:
                raise gcmd.error(text)
            gcmd.respond_raw("!! " + text + " Continuing.")
        elif result == 'done':
            text = ("Heat soak done in %.1f min: Z drift %s, under %.1f nm/s "
                    "for %.0f s. Z moved %+.0f um."
                    % (elapsed / 60., drift, threshold, self.soak_hold, moved))
            gcmd.respond_info(text)
        elif mode == 'measure':
            text = ("Heat soak measured %.1f min: Z drift %s, Z moved %+.0f "
                    "um. Drift held %s." % (elapsed / 60., drift, moved,
                                            levels))
            gcmd.respond_info(text)
        else:
            text = ("Heat soak reached its %.0f min limit: Z drift %s (target "
                    "%.1f nm/s), Z moved %+.0f um. %s"
                    % (max_s / 60., drift, threshold, moved, after))
            gcmd.respond_info(text)
        self.log.mark(text)
        logging.info("sv08max_print soak %s %s: %.1f min, drift %s, moved %+.0f "
                     "um, levels %s", mode, result, elapsed / 60., drift, moved,
                     levels)
        return {'result': result, 'moved': moved, 'minutes': elapsed / 60.}

    def _soak_text(self, mode, elapsed, max_s, percent, slope, threshold,
                   held):
        """Drift in um per minute: 50 nm/s is 3."""
        minutes = elapsed / 60.
        if mode != 'adaptive':
            return "Heat soaking %.0f%% | %.0f of %.0f min" % (
                min(99., 100. * elapsed / max_s), minutes, max_s / 60.)
        if slope is None:
            tail = "measuring drift"
        elif held > 0:
            tail = "steady for %.0f of %.0f s" % (held, self.soak_hold)
        else:
            tail = "drift %.1f um/min, needs %.1f" % (abs(slope) * 0.06,
                                                      threshold * 0.06)
        return "Heat soaking %.0f%% | %.0f min | %s" % (percent.value,
                                                        minutes, tail)

    # ------------------------------------------------------------------
    # Touch check: the last word at the end of a print's heat soak
    # ------------------------------------------------------------------
    def _check_wanted(self, job):
        return bool(job['soak'] and self.soak_mode == 'adaptive'
                    and self.check_on and job['touch_check'])

    def _touch_check(self, gcmd, job, began, threshold, settled):
        """Is the printer really still? One nozzle clean, then a set of
        touches, a wait, and a set at the same point. When the averages agree
        the soak is over; when they do not, the soak goes on and every new
        set is compared with the one before, until the time limit (counted
        from the start of the soak) stops the print start. settled: the
        soak's own rule passed. Returns True when the nozzle is clean and the
        touch-off can follow directly; False when touches too scattered to
        judge were accepted on the soak's word, so it is cleaned again.
        Changes no offset, mesh or Z reference. Any fault raises, and
        _abort turns the heat off."""
        if not self._has_contact_probe():
            raise gcmd.error("The touch check needs a contact probe "
                             "(soak_touch_check: False prints without it)")
        self._set_phase('touch_check')
        gap = self.check_gap * 60.
        limit = max(threshold, CHECK_FLOOR) * gap / 1e6        # mm
        total = max(self.check_max,
                    self.soak_max + self.check_gap + CHECK_EXTRA) * 60.
        # what the head took to get warm does not count against the touches
        deadline = job['check_until'] = (began + total
                                         + job.get('head_waited', 0.))
        job['check_minutes'] = total / 60.
        spot = self._random_spot() or tuple(self.soak_xy)
        off = self._probe_offsets()
        place = {'nozzle_xy': spot,
                 'coil_xy': (self.soak_xy[0] - off[0],
                             self.soak_xy[1] - off[1])}
        gcmd.respond_info(
            "Touch check: nozzle clean, then %d touches at X%.0f Y%.0f, and "
            "again every %.0f min until two averages in a row are within "
            "%.0f um. Up to %.0f min from the start of the soak."
            % (self.check_count, spot[0], spot[1], gap / 60., limit * 1000.,
               total / 60.))
        self._snap_cal()
        self._show("Touch check: cleaning the nozzle")
        self.z_doubt = True             # until the clean has finished
        self._run(["CLEAN_NOZZLE"])
        if not self._homed(self.reactor.monotonic()):
            raise gcmd.error("Not homed after the nozzle clean")
        self.z_doubt = False
        self._show("Touch check: nozzle settling at %.0f C"
                   % (self.touch_temp,))
        self._check_nozzle(gcmd, job)
        last = None                     # the last usable set
        moving = not settled            # is there a reason to doubt it is still?
        seen = None                     # last movement measured, mm
        number = 0
        while True:
            number += 1
            now = self._check_set(gcmd, job, place, number)
            if now is None and not moving:
                text = ("Touch check: the touches are too scattered to judge "
                        "(over %.0f um, twice). The heat soak itself passed, "
                        "so the print goes on. Check the nozzle tip and the "
                        "sheet." % (CHECK_SPREAD * 1000.,))
                gcmd.respond_raw("!! " + text)
                self.log.mark(text)
                self._check_lift()
                self._check_guard(gcmd, job, "after the touch check")
                return False
            if now is not None and last is not None:
                seen = last['z'] - now['z']      # + = away from the bed
                dt = now['mid'] - last['mid']
                still = abs(seen) <= limit + EPS
                text = ("Touch check %d: the gap changed %+.0f um in %.1f min "
                        "(limit %.0f): %s" % (
                            number - 1, seen * 1000., dt / 60., limit * 1000.,
                            "the printer is still. Soak done after %.0f min."
                            % ((self.reactor.monotonic() - began) / 60.,)
                            if still else "still moving, soaking on."))
                gcmd.respond_info(text)
                self.log.mark(text)
                if still:
                    self._check_lift()
                    self._check_guard(gcmd, job, "after the touch check")
                    return True
                moving = True
            if now is not None:
                last = now
            # The full wait after unusable sets too: it is one spot
            wake = (last['mid'] + gap - last['span'] / 2.
                    if now is not None else self.reactor.monotonic() + gap)
            if wake + CHECK_ROOM > deadline:
                raise gcmd.error(
                    "The printer was not confirmed still within %.0f min of "
                    "soak: %s" % (total / 60., (
                        "it moved %+.0f um in the last %.0f min (limit %.0f)"
                        % (seen * 1000., gap / 60., limit * 1000.))
                        if seen is not None else
                        "the probe never settled and the touches could not "
                        "tell"))
            self._check_wait(gcmd, job, place, wake, number + 1)

    def _check_guard(self, gcmd, job, where, steady=True):
        """Everything the comparison rests on: time left, chamber session, home
        position, nozzle and bed targets unchanged and reached. A bed above
        its target does not stop it: the touches see what that does."""
        if self.reactor.monotonic() >= job['check_until']:
            # Also after the touches: a late answer is no answer (Astra,
            # P2.10.0)
            raise gcmd.error("The printer was not confirmed still within "
                             "%.0f min of soak: time ran out %s"
                             % (job['check_minutes'], where))
        self._touch_guard(gcmd, job, where, steady)

    def _touch_guard(self, gcmd, job, where, steady=True):
        """The same without the soak's time limit: for the zero check and the
        handoff to print temperature."""
        self._checkpoint(gcmd, where)
        now = self.reactor.monotonic()
        if not self._homed(now):
            raise gcmd.error("The toolhead lost its home position %s"
                             % (where,))
        for name, obj, want, band in (
                ('Nozzle', 'extruder', self.touch_temp, CHECK_NOZZLE_BAND),
                ('Bed', 'heater_bed', job['bed'], CHECK_BED_BAND)):
            self._need_target(gcmd, obj, want, where)
            st = self._status(obj, now)
            try:
                temp = float(st['temperature'])
            except (KeyError, TypeError, ValueError):
                raise gcmd.error("%s temperature could not be read %s"
                                 % (name, where))
            if name == 'Bed':
                ok = temp >= want - band
            else:
                ok = not steady or abs(temp - want) <= band
            if not ok:
                raise gcmd.error("%s at %.1f C %s (target %.0f C)"
                                 % (name, temp, where, want))

    def _check_nozzle(self, gcmd, job):
        """The nozzle settled at the touch-off temperature: its length then
        stays the same for every set."""
        # Still on after the clean? Setting it below would hide that it was
        # turned off.
        self._need_target(gcmd, 'extruder', None, "after the nozzle clean")
        ext = self.printer.lookup_object('heaters').lookup_heater('extruder')
        self.printer.lookup_object('heaters').set_temperature(
            ext, self.touch_temp, wait=False)
        start = now = self.reactor.monotonic()
        steady = None
        while True:
            self._check_guard(gcmd, job, "before the touch check",
                              steady=False)
            if not abs(ext.get_temp(now)[0] - self.touch_temp) <= 1.:
                steady = None
            elif steady is None:
                steady = now
            elif now - steady >= CHECK_TEMP_HOLD:
                return
            if now - start > CHECK_TEMP_WAIT:
                raise gcmd.error("Nozzle did not settle at %.0f C within "
                                 "%.0f s" % (self.touch_temp, CHECK_TEMP_WAIT))
            self.toolhead.get_last_move_time()
            now = self.reactor.pause(now + 0.5)

    def _check_set(self, gcmd, job, place, number):
        """One set of touches: the average without its highest and lowest,
        and the time of its middle. A set that spreads too far is taken again
        once, then None."""
        for attempt in range(1, CHECK_TRIES + 1):
            self._check_guard(gcmd, job, "before a set of touches")
            self._drift_move(place, False)
            times = []

            def before(times=times):
                self.z_doubt = False
                self._check_guard(gcmd, job, "before a touch")
                times.append(self.reactor.monotonic())
                self._show("Touch check: set %d, touch %d of %d"
                           % (number, len(times), self.check_count))
                self.z_doubt = True

            def after():
                # Before the lift, with Z still in doubt: no move without a
                # home position. The rest is checked once the nozzle is up.
                if not self._homed(self.reactor.monotonic()):
                    raise gcmd.error("The toolhead lost its home position "
                                     "during a touch")
            zs = self._touch_values(gcmd, self.check_count, before, after)
            self.z_doubt = False
            self._check_guard(gcmd, job, "after a set of touches")
            order = sorted(zs)
            mean = sum(order[1:-1]) / (len(order) - 2.)
            spread = order[-1] - order[0]
            ok = spread <= CHECK_SPREAD + EPS
            # Everything for the log; only the full spread decides. The two
            # tighter limits Astra proposed are logged to be judged later.
            third = len(zs) // 3
            text = ("touch check set %d try %d at X%.2f Y%.2f: %s | trimmed "
                    "mean %.4f, mean %.4f, median %.4f, spread %.4f, inner "
                    "spread %.4f, first to last third %+.4f %s"
                    % (number, attempt, place['nozzle_xy'][0],
                       place['nozzle_xy'][1], " ".join("%.4f" % z for z in zs),
                       mean, sum(zs) / len(zs), _median(zs), spread,
                       order[-2] - order[1],
                       _median(zs[-third:]) - _median(zs[:third]),
                       "ok" if ok else "too scattered"))
            logging.info("sv08max_print: %s", text)
            self.log.mark(text)
            gcmd.respond_info(
                "Touch check: set %d averages %.4f mm (%d touches, spread "
                "%.0f um)%s" % (number, mean, len(zs), spread * 1000.,
                                "" if ok else ", too scattered"))
            if ok:
                return {'z': mean, 'mid': sum(times) / len(times),
                        'span': times[-1] - times[0]}
        return None

    def _check_wait(self, gcmd, job, place, until, number):
        """Probe back at the soak spot until the next set. Its readings go to
        the session log; if they stop, the start stops."""
        self._drift_move(place, True)
        buf = []
        state = {'on': True}

        def on_batch(msg):
            if not state['on']:
                return False
            data = msg.get('data') if msg else None
            if data:
                buf.extend(data)
            return True
        now = self.reactor.monotonic()
        seconds = _ProbeSeconds(now)
        self.probe.add_client(on_batch)
        try:
            while now < until:
                now = self.reactor.pause(now + 0.5)
                self._check_guard(gcmd, job, "during the touch check")
                left = max(0, int(math.ceil(until - now)))
                self._show("Touch check: set %d in %d:%02d"
                           % (number, left // 60, left % 60))
                self.toolhead.get_last_move_time()
                samples = buf[:]
                del buf[:]
                for sec, zmean in seconds.feed(samples, now):
                    self.soak_z_now = zmean
                if now - seconds.last_second >= SOAK_NO_DATA:
                    raise gcmd.error("No eddy probe readings for %.0f s "
                                     "during the touch check"
                                     % (SOAK_NO_DATA,))
        finally:
            state['on'] = False
            self.soak_z_now = None

    def _check_lift(self):
        self.toolhead.manual_move([None, None, DRIFT_LIFT], 5.)
        self.toolhead.wait_moves()

    # ------------------------------------------------------------------
    # Z offset: saved babystep and nozzle growth
    # ------------------------------------------------------------------
    def _saved_offset(self):
        try:
            return float(self.state.get('z_offset_mm', 0.))
        except (TypeError, ValueError):
            return 0.

    def _growth_approved(self):
        """The value NOZZLE_GROWTH_CALIBRATE approved on this printer, or
        None."""
        v = self.state.get('nozzle_growth_mm_per_100c')
        if v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def _growth_coef(self):
        return self._growth_source()[0]

    def _growth_source(self):
        """(mm per 100 C in use, where it comes from). Order (Astra, P2.8
        design review): a number in nozzle_growth (0 = off) wins; with auto,
        the value approved on this printer, then nozzle_growth_stock if it
        is set (opt-in, off by default, so an upgrade never adds a value to
        a machine whose babystep already absorbed the growth), else 0."""
        if self.growth_cfg is not None:
            if self.growth_cfg <= 0.:
                return 0., "off (nozzle_growth: 0)"
            return self.growth_cfg, "set in SV08Max_Print.cfg (nozzle_growth)"
        approved = self._growth_approved()
        if approved is not None:
            when = (self.state.get('nozzle_growth_approved') or {}).get('time')
            return approved, "approved on this printer%s" % (
                (" " + when) if when else "")
        if self.growth_stock > 0.:
            return self.growth_stock, ("stock value (nozzle_growth_stock), "
                                       "not measured on this printer")
        return 0., ("none: not calibrated (run NOZZLE_GROWTH_CALIBRATE, or "
                    "set nozzle_growth_stock)")

    def _growth_for(self, target):
        coef = self._growth_coef()
        if coef <= 0. or target <= 0.:
            return 0.
        return coef * (target - self.growth_zero) / 100.

    def _height_examples(self):
        return ("%+.3f mm at 220 C, %+.3f mm at 260 C"
                % (self._growth_for(220.), self._growth_for(260.)))

    def _growth_to(self, target, why):
        want = self.zero_fix + self._growth_for(target)
        delta = want - self.growth_applied
        if abs(delta) < 0.0005:
            return
        self.growth_applied = want
        self._run(["SET_GCODE_OFFSET Z_ADJUST=%.4f" % (delta,)])
        self.log.mark("%s %+.3f mm at %.0f C" % (why, want, target))

    def cmd_svmax_nozzle_temp(self, gcmd):
        """_SVMAX_NOZZLE_TEMP S=<target>: called by the M104 and
        SET_HEATER_TEMPERATURE wrappers. While printing, keeps the nozzle
        growth part of the Z offset in step with the new temperature, the
        way RatOS does; a babystep made during the print is kept. While
        paused nothing is changed: RESUME puts back the Z offset from the
        moment of the pause, and _SVMAX_Z_SYNC then corrects it once."""
        target = gcmd.get_float('S', 0., minval=0.)
        if self.phase not in ('prime', 'printing') or target <= 0.:
            return
        if self._paused():
            return
        self._growth_to(target, "zero check and nozzle growth together")

    def cmd_svmax_z_sync(self, gcmd):
        """_SVMAX_Z_SYNC: last step of RESUME (SV08Max_Macros.cfg)."""
        if self.phase not in ('prime', 'printing') or self._paused():
            return
        now = self.reactor.monotonic()
        target = self._status('extruder', now).get('target', 0.)
        if target > 0.:
            self._growth_to(target, "nozzle growth after resume")

    def cmd_Z_OFFSET_SAVE(self, gcmd):
        if not self.babystep_save:
            raise gcmd.error("babystep_save is off in SV08Max_Print.cfg")
        if self.job is not None and self.phase in ('prime', 'printing'):
            growth = self.growth_applied
        elif self.job is None and self.last_print is not None:
            growth = self.last_print['growth']
        else:
            raise gcmd.error(
                "Z_OFFSET_SAVE works during a print started by START_PRINT, "
                "or after it ends. Not now: %s." % (
                    ("the print start is at '%s'" % (self.phase,))
                    if self.job is not None else
                    "no print has run since the last restart or failed start"))
        now = self.reactor.monotonic()
        origin = self._status('gcode_move', now).get('homing_origin')
        if origin is None:
            raise gcmd.error("No Z offset to save")
        current = float(origin[2])
        old = self._saved_offset()
        new = round(current - growth, 4)
        if abs(new) > Z_OFFSET_MAX + EPS:
            # It would not be used at the next restart either
            raise gcmd.error(
                "Not saved: a babystep of %+.3f mm is more than the %.2f mm "
                "limit, about a whole first layer. Something else is wrong: "
                "look at the nozzle tip, the sheet and the zero check. The "
                "saved babystep stays %+.3f mm." % (new, Z_OFFSET_MAX, old))
        self._save_state({'z_offset_mm': new, 'z_offset_rev': Z_OFFSET_REV,
                          'z_offset_old_mm': None,
                          'z_offset_saved': time.strftime("%Y-%m-%d %H:%M")})
        gcmd.respond_info(
            "Saved Z babystep %+.3f mm (was %+.3f). It is applied on every "
            "print%s. No SAVE_CONFIG needed."
            % (new, old, "; the zero check and nozzle growth are separate"
               if growth else ""))

    def cmd_Z_OFFSET_CLEAR(self, gcmd):
        self._save_state({'z_offset_mm': 0., 'z_offset_rev': Z_OFFSET_REV,
                          'z_offset_old_mm': None,
                          'z_offset_saved': time.strftime("%Y-%m-%d %H:%M")})
        gcmd.respond_info("Saved Z babystep cleared (0.000 mm)")

    def _growth_check(self, gcmd, ext, temp, where):
        """The nozzle must still have this target and be within
        GROWTH_TEMP_BAND of it, and Klipper must be running. Returns the
        reading."""
        if self.printer.is_shutdown():
            raise gcmd.error("Klipper shut down %s. Nothing saved." % (where,))
        cur, target = ext.get_temp(self.reactor.monotonic())
        if abs(target - temp) > 0.01:
            raise gcmd.error("Nozzle target changed to %.0f C %s. Nothing "
                             "saved." % (target, where))
        if math.isnan(cur) or abs(cur - temp) > GROWTH_TEMP_BAND:
            raise gcmd.error("Nozzle at %.1f C %s (wanted %.0f +-%.0f C). "
                             "Nothing saved." % (cur, where, temp,
                                                 GROWTH_TEMP_BAND))
        return cur

    def _growth_heat_to(self, gcmd, ext, temp):
        """Set the nozzle target once and wait with this module's own loop (a
        time limit, and no hang if the target is changed). The target is
        never set again for this temperature: after this, it is only
        checked, so a change made by anything else stops the calibration
        (Astra, P2.7.4)."""
        if self.printer.is_shutdown():
            raise gcmd.error("Klipper is shut down. Nothing saved.")
        pheaters = self.printer.lookup_object('heaters')
        pheaters.set_temperature(ext, temp, wait=False)
        now = start = self.reactor.monotonic()
        settled_since = None
        while True:
            if self.printer.is_shutdown():
                raise gcmd.error("Klipper shut down while heating. Nothing "
                                 "saved.")
            cur, target = ext.get_temp(now)
            if abs(target - temp) > 0.01:
                raise gcmd.error("Nozzle target changed to %.0f C while "
                                 "heating. Nothing saved." % (target,))
            if abs(cur - temp) <= 1.:
                if settled_since is None:
                    settled_since = now
                elif now - settled_since >= 5.:
                    break
            else:
                settled_since = None
            if now - start > GROWTH_HEAT_TIMEOUT:
                raise gcmd.error("Nozzle did not reach %.0f C within %.0f s. "
                                 "Nothing saved." % (temp, GROWTH_HEAT_TIMEOUT))
            now = self.reactor.pause(now + 0.5)

    def _growth_hold(self, gcmd, ext, temp, hold):
        """Hold for this long, checking target, temperature and shutdown
        every 0.5 s. Sets nothing."""
        gcmd.respond_info("Holding %.0f C for %.0f s" % (temp, hold))
        end = self.reactor.monotonic() + hold
        while True:
            self._growth_check(gcmd, ext, temp, "during the hold")
            now = self.reactor.monotonic()
            if now >= end:
                break
            self.reactor.pause(min(end, now + 0.5))

    def _growth_set(self, gcmd, ext, temp, label, count, tol, retries, bx,
                    by):
        """One set: count touches, median. A set spreading more than tol is
        thrown away and redone, up to retries times (RatOS/Klipper:
        SAMPLES_TOLERANCE_RETRIES). The heater is checked before every
        touch and after every set."""
        for attempt in range(1, retries + 2):
            readings = []

            def before(readings=readings):
                readings.append(self._growth_check(
                    gcmd, ext, temp, "before a touch"))
            zs = self._touch_values(gcmd, count, before)
            if not zs:
                raise gcmd.error("Calibration failed: no contact result")
            self._growth_check(gcmd, ext, temp, "after the touches")
            med = _median(zs)
            spread = max(zs) - min(zs)
            line = ("%s, %.0f C (nozzle %.1f-%.1f C): %s mm (median %.4f, "
                    "spread %.4f)" % (label, temp, min(readings),
                                      max(readings),
                                      ", ".join("%.4f" % z for z in zs), med,
                                      spread))
            ok = spread <= tol + EPS
            # Every attempt to klippy.log directly (Astra, P2.7.6): the
            # session log is not open during a calibration.
            logging.info("sv08max_print: growth %s %.0f C try %d of %d: %s "
                         "median %.4f spread %.4f %s", label, temp, attempt,
                         retries + 1, " ".join("%.4f" % z for z in zs), med,
                         spread, "ok" if ok else "redo")
            if ok:
                gcmd.respond_info(line)
                return {'temp': temp, 'median': med, 'spread': spread,
                        'touches': zs, 'tries': attempt,
                        'nozzle_c': sum(readings) / len(readings)}
            if attempt <= retries:
                gcmd.respond_info("%s: spread over %.3f mm, set redone (%d "
                                  "of %d)" % (line, tol, attempt, retries))
            else:
                # The last failed set is shown too (Astra, P2.7.6).
                gcmd.respond_info("%s: spread over %.3f mm (try %d of %d, "
                                  "the last)" % (line, tol, attempt,
                                                 retries + 1))
        raise gcmd.error(
            "Touches at %.0f C did not agree within %.3f mm in %d tries (last "
            "set %s mm, spread %.4f): check the nozzle tip for plastic and "
            "the bed at X%.0f Y%.0f. Nothing saved."
            % (temp, tol, retries + 1, ", ".join("%.4f" % z for z in zs),
               spread, bx, by))

    def cmd_NOZZLE_GROWTH_CALIBRATE(self, gcmd):
        low = gcmd.get_float('LOW', self.touch_temp, minval=100., maxval=200.)
        high = gcmd.get_float('HIGH', 250., minval=180., maxval=290.)
        count = gcmd.get_int('COUNT', GROWTH_TOUCHES, minval=3, maxval=10)
        tol = gcmd.get_float('TOLERANCE', GROWTH_SPREAD, minval=0.005,
                             maxval=0.05)
        retries = gcmd.get_int('RETRIES', GROWTH_RETRIES, minval=0,
                               maxval=20)
        settle = gcmd.get_int('SETTLE', GROWTH_SETTLE, minval=0, maxval=10)
        if high - low < 60.:
            raise gcmd.error("HIGH must be at least 60 C above LOW")
        if not self._has_contact_probe():
            raise gcmd.error("No contact probe (EddyTap or Sovol virtual "
                             "contact) found")
        if self._printing(self.reactor.monotonic()) or self.job is not None:
            raise gcmd.error("Not during a print")
        gcmd.respond_info(
            "Nozzle growth calibration: cleaning the nozzle, %d settling "
            "touches, then %d touches each at %.0f, %.0f, %.0f and %.0f C "
            "(a set spreading more than %.3f mm is redone, up to %d times). "
            "About 15 minutes. Filament unloaded and ooze purged first "
            "(INSTALL.txt); keep the bed temperature steady (off is fine)."
            % (settle, count, low, high, low, high, tol, retries))
        bx, by = self._touch_center() or (250., 251.)
        pheaters = self.printer.lookup_object('heaters')
        ext = pheaters.lookup_heater('extruder')
        sets = []
        self.watching = "nozzle growth calibration"
        try:
            self._run(["CLEAN_NOZZLE"])
            for i, temp in enumerate((low, high, low, high)):
                hold = GROWTH_HOLD[0] if i % 2 == 0 else GROWTH_HOLD[1]
                self._growth_heat_to(gcmd, ext, temp)
                self._move_z(5., (bx, by))
                self._growth_check(gcmd, ext, temp,
                                   "after moving to the touch spot")
                self._growth_hold(gcmd, ext, temp, hold)
                if i == 0 and settle:
                    self._touch_values(gcmd, settle, lambda: self._growth_check(
                        gcmd, ext, temp, "before a touch"))
                    gcmd.respond_info("%d settling touches done (not used)"
                                      % (settle,))
                sets.append(self._growth_set(
                    gcmd, ext, temp, "Pair %d" % (i // 2 + 1), count, tol,
                    retries, bx, by))
                self._move_z(5.)
        finally:
            self.watching = None
            if not self.printer.is_shutdown():
                pheaters.set_temperature(ext, 0., wait=False)
        span = high - low
        c1 = (sets[1]['median'] - sets[0]['median']) / span * 100.
        c2 = (sets[3]['median'] - sets[2]['median']) / span * 100.
        if c2 < GROWTH_MIN - EPS:
            raise gcmd.error(
                "No measurable growth: pair 2 gives %.4f mm per 100 C (pair 1 "
                "%.4f), below %.2f. Nothing saved. Check that the touches "
                "work and the nozzle reached temperature."
                % (c2, c1, GROWTH_MIN))
        if c2 > GROWTH_MAX + EPS:
            raise gcmd.error(
                "Measured %.4f mm per 100 C (pair 1 %.4f), above 0.3. "
                "Nothing saved. Check the nozzle tip and try again."
                % (c2, c1))
        self._growth_result(gcmd, c1, c2, low, high, sets)

    def _growth_result(self, gcmd, c1, c2, low, high, sets):
        """Save the run as a measurement (pair 2, as RatOS) and decide what
        auto uses (Astra, P2.7.4: measurements separate from the approved
        value, compared before anything is published):
        - the two pairs disagree: nothing changes;
        - no value in use yet, or this matches the one in use: approved;
        - it differs from the one in use: approved only if the previous
          run (P2.7.6 or later, pairs agreeing) agrees with it; otherwise
          it waits for a run that confirms it.
        The stock value (nozzle_growth_stock) is not an approval: with only
        the stock value in use, the first agreeing run is approved directly
        (Astra, P2.8 design review)."""
        now_s = time.strftime("%Y-%m-%d %H:%M")
        consistent = abs(c1 - c2) <= GROWTH_AGREE + EPS
        run = {'coef': round(c2, 6), 'pairs': [round(c1, 6), round(c2, 6)],
               'consistent': consistent, 'time': now_s,
               'temps': [round(st['nozzle_c'], 1) for st in sets],
               'rev': GROWTH_RUN_REV}
        runs = list(self.state.get('nozzle_growth_runs') or [])
        previous = runs[-1] if runs else None
        prev_ok = previous is not None and self._run_confirms(previous)
        old = self._growth_approved()
        stock = (self.growth_stock if self.growth_cfg is None
                 and self.growth_stock > 0. else None)
        approve, why, by_runs = False, "", [now_s]
        if not consistent:
            why = ("Nothing changed: the two pairs differ by %.4f (limit "
                   "%.3f). Check the nozzle tip for plastic and run it again."
                   % (abs(c1 - c2), GROWTH_AGREE))
        elif old is None:
            approve, why = True, (
                "No measured value was in use%s." % (
                    (" (it replaces the stock value %.4f)" % (stock,))
                    if stock is not None else ""))
        elif abs(c2 - old) <= GROWTH_AGREE + EPS:
            approve, why = True, ("Matches the value in use (%.4f)." % (old,))
        elif prev_ok and abs(c2 - previous['coef']) <= GROWTH_AGREE + EPS:
            approve, by_runs = True, [previous['time'], now_s]
            why = ("Confirms the previous run (%s: %.4f), so it replaces "
                   "%.4f." % (previous['time'], previous['coef'], old))
        else:
            why = ("Differs from the value in use (%.4f) by %.4f: nothing "
                   "changed. If the next run agrees with this one, it "
                   "replaces it." % (old, abs(c2 - old)))
        updates = {
            'nozzle_growth_runs': (runs + [run])[-GROWTH_RUNS_KEPT:],
            'nozzle_growth_measured': now_s,
            'nozzle_growth_sets': [
                {'temp': st['temp'], 'median': round(st['median'], 6),
                 'spread': round(st['spread'], 6), 'tries': st['tries'],
                 'nozzle_c': round(st['nozzle_c'], 1),
                 'touches': [round(z, 6) for z in st['touches']]}
                for st in sets]}
        if approve:
            updates.update({
                'nozzle_growth_mm_per_100c': round(c2, 6),
                'nozzle_growth_uncertainty': None,
                'nozzle_growth_approved': {'time': now_s, 'runs': by_runs}})
        self._save_state(updates)
        lines = ["Nozzle growth: pair 1 %.4f, pair 2 %.4f mm per 100 C "
                 "(difference %.4f, limit %.3f: %s). Measurement %.4f (pair "
                 "2) saved. %s" % (c1, c2, abs(c1 - c2), GROWTH_AGREE,
                                   "they agree" if consistent
                                   else "they DO NOT agree", c2, why)]
        if approve and self.growth_cfg is None:
            lines.append(
                "In use from the next print (nozzle_growth: auto): %.4f mm "
                "per 100 C, counted from %.0f C: %s."
                % (c2, self.growth_zero, self._height_examples()))
            saved = self._saved_offset()
            before = old if old is not None else stock
            if saved and (before is None or abs(c2 - before) > 0.005):
                lines.append(
                    "A saved babystep of %+.3f mm is set. It was dialed in "
                    "with %s: watch the next first layer and save again. If "
                    "it was dialed in with growth off, run Z_OFFSET_CLEAR "
                    "before printing." % (saved, "a different growth value"
                                          if old is not None else
                                          "the stock growth value %.4f"
                                          % (stock,) if stock is not None
                                          else "growth off"))
        elif approve:
            lines.append(
                "Approved, but not used: nozzle_growth is %g in "
                "SV08Max_Print.cfg (set auto to use measured values)."
                % (self.growth_cfg,))
        elif self.growth_cfg is not None:
            lines.append("nozzle_growth is %g in SV08Max_Print.cfg."
                         % (self.growth_cfg,))
        gcmd.respond_info(" ".join(lines))

    # ------------------------------------------------------------------
    # Probe drift measurement (records only)
    # ------------------------------------------------------------------
    def cmd_PROBE_DRIFT_MEASURE(self, gcmd):
        """Heat the printer up while measuring, at one bed point, how far
        the nozzle really moved (touches) and how far the probe says it
        moved. Writes one CSV. Changes no setting, no offset and nothing in
        the print start."""
        def num(name, default, lo, hi):
            v = gcmd.get_float(name, default, minval=lo, maxval=hi)
            # "nan" passes Klipper's own range check (Astra, P2.9.0)
            if not math.isfinite(v):
                raise gcmd.error("%s must be a number" % (name,))
            return v
        bed_goal = num('BED', 105., 0., 150.)
        air_goal = num('CHAMBER', 60., 0., 100.)
        # As in a real soak: the pre-warm temperature (Astra, P2.9.0)
        nozzle = num('NOZZLE', min(160., max(100., self.prewarm_temp)),
                     100., 160.)
        max_s = num('MAX', 90., 5., 110.) * 60.
        min_s = min(max_s, num('MIN', 60., 0., 110.) * 60.)
        step = num('STEP', 2., 0.5, 20.)
        every = num('EVERY', 6., 2., 20.) * 60.
        count = gcmd.get_int('COUNT', DRIFT_TOUCHES, minval=3, maxval=7)
        x = num('X', self.soak_xy[0], -1000., 1000.)
        y = num('Y', self.soak_xy[1], -1000., 1000.)
        off = self._probe_offsets()
        run = {'gcmd': gcmd, 'count': count, 'nozzle': nozzle, 'bed': 0.,
               'air': 0., 'nozzle_xy': (x, y),
               'coil_xy': (x - off[0], y - off[1]), 'pairs': [], 'bad': 0,
               'touches': 0, 'gen': 0, 'buf': [], 'recent': [], 'from': 0.,
               'last_st': None, 'sec': None, 'last_data': 0., 'base': None,
               'setup': False, 'touching': False, 'fh': None,
               'file_error': None, 'start': self.reactor.monotonic()}
        pheaters = self.printer.lookup_object('heaters')
        ext = pheaters.lookup_heater('extruder')
        bed = pheaters.lookup_heater('heater_bed')
        self._drift_ready(gcmd, run, bed, bed_goal, air_goal, ext)
        path = self._drift_open(gcmd, run, bed_goal, air_goal)
        gcmd.respond_info(
            "Probe drift measurement at X%.0f Y%.0f: nozzle %.0f C, then bed "
            "%.0f C and chamber %.0f C. %d touches and a probe reading at the "
            "same spot every %.0f C of toolhead board temperature, or every "
            "%.0f min. %.0f to %.0f min. THE BED MUST BE EMPTY. The console "
            "waits until it ends; Emergency Stop ends it early and keeps the "
            "data so far. Nothing in your settings changes."
            % (x, y, nozzle, bed_goal, air_goal, count, step, every / 60.,
               min_s / 60., max_s / 60.))
        self.watching = "the probe drift measurement"
        error = None
        why = "stopped by an error"
        try:
            why = self._drift_measure(run, pheaters, ext, bed, bed_goal,
                                      air_goal, min_s, max_s, step, every)
        except Exception as e:
            error = e
        # Heat off and the nozzle safe first; the report comes after.
        try:
            left = self._drift_end(run, (('nozzle', ext), ('bed', bed)))
        finally:
            self.watching = None
        self._drift_report(run, path, why, error, left)
        if error is not None:
            raise error
        if left:
            raise gcmd.error("Heat could not be turned off (%s): Klipper was "
                             "shut down" % (", ".join(left),))

    def _drift_measure(self, run, pheaters, ext, bed, bed_goal, air_goal,
                       min_s, max_s, step, every):
        """The measurement itself. Returns why it ended; raises on a
        fault."""
        gcmd = run['gcmd']
        # Until the nozzle is clean, a failure leaves Z in doubt: G28 sets
        # it, and CLEAN_NOZZLE touches and moves with no way to tell how far
        # it got (Astra, P2.9.0).
        run['setup'] = True
        self._run(["G28"])
        self._drift_event(run, "homed")
        self._run(["CLEAN_NOZZLE"])
        if not self._homed(self.reactor.monotonic()):
            raise gcmd.error("Not homed after the nozzle clean")
        run['setup'] = False
        self._drift_event(run, "nozzle cleaned (Sovol heats it to 200 C "
                               "for that)")
        self._drift_nozzle(run, pheaters, ext)
        # Reference: bed and chamber still off.
        self._drift_move(run, False)
        self._drift_touches(run, DRIFT_SETTLE_TOUCHES)
        self._drift_park(run)
        self._drift_pair(run)
        if not run['pairs']:
            raise gcmd.error("The first touches do not agree: clean the "
                             "nozzle tip and check the bed at X%.0f Y%.0f"
                             % run['nozzle_xy'])
        self._drift_event(run, "heat on")
        pheaters.set_temperature(bed, bed_goal, wait=False)
        run['bed'] = bed_goal
        if air_goal > 0.:
            self._run(["CHAMBER_SET S=%.3f" % (air_goal,)])
            got = self._drift_goal()
            if abs(got - air_goal) > 0.01:
                raise gcmd.error("Chamber heat %s" % (
                    "did not start" if got <= 0. else
                    "was held at %.0f C instead of %.0f C" % (got, air_goal)))
            run['air'] = air_goal
        start = self.reactor.monotonic()
        while True:
            now = self._drift_pause(run, "while heating")
            since = now - run['pair_end']
            if since < DRIFT_GAP:
                continue                # also before the last pair
            timeout = now - start >= max_s
            board = self._temp(self.toolhead_obj, now)
            if not (timeout or since >= every
                    or abs(board - run['pair_board']) >= step):
                continue
            if (run['touches'] + run['count'] * (DRIFT_RETRIES + 1)
                    > DRIFT_MAX_TOUCHES):
                return "touch limit, %d touches" % (run['touches'],)
            self._drift_pair(run)
            if timeout:
                return "time limit"
            if (self.reactor.monotonic() - start >= min_s
                    and self._drift_flat(run)):
                return "levelled off"

    def _drift_ready(self, gcmd, run, bed, bed_goal, air_goal, ext):
        """Refuse before anything heats, moves or opens a file."""
        now = self.reactor.monotonic()
        if self.printer.is_shutdown():
            raise gcmd.error("Klipper is shut down")
        state = (self.print_stats.get_status(now).get('state')
                 if self.print_stats is not None else None)
        if (state in PRINT_STATES or self.job is not None or self.start_active
                or self.watching is not None or self._paused()):
            raise gcmd.error("Not during a print, a paused print or a "
                             "calibration")
        if self._status('manual_probe', now).get('is_active'):
            raise gcmd.error("Finish the manual probe calibration first")
        if (not self._has_contact_probe()
                or not hasattr(self.probe, 'add_client')
                or not hasattr(self.probe, 'get_offsets')):
            raise gcmd.error("Needs an eddy probe with contact and data "
                             "stream")
        if not self._probe_is_calibrated(now):
            # G28 would then calibrate it first, with a made-up Z and a new
            # table (Astra, P2.9.0).
            raise gcmd.error("The eddy probe is not calibrated: home (G28) "
                             "and calibrate it first")
        for name, heater, goal in (('Bed', bed, bed_goal),
                                   ('Nozzle', ext, run['nozzle'])):
            top = getattr(heater, 'max_temp', None)
            if top is not None and goal > top:
                raise gcmd.error("%s %.0f C is above its limit of %.0f C in "
                                 "printer.cfg" % (name, goal, top))
        # An existing pre-heat is someone else's: leave it alone, and do not
        # measure on top of it. A warm machine with the heat off is fine.
        cs = (self.chamber.get_status(now) if self.chamber is not None
              else {})
        on = ["%s %.0f C" % (name, t) for name, t in (
            ('nozzle', ext.get_temp(now)[1]), ('bed', bed.get_temp(now)[1]),
            ('chamber', self._drift_goal()),
            ('chamber outlet', self._drift_outlet(now))) if t != 0.]
        if on:
            raise gcmd.error("Heat is already on (%s): turn it off first. A "
                             "warm printer is fine" % (", ".join(on),))
        ok, temp, problem = self._toolhead_valid(now)
        if not ok:
            raise gcmd.error("Toolhead board temperature: %s" % (problem,))
        off_at = self._toolhead_levels()[1]
        if temp >= off_at:
            raise gcmd.error("Toolhead board at %.1f C, heat refused from "
                             "%.0f C" % (temp, off_at))
        if air_goal > 0.:
            if self.chamber is None:
                raise gcmd.error("No chamber heater set up: use CHAMBER=0")
            top = cs.get('max_goal') or 0.
            if air_goal > top:
                raise gcmd.error("Chamber %.0f C is above max_goal (%.0f C)"
                                 % (air_goal, top))
            cap = cs.get('protect_cap')
            if cap is not None and air_goal > cap:
                raise gcmd.error("Toolhead protection still holds the chamber "
                                 "at %.0f C from the last print: clear that "
                                 "file first (SDCARD_RESET_FILE)" % (cap,))
            why = self._heat_refusal(now)
            if why:
                raise gcmd.error("Chamber heat refused: %s" % (why,))
        lx0, ly0, lx1, ly1 = self._limits()
        for px, py in (run['nozzle_xy'], run['coil_xy']):
            if not (lx0 <= px <= lx1 and ly0 <= py <= ly1):
                raise gcmd.error("X%.1f Y%.1f is outside the bed area "
                                 "X%.0f-%.0f Y%.0f-%.0f (the nozzle and the "
                                 "probe must both fit)"
                                 % (px, py, lx0, lx1, ly0, ly1))

    # A target that cannot be read is an error here, never "off": _status
    # returns an empty dict when a read fails (Astra, P2.9.1).
    def _drift_required(self, status, key, label):
        value = status.get(key)
        if type(value) not in (int, float) or not math.isfinite(value):
            raise self.printer.command_error("Cannot read the %s" % (label,))
        return value

    def _drift_goal(self):
        if self.chamber is None:
            return 0.
        now = self.reactor.monotonic()
        return self._drift_required(self._status('sv08max_chamber', now),
                                    'goal', 'chamber goal')

    def _drift_outlet(self, now):
        name = 'heater_generic chamber_outlet'
        if (self.chamber is None
                and self.printer.lookup_object(name, None) is None):
            return 0.
        return self._drift_required(self._status(name, now), 'target',
                                    'chamber outlet target')

    # --- file: the only product, so a failed write ends the run ---
    def _drift_open(self, gcmd, run, bed_goal, air_goal):
        path = os.path.join(self.log_dir(), time.strftime(
            "probe_drift_%Y%m%d_%H%M%S.csv"))
        now = self.reactor.monotonic()
        cal = getattr(self.eddy, 'calibration', None)
        table = ",".join("%.6f:%.3f" % (z, f) for z, f in zip(
            getattr(cal, 'cal_zpos', None) or [],
            getattr(cal, 'cal_freqs', None) or []))
        head = [
            "sv08max_print %s probe drift measurement" % (VERSION,),
            "start: toolhead board %.1f C, bed %.1f C, chamber %.1f C, "
            "nozzle %.1f C" % (
                self._temp(self.toolhead_obj, now),
                self._temp('heater_bed', now),
                self._temp('temperature_sensor chamber_air', now),
                self._temp('extruder', now)),
            "goals: bed %.1f C, chamber %.1f C, nozzle %.1f C"
            % (bed_goal, air_goal, run['nozzle']),
            "spot X%.2f Y%.2f; probe over it with the nozzle at X%.2f Y%.2f, "
            "toolhead Z%.3f" % (run['nozzle_xy'] + run['coil_xy']
                                + (self.soak_z,)),
            "true_um = gap change estimated from the touches = -(change of "
            "touch_z); false_um = the residual, probe_moved - true; all from "
            "pair 0, + is away from the bed",
            "read1 and read2 are the probe readings before and after the "
            "touches (time = middle of the reading); pair_probe_z, pair_freq "
            "and pair_board are interpolated to the accepted touches",
            "probe table (z:frequency) %s" % (table or "not available",)]
        try:
            run['fh'] = open(path, 'w')
            run['fh'].write("".join("# %s\n" % (h,) for h in head)
                            + ",".join(DRIFT_COLUMNS) + "\n")
            run['fh'].flush()
        except (OSError, IOError) as e:
            raise gcmd.error("Cannot write %s: %s" % (path, e))
        return path

    def _drift_row(self, run, now, seconds, state, values):
        ext = self._status('extruder', now)
        bed = self._status('heater_bed', now)
        hout = self._status('heater_generic chamber_outlet', now)
        fin = self._status('fan_generic chamber_in', now)
        fout = self._status('fan_generic chamber_out', now)
        nan = float('nan')
        row = {
            'clock': time.strftime("%H:%M:%S"),
            'seconds': "%.1f" % (seconds,), 'state': state,
            'board_c': self._temp(self.toolhead_obj, now),
            'nozzle_c': ext.get('temperature', nan),
            'nozzle_power': ext.get('power', nan),
            'hotend_fan_rpm': self._status(
                'heater_fan ' + self.hotend_fan, now).get('rpm') or 0.,
            'bed_target_c': bed.get('target', nan),
            'bed_c': bed.get('temperature', nan),
            'bed_power': bed.get('power', nan),
            'chamber_goal_c': self._status(
                'sv08max_chamber', now).get('goal', nan),
            'chamber_air_c': self._temp('temperature_sensor chamber_air', now),
            'outlet_target_c': hout.get('target', nan),
            'outlet_c': hout.get('temperature', nan),
            'outlet_power': hout.get('power', nan),
            'duct_fans_pct': (fin.get('speed') or 0.) * 100.,
            'fan_in_rpm': fin.get('rpm') or 0.,
            'fan_out_rpm': fout.get('rpm') or 0.,
            'mainboard_c': self._temp('temperature_sensor mcu_temp', now)}
        row.update(values)
        out = []
        for col in DRIFT_COLUMNS:
            v = row.get(col, '')
            if isinstance(v, float):
                v = '' if math.isnan(v) else "%.6g" % (v,)
            out.append(str(v).replace(',', ';').replace('\n', ' '))
        try:
            run['fh'].write(",".join(out) + "\n")
            run['fh'].flush()
        except (OSError, IOError, ValueError) as e:
            run['file_error'] = str(e)
            raise run['gcmd'].error("The data file could not be written (%s): "
                                    "measurement stopped" % (e,))

    def _drift_event(self, run, text):
        logging.info("sv08max_print: probe drift: %s", text)
        now = self.reactor.monotonic()
        self._drift_row(run, now, now - run['start'], 'event', {'event': text})

    def _drift_report(self, run, path, why, error, left):
        """Best effort: nothing here may hide the first error or undo the
        safe state."""
        gcmd = run['gcmd']
        lines = []
        try:
            if error is not None:
                logging.info("sv08max_print: probe drift stopped: %s", error)
            if left:
                logging.info("sv08max_print: probe drift: still on after the "
                             "run: %s", ", ".join(left))
            lines = self._drift_summary(run, why)
        except Exception:
            logging.exception("sv08max_print: probe drift summary")
        bad = run['file_error'] or (str(error) if error is not None else None)
        if left:
            reason = "heat-off check failed: " + ", ".join(left)
            bad = (bad + " / " if bad else "") + reason
        result = ("INCOMPLETE: %s" % (bad,) if bad
                  else "complete: %s" % (why,))
        try:
            if error is not None:
                self._drift_event(run, "stopped: %s" % (error,))
            self._drift_event(run, "end: " + why)
            for line in lines + ["result: " + result]:
                run['fh'].write("# %s\n" % (line.replace('\n', ' '),))
        except Exception:
            logging.exception("sv08max_print: probe drift file ending")
        try:
            run['fh'].close()
        except Exception:
            logging.exception("sv08max_print: probe drift file not closed")
        try:
            for line in lines:
                logging.info("sv08max_print: %s", line)
                gcmd.respond_info(line)
            gcmd.respond_info("File: %s (Mainsail: Machine, logs folder)%s. "
                              "No setting was changed."
                              % (os.path.basename(path),
                                 ", INCOMPLETE" if bad else ""))
        except Exception:
            logging.exception("sv08max_print: probe drift report")

    # --- checks and waiting ---
    def _drift_check(self, run, where, steady=True):
        """Anything changed from outside ends the measurement. steady: the
        nozzle has reached its temperature and must stay there."""
        gcmd = run['gcmd']
        if self.printer.is_shutdown():
            raise gcmd.error("Klipper shut down %s" % (where,))
        now = self.reactor.monotonic()
        if not self._homed(now):
            raise gcmd.error("The toolhead lost its home position %s"
                             % (where,))
        ok, temp, problem = self._toolhead_valid(now)
        if not ok:
            raise gcmd.error("Toolhead board temperature %s: %s"
                             % (where, problem))
        # Checked here too: with CHAMBER=0 there is no chamber goal for the
        # board protection to cancel (Astra, P2.9.0).
        off_at = self._toolhead_levels()[1]
        if temp >= off_at:
            raise gcmd.error("Toolhead board at %.1f C %s (heat-off level "
                             "%.0f C)" % (temp, where, off_at))
        ext = self._status('extruder', now)
        target = self._drift_required(ext, 'target', 'nozzle target')
        cur = ext.get('temperature', 0.)
        if (abs(target - run['nozzle']) > 0.01
                or (steady and not abs(cur - run['nozzle']) <= DRIFT_BAND)):
            raise gcmd.error("Nozzle at %.1f C, target %.0f C %s (wanted "
                             "%.0f C)" % (cur, target, where, run['nozzle']))
        if abs(self._drift_required(self._status('heater_bed', now), 'target',
                                    'bed target')
               - run['bed']) > 0.01:
            raise gcmd.error("The bed target changed %s" % (where,))
        goal = self._drift_goal()
        if abs(goal - run['air']) > 0.01:
            raise gcmd.error(
                "Chamber heat stopped %s" % (where,) if goal <= 0. else
                "The chamber goal changed from %.0f to %.0f C %s"
                % (run['air'], goal, where))

    def _drift_nozzle(self, run, pheaters, ext):
        """Nozzle target set once, then only checked: within 1 C for
        DRIFT_NOZZLE_HOLD before the first touch."""
        pheaters.set_temperature(ext, run['nozzle'], wait=False)
        start = now = self.reactor.monotonic()
        steady = None
        while True:
            self._drift_check(run, "while the nozzle heated", steady=False)
            cur = ext.get_temp(now)[0]
            if not abs(cur - run['nozzle']) <= 1.:
                steady = None
            elif steady is None:
                steady = now
            elif now - steady >= DRIFT_NOZZLE_HOLD:
                return
            if now - start > DRIFT_NOZZLE_WAIT:
                raise run['gcmd'].error(
                    "Nozzle did not settle at %.0f C within %.0f s"
                    % (run['nozzle'], DRIFT_NOZZLE_WAIT))
            self.toolhead.get_last_move_time()
            now = self.reactor.pause(now + 0.5)

    def _drift_pause(self, run, where):
        """Half a second: checks, toolhead clock, probe data. Only while
        the probe is parked over the spot."""
        now = self.reactor.pause(self.reactor.monotonic() + 0.5)
        self._drift_check(run, where)
        self.toolhead.get_last_move_time()
        self._drift_pump(run, now)
        if now - run['last_data'] >= SOAK_NO_DATA:
            raise run['gcmd'].error("No probe readings for %.0f s"
                                    % (SOAK_NO_DATA,))
        return now

    # --- moves: raw toolhead coordinates, so no mesh and no Z offset ---
    def _drift_move(self, run, coil):
        """The coil (True) or the nozzle (False) over the spot. Always up to
        DRIFT_CLEAR first and down to the end height last."""
        x, y = run['coil_xy'] if coil else run['nozzle_xy']
        if self.toolhead.get_position()[2] < DRIFT_CLEAR:
            self.toolhead.manual_move([None, None, DRIFT_CLEAR], 5.)
        self.toolhead.manual_move([x, y], 100.)
        self.toolhead.manual_move(
            [None, None, self.soak_z if coil else DRIFT_CLEAR], 5.)
        self.toolhead.wait_moves()

    def _drift_park(self, run):
        """Coil over the spot at the soak height, with a fresh data client:
        like the heat soak, the probe streams only while parked, never
        during a touch."""
        self._drift_move(run, True)
        run['gen'] += 1
        gen = run['gen']
        buf = run['buf'] = []
        run['recent'] = []
        run['sec'] = run['last_st'] = None
        run['from'] = self.toolhead.get_last_move_time() + DRIFT_WAIT
        run['last_data'] = self.reactor.monotonic()

        def on_batch(msg):
            if run['gen'] != gen:
                return False            # Klipper then drops this client
            data = msg.get('data') if msg else None
            if data:
                buf.extend(data)
            return True
        self.probe.add_client(on_batch)

    def _drift_pump(self, run, now):
        """Probe samples to one row per second. Only samples that can be a
        reading count: a new, finite time, a finite frequency above 0 and a
        finite height in range (Astra, P2.9.0)."""
        samples = run['buf'][:]
        del run['buf'][:]
        board = self._temp(self.toolhead_obj, now)
        for samp in samples:
            st, freq, z = samp[0], samp[1], samp[2]
            if not (math.isfinite(st) and math.isfinite(freq)
                    and math.isfinite(z) and freq > 0.
                    and abs(z) < EDDY_OUT_OF_RANGE and st >= run['from']
                    and (run['last_st'] is None or st > run['last_st'])):
                continue
            run['last_st'] = st
            run['last_data'] = now
            if run['base'] is None:     # sample time to seconds in the file
                run['base'] = st - (now - run['start'])
            run['recent'].append((st, freq, z, board))
            sec = int(st - run['base'])
            acc = run['sec']
            if acc is None or acc[0] != sec:
                if acc is not None and len(acc[1]) >= 10:
                    f_mean, f_sd = self._mean_sd([p[0] for p in acc[1]])
                    z_mean, z_sd = self._mean_sd([p[1] for p in acc[1]])
                    self._drift_row(run, now, acc[0] + 0.5, 'parked', {
                        'freq_hz': "%.3f" % (f_mean,),
                        'freq_sd_hz': "%.3f" % (f_sd,),
                        'probe_z_mm': "%.6f" % (z_mean,),
                        'probe_z_sd_um': "%.2f" % (z_sd * 1000.,),
                        'samples': len(acc[1])})
                acc = run['sec'] = [sec, []]
            acc[1].append((freq, z))
        while (run['recent'] and run['recent'][0][0]
                < run['recent'][-1][0] - 2. * DRIFT_READ):
            run['recent'].pop(0)

    @staticmethod
    def _mean_sd(vals):
        n = float(len(vals))
        m = sum(vals) / n
        return m, math.sqrt(sum((v - m) ** 2 for v in vals) / n)

    def _drift_read(self, run):
        """The last DRIFT_READ seconds of probe data, once they are fresh,
        long enough, dense enough and without a hole; a time limit applies
        even while odd samples keep arriving (Astra, P2.9.0)."""
        end = self.reactor.monotonic() + DRIFT_READ_LIMIT
        while True:
            now = self.reactor.monotonic()
            pts = run['recent']
            if pts and now - run['last_data'] <= 1.:
                pts = [p for p in pts if p[0] >= pts[-1][0] - DRIFT_READ]
                gap = max([b[0] - a[0] for a, b in zip(pts, pts[1:])] or [99.])
                if (pts[-1][0] - pts[0][0] >= DRIFT_READ_SPAN
                        and len(pts) >= DRIFT_READ_SAMPLES
                        and gap <= DRIFT_READ_GAP):
                    f_mean, f_sd = self._mean_sd([p[1] for p in pts])
                    z_mean, z_sd = self._mean_sd([p[2] for p in pts])
                    return {'s': (pts[0][0] + pts[-1][0]) / 2. - run['base'],
                            'n': len(pts), 'freq': f_mean, 'freq_sd': f_sd,
                            'z': z_mean, 'z_sd': z_sd,
                            'board': self._mean_sd([p[3] for p in pts])[0]}
            if now >= end:
                raise run['gcmd'].error(
                    "No complete %.0f s probe reading within %.0f s (data "
                    "missing or patchy)" % (DRIFT_READ, DRIFT_READ_LIMIT))
            self._drift_pause(run, "during a probe reading")

    # --- touches and pairs ---
    def _drift_touches(self, run, count):
        """Nozzle touches at the spot. run['touching'] tells _drift_end that
        the touch itself (or the lift after it) failed, not one of the
        checks."""
        def before():
            run['touching'] = False
            self._drift_check(run, "before a touch")
            run['touching'] = True
            run['touches'] += 1
        zs = self._touch_values(run['gcmd'], count, before)
        run['touching'] = False
        return zs

    def _drift_pair(self, run):
        """Probe reading, touches, probe reading. The two readings (and the
        board temperature with them) are interpolated to the time of the
        accepted touches, so steady drift meanwhile cancels, also when a set
        was redone."""
        gcmd = run['gcmd']
        a = self._drift_read(run)
        run['gen'] += 1                 # data client off during the touches
        self._drift_move(run, False)
        med = spread = t0 = t1 = None
        for attempt in range(1, DRIFT_RETRIES + 2):
            t0 = self.reactor.monotonic() - run['start']
            zs = self._drift_touches(run, run['count'])
            t1 = self.reactor.monotonic() - run['start']
            spread = max(zs) - min(zs)
            logging.info("sv08max_print: probe drift touches, try %d: %s",
                         attempt, " ".join("%.4f" % z for z in zs))
            if spread <= DRIFT_SPREAD + EPS:
                med = _median(zs)
                break
        self._drift_park(run)
        b = self._drift_read(run)
        now = self.reactor.monotonic()
        mid = (t0 + t1) / 2.
        w = min(1., max(0., (mid - a['s']) / max(b['s'] - a['s'], EPS)))
        freq, z, board = [a[k] + w * (b[k] - a[k])
                          for k in ('freq', 'z', 'board')]
        run['pair_end'], run['pair_board'] = now, board
        n = len(run['pairs'])
        row = {'pair': n, 'pair_seconds': "%.1f" % (mid,),
               'pair_board_c': "%.2f" % (board,),
               'touch_spread_mm': "%.6f" % (spread,), 'touch_tries': attempt,
               'touch_start_s': "%.1f" % (t0,), 'touch_end_s': "%.1f" % (t1,),
               'touches_total': run['touches'],
               'pair_freq_hz': "%.3f" % (freq,),
               'pair_probe_z_mm': "%.6f" % (z,)}
        for name, rd in (('read1', a), ('read2', b)):
            row.update({name + '_s': "%.1f" % (rd['s'],), name + '_n': rd['n'],
                        name + '_freq_hz': "%.3f" % (rd['freq'],),
                        name + '_freq_sd_hz': "%.3f" % (rd['freq_sd'],),
                        name + '_z_mm': "%.6f" % (rd['z'],),
                        name + '_z_sd_um': "%.2f" % (rd['z_sd'] * 1000.,),
                        name + '_board_c': "%.2f" % (rd['board'],)})
        if med is None:
            run['bad'] += 1
            row['pair'] = ''
            row['event'] = "touches did not agree"
            self._drift_row(run, now, now - run['start'], 'pair', row)
            gcmd.respond_info(
                "%.0f min: %d touch sets spread over %.3f mm (last %.4f): "
                "reading skipped" % (mid / 60., attempt, DRIFT_SPREAD,
                                     spread))
            if run['bad'] >= DRIFT_BAD_PAIRS:
                raise gcmd.error("Touches did not agree %d times in a row: "
                                 "check the nozzle tip for plastic"
                                 % (run['bad'],))
            return
        run['bad'] = 0
        first = run['pairs'][0] if run['pairs'] else None
        moved = (z - first['z']) * 1000. if first else 0.
        true = -(med - first['touch']) * 1000. if first else 0.
        run['pairs'].append({'touch': med, 'z': z, 'board': board,
                             'moved': moved, 'true': true,
                             'false': moved - true})
        row.update({'touch_z_mm': "%.6f" % (med,),
                    'probe_moved_um': "%.1f" % (moved,),
                    'true_um': "%.1f" % (true,),
                    'false_um': "%.1f" % (moved - true,)})
        self._drift_row(run, now, now - run['start'], 'pair', row)
        gcmd.respond_info(
            "%.0f min, board %.1f C: %s" % (
                mid / 60., board, "starting point (touch %.4f, probe %.4f)"
                % (med, z) if first is None else
                "probe says %+.0f um = true %+.0f, false %+.0f"
                % (moved, true, moved - true)))

    def _drift_flat(self, run):
        """Everything at temperature, and the last few pairs agree."""
        now = self.reactor.monotonic()
        last = run['pairs'][-DRIFT_FLAT_PAIRS:]
        if len(run['pairs']) <= DRIFT_FLAT_PAIRS or run['bad']:
            return False
        if self._temp('heater_bed', now) < run['bed'] - 2.:
            return False
        if run['air'] > 0. and not (self._temp(
                'temperature_sensor chamber_air', now) >= run['air'] - 2.):
            return False
        touch = [p['touch'] for p in last]
        board = [p['board'] for p in last]
        return (max(touch) - min(touch) <= DRIFT_FLAT_MM + EPS
                and max(board) - min(board) <= DRIFT_FLAT_C + EPS)

    # --- every way out ---
    def _drift_end(self, run, heaters):
        """Data client off, parking blocked if Z is in doubt, heat off and
        read back, nozzle up. Returns what could not be turned off; Klipper
        is then shut down and nothing moves (Astra, P2.9.0)."""
        run['gen'] += 1
        doubt = run['setup'] or run['touching']
        if doubt:
            self.park_blocked = True    # before anything else can fail
        if self.printer.is_shutdown():
            return []
        left = self._drift_heat_off(heaters)
        if left:
            self.printer.invoke_shutdown(
                "Heat could not be turned off after the probe drift "
                "measurement: %s" % (", ".join(left),))
            return left
        try:
            z = self.toolhead.get_position()[2]
            homed = self._homed(self.reactor.monotonic())
            if run['touching'] and not run['setup']:
                # The nozzle may be pressed on the bed: a short lift from
                # where it is, only while that position makes sense.
                if homed and self._z_in_travel():
                    self.toolhead.manual_move([None, None, z + DRIFT_LIFT], 5.)
                    self.toolhead.wait_moves()
            elif not doubt and homed and z < DRIFT_LIFT:
                self.toolhead.manual_move([None, None, DRIFT_LIFT], 5.)
                self.toolhead.wait_moves()
        except Exception:
            logging.exception("sv08max_print: nozzle not lifted")
            doubt = True
        finally:
            if doubt:
                self.park_blocked = True
                self._invalidate_z()
        if doubt:
            run['gcmd'].respond_raw(
                "!! The nozzle height is no longer trusted: home (G28) before "
                "moving the toolhead. If SAVE CONFIG lights up now, do not "
                "press it. Let the printer cool down until the duct fans have "
                "stopped, then restart Klipper instead.")
        return []

    def _drift_heat_off(self, heaters):
        """Every heater off on its own, then read back."""
        for name, heater in heaters:
            try:
                heater.set_temp(0.)
            except Exception:
                logging.exception("sv08max_print: %s not turned off", name)
        if self.chamber is not None:
            self._try_run(["CHAMBER_SET S=0 QUIET=1"])
        now = self.reactor.monotonic()
        left = []
        for name, read in ([(n, lambda h=h: h.get_temp(now)[1])
                            for n, h in heaters]
                           + [('chamber', self._drift_goal),
                              ('chamber outlet',
                               lambda: self._drift_outlet(now))]):
            try:
                target = read()
                if target != 0.:
                    left.append("%s still at %.0f C" % (name, target))
            except Exception:
                logging.exception("sv08max_print: %s target not read", name)
                left.append("%s unknown" % (name,))
        return left

    def _drift_summary(self, run, why):
        pairs = run['pairs']
        if len(pairs) < 2:
            return ["Probe drift measurement (%s): no result." % (why,)]
        last = pairs[-1]
        boards = [p['board'] for p in pairs]
        lines = ["Probe drift measurement (%s): %d readings, %d touches in "
                 "%.0f min, toolhead board %.1f to %.1f C."
                 % (why, len(pairs), run['touches'],
                    (self.reactor.monotonic() - run['start']) / 60.,
                    min(boards), max(boards)),
                 "From start to end the probe says %+.0f um = true %+.0f um, "
                 "false %+.0f um." % (last['moved'], last['true'],
                                      last['false'])]
        if len(pairs) < 4 or max(boards) - min(boards) < DRIFT_FIT_SPAN:
            lines.append("Board range too small to match false movement to "
                         "temperature.")
            return lines
        pts = [(p['board'], p['false']) for p in pairs]
        k = _slope(pts)
        mx = sum(p[0] for p in pts) / len(pts)
        my = sum(p[1] for p in pts) / len(pts)
        miss = [y - (my + k * (x - mx)) for x, y in pts]
        total = sum((y - my) ** 2 for x, y in pts)
        r2 = 1. - sum(m * m for m in miss) / total if total > 0. else 0.
        lines.append("False movement is %.1f um per C of board temperature "
                     "(R2 %.3f, largest miss %.0f um)."
                     % (k, r2, max(abs(m) for m in miss)))
        return lines

    # ------------------------------------------------------------------
    # Toolhead board sensor check (report only)
    # ------------------------------------------------------------------
    def cmd_TOOLHEAD_SENSOR_CALIBRATE(self, gcmd):
        now = self.reactor.monotonic()
        obj = self.printer.lookup_object(self.toolhead_obj, None)
        if obj is None:
            raise gcmd.error("No [%s] in the config" % (self.toolhead_obj,))
        reported = obj.get_temp(now)[0]
        ref = gcmd.get_float('REFERENCE', None)
        if ref is None:
            ref = self._temp('temperature_sensor chamber_air', now)
            if math.isnan(ref):
                raise gcmd.error("Give REFERENCE=<room temperature C>")
        hotend = self._temp('extruder', now)
        if not math.isnan(hotend) and hotend - ref > 3.:
            gcmd.respond_raw(
                "!! The hotend reads %.1f C, %.1f C above the reference: the "
                "printer is not cold. Use this only within a minute or two of "
                "powering on after 3+ hours off." % (hotend, hotend - ref))
        gcmd.respond_info(
            "%s reads %.1f C against a reference of %.1f C (%+.1f C).\n"
            "Report only: nothing was changed. A powered chip runs warmer "
            "than the air around it, so this difference is not a "
            "calibration, and a calibration would also move Klipper's "
            "shutdown limit. Keep this output for review."
            % (self.toolhead_sensor, reported, ref, reported - ref))
        self.log.mark("toolhead sensor %.1f C vs reference %.1f C"
                      % (reported, ref))

    # ------------------------------------------------------------------
    # Pressure advance tower (INITIALIZE_PA_TUNING in SV08Max_Macros.cfg)
    # ------------------------------------------------------------------
    # Klipper's TUNING_TOWER sets the value on the first extruding move at
    # each new height, so a tower started before the first layer applies
    # from the first layer's first line, after the slicer's own PA command.
    # The tower runs SET_PRESSURE_ADVANCE through _SVMAX_PA_STEP so the PA
    # in effect before the tower is known and put back when the print ends,
    # is cancelled or fails, and any tower left running is ended before the
    # next print (Astra, P2.8 design review: a cancel near the bed must not
    # leave a tower armed for the next print).
    def _layer_info(self, now):
        """(total_layer, current_layer) from print_stats, None-safe."""
        info = (self._status('print_stats', now).get('info') or {})
        total, cur = info.get('total_layer'), info.get('current_layer')
        try:
            total = int(total) if total is not None else None
        except (TypeError, ValueError):
            total = None
        try:
            cur = int(cur) if cur is not None else None
        except (TypeError, ValueError):
            cur = None
        return total, cur

    def _tower(self):
        return self.printer.lookup_object('tuning_tower', None)

    def _current_pa(self, now):
        try:
            return float(self._status('extruder', now)['pressure_advance'])
        except (KeyError, TypeError, ValueError):
            return None

    def cmd_svmax_pa_tower(self, gcmd):
        """_SVMAX_PA_TOWER START= FACTOR=: INITIALIZE_PA_TUNING. Never an
        error (it may run from a print file): refusals are messages."""
        start = gcmd.get_float('START', 0., minval=0., maxval=1.)
        factor = gcmd.get_float('FACTOR', 0.001, above=0., maxval=0.1)
        now = self.reactor.monotonic()
        state = (self.print_stats.get_status(now).get('state')
                 if self.print_stats is not None else None)
        def say(msg):
            gcmd.respond_info("PA tower: " + msg)
        if self.pa_active or self.pa_req is not None:
            say("already set up for this print.")
            return
        if state == 'paused' or self._paused():
            say("not while paused. Resume first, then click it again before "
                "the second layer ends.")
            return
        if state != 'printing':
            say("start a print first. Then click this any time, even during "
                "the warm-up: the tower starts at the first layer.")
            return
        if self.job is None or self.start_active or self.phase != 'printing':
            self.pa_req = {'start': start, 'factor': factor}
            say("set. It starts at the first layer: PA = %.4f + %.4f x height "
                "in mm." % (start, factor))
            self.log.mark("PA tower requested %.4f + %.4f/mm"
                          % (start, factor))
            return
        total, cur = self._layer_info(now)
        printed = self._printed(now)
        if total is not None and cur is not None and cur > PA_LAST_LAYER:
            say("too late: the print is on layer %d. It has to start by the "
                "second layer. Start the print again to make a tower."
                % (cur + 1,))
            return
        if total is None and printed:
            say("too late: the first layer has started and this file has no "
                "layer numbers (SET_PRINT_STATS_INFO), so the layer cannot be "
                "checked. Click it during the warm-up next time.")
            return
        if not cur and printed and self.toolhead.get_position()[2] > PA_FIRST_Z:
            # Layer 0 means the first layer, but also a file that sends only
            # TOTAL_LAYER. Trust it only while the nozzle is still low.
            say("the file reports no layer progress yet and the nozzle is at "
                "Z%.1f, so the first layer cannot be confirmed. If it is still "
                "on the first layer (a travel move), click again; otherwise "
                "start the print again." % (self.toolhead.get_position()[2],))
            return
        self._pa_start(gcmd, start, factor)

    def _printed(self, now):
        """True once filament has gone out after the prime."""
        if self.prime_e is None:
            return False
        return self.toolhead.get_position()[3] - self.prime_e > PA_PRINTED_E

    def _pa_start(self, gcmd, start, factor):
        tower = self._tower()
        if tower is None:
            gcmd.respond_info("PA tower: Klipper's tuning_tower is not "
                              "loaded; no tower.")
            return
        if tower.is_active():
            tower.end_test()
        self.pa_before = None
        self._run(["TUNING_TOWER COMMAND=_SVMAX_PA_STEP PARAMETER=ADVANCE "
                   "START=%.6f FACTOR=%.6f" % (start, factor)])
        self.pa_active = True
        gcmd.respond_info(
            "PA tower started: PA = %.4f + %.4f x height in mm, from %s. It "
            "ends with the print, and the PA from before the tower is put "
            "back." % (start, factor, "the next lines printed (lines already "
                       "down keep the old PA)" if self._printed(
                           self.reactor.monotonic())
                       else "the first line of the first layer"))
        self.log.mark("PA tower started %.4f + %.4f/mm" % (start, factor))

    def cmd_svmax_pa_step(self, gcmd):
        """_SVMAX_PA_STEP ADVANCE=: one tower step (called by TUNING_TOWER)."""
        value = gcmd.get_float('ADVANCE', minval=0.)
        if self.pa_active and self.pa_before is None:
            self.pa_before = self._current_pa(self.reactor.monotonic())
        self._run(["SET_PRESSURE_ADVANCE ADVANCE=%.6f" % (value,)])
        self.log.mark("PA %.4f" % (value,))

    def _pa_stop(self, gcmd, why):
        """End the tower this module started (and any tower still running),
        put the PA from before it back. gcmd None = from the timer: the
        transform is restored now, the PA at the next print start.
        Never raises: END_PRINT and CANCEL_PRINT call this before they turn
        the heaters off, so a failure here is reported and the rest goes on
        (Astra, P2.8.0). A PA that could not be put back is retried at the
        next print start; if the tower itself cannot be detached, lifts and
        parking are blocked until it is."""
        self.pa_req = None
        tower = self._tower()
        ended = False
        try:
            if tower is not None and tower.is_active():
                tower.end_test()
                ended = True
            self.pa_stuck = False
        except Exception as e:
            self.pa_stuck = True
            logging.exception("sv08max_print: tuning tower not detached")
            self._report("!! PA tower could not be ended (%s). No lift or "
                         "park. Turn the heaters off, let the printer cool "
                         "down until the duct fans have stopped, then "
                         "FIRMWARE_RESTART, before the next print." % (e,),
                         "PA tower not detached: %s" % (e,))
        before, was = self.pa_before, self.pa_active
        self.pa_active = False
        self.pa_before = None
        if not (ended or was):
            return
        if before is not None:
            self.pa_restore = before
            if gcmd is not None:
                try:
                    self._run(["SET_PRESSURE_ADVANCE ADVANCE=%.6f" % (before,)])
                    self.pa_restore = None
                except Exception as e:
                    logging.exception("sv08max_print: PA not put back")
                    self._report("!! PA %.4f could not be put back (%s). It "
                                 "is tried again at the next print start."
                                 % (before, e), "PA not put back: %s" % (e,))
                    return
        if self.pa_stuck:
            return                              # said above: it has not ended
        self._report(mark="PA tower ended (%s)%s" % (
            why, (", PA %.4f put back" % before) if before is not None else ""))
        if gcmd is not None:
            try:
                gcmd.respond_info("PA tower ended (%s)%s." % (
                    why, (": PA %.4f put back" % before)
                    if before is not None else ""))
            except Exception:                   # heaters go off after this
                logging.exception("sv08max_print: end of tower not reported")

    def _pa_leftover(self, gcmd):
        """Before a new print: no tower may still be running, and a PA left
        by a tower that ended without END_PRINT is put back."""
        tower = self._tower()
        if tower is not None and tower.is_active():
            try:
                tower.end_test()
            except Exception as e:
                self.pa_stuck = True
                raise gcmd.error("A tuning tower could not be ended (%s). Turn "
                                 "the heaters off, let the printer cool down "
                                 "until the duct fans have stopped, then "
                                 "FIRMWARE_RESTART" % (e,))
            gcmd.respond_info("A tuning tower from an earlier print was still "
                              "running: ended.")
            self.log.mark("leftover tuning tower ended")
        self.pa_active = self.pa_stuck = False
        if self.pa_restore is not None:
            self._run(["SET_PRESSURE_ADVANCE ADVANCE=%.6f" % (self.pa_restore,)])
            self.pa_restore = None
        self.pa_before = None

    # ------------------------------------------------------------------
    # Belt and input shaper graphs (GENERATE_BELT_TENSION_GRAPH,
    # GENERATE_SHAPER_GRAPHS in SV08Max_Macros.cfg). Optional utilities.
    # ------------------------------------------------------------------
    def _graph_ready(self, gcmd, script):
        """Refuse unless the printer is idle, homed, not heating, the
        chamber duct fans are off, the accelerometer answers and Klipper's
        script is there (Astra, P2.8 design review)."""
        now = self.reactor.monotonic()
        if self.printer.is_shutdown():
            raise gcmd.error("Klipper is shut down")
        state = (self.print_stats.get_status(now).get('state')
                 if self.print_stats is not None else None)
        if (state in PRINT_STATES or self.job is not None or self.start_active
                or self.watching is not None or self._paused()):
            raise gcmd.error("Not during a print, a paused print or a "
                             "calibration")
        if not self._homed(now):
            raise gcmd.error("Home first (G28)")
        if self._status('manual_probe', now).get('is_active'):
            raise gcmd.error("Finish the manual probe calibration first")
        # Cold nozzle: the graph holds the G-code queue, so Sovol's hotend
        # fan check cannot run meanwhile (Astra, P2.8.0).
        ext = self._status('extruder', now)
        if ((ext.get('target') or 0.) > 0.
                or not ext.get('temperature', 999.) <= GRAPH_NOZZLE_MAX):
            raise gcmd.error("The nozzle must be off and below %.0f C (now "
                             "%.0f C, target %.0f C)" % (
                                 GRAPH_NOZZLE_MAX, ext.get('temperature', 0.),
                                 ext.get('target') or 0.))
        for name in ('heater_bed',):
            st = self._status(name, now)
            target = st.get('target', 0.) or 0.
            if target > 0. and abs(st.get('temperature', 0.) - target) > 3.:
                raise gcmd.error("%s is still heating (%.0f/%.0f C): wait for "
                                 "it, or turn it off" % (
                                     name, st.get('temperature', 0.), target))
        if self.chamber is not None:
            cs = self.chamber.get_status(now)
            if (cs.get('goal', 0.) > 0. or cs.get('fans_on')
                    or cs.get('tuning')):
                raise gcmd.error("Chamber heat or its duct fans are on: they "
                                 "shake the printer. Wait until the duct fans "
                                 "stop after cooldown")
        if self.printer.lookup_object('resonance_tester', None) is None:
            raise gcmd.error("No [resonance_tester] in the config")
        path = os.path.join(self._klipper_scripts(), script)
        if not os.path.isfile(path):
            raise gcmd.error("Klipper's %s was not found at %s" % (script,
                                                                    path))
        if not os.path.isfile(self.graph_python):
            raise gcmd.error("graph_python %s not found" % (self.graph_python,))
        try:
            self._run(["ACCELEROMETER_QUERY"])
        except Exception as e:
            raise gcmd.error("The accelerometer did not answer: %s" % (e,))
        return path

    def _klipper_scripts(self):
        here = os.path.dirname(os.path.abspath(__file__))
        return os.path.normpath(os.path.join(here, '..', '..', 'scripts'))

    def _graph_dir(self):
        cfg = self.printer.get_start_args().get('config_file')
        folder = os.path.join(os.path.dirname(os.path.abspath(cfg))
                              if cfg else '/tmp', 'input_shaper')
        os.makedirs(folder, exist_ok=True)
        return folder

    def _graph_raw(self, gcmd, name):
        """The one raw data file TEST_RESONANCES wrote for this unique run
        name, once it has stopped growing. Klipper writes it from a
        background process after the command returns."""
        start = now = self.reactor.monotonic()
        last, still = None, 0.
        while True:
            found = glob.glob(os.path.join(GRAPH_TMP,
                                           'raw_data_*_%s.csv' % (name,)))
            if len(found) > 1:
                raise gcmd.error("More than one raw data file for %s" % (name,))
            if found:
                base = os.path.basename(found[0])
                if not GRAPH_RAW_RE.match(base):
                    raise gcmd.error("Unexpected raw data file name %s"
                                     % (base,))
                try:
                    size = os.path.getsize(found[0])
                except OSError:
                    size = None
                if size is not None and size > 100 and size == last:
                    still += 0.5
                    if still >= 2.:
                        return found[0]
                else:
                    still = 0.
                last = size
            if now - start > GRAPH_FILE_WAIT:
                raise gcmd.error("Raw data for %s not written within %.0f s"
                                 % (name, GRAPH_FILE_WAIT))
            now = self.reactor.pause(now + 0.5)

    def _graph_compare(self, gcmd, path):
        """Arguments that make this printer's graph_accelerometer.py draw
        two files as two curves. Klipper 0.12 and 0.13 average them unless
        given -c; newer Klipper always compares and has no -c. Asked from
        the installed script before anything moves; a script that can do
        neither is refused (Astra, P2.8.0)."""
        log = os.path.join(self._graph_dir(), 'belt_tension_help.txt')
        rc, text = self._graph_run(gcmd, path, ['--help'], log,
                                   GRAPH_HELP_WAIT)
        self._graph_clean([log])
        if rc != 0:
            raise gcmd.error("%s --help failed (exit %d): %s" % (
                os.path.basename(path), rc,
                " | ".join(text.strip().splitlines()[-3:])))
        if re.search(r'^\s*-c\b.*--compare', text, re.M):
            return ['-c']
        try:
            with open(path) as fh:
                if 'get_datasets()' in fh.read():
                    return []
        except (OSError, UnicodeDecodeError):
            pass
        raise gcmd.error("This printer's %s cannot draw two belts as separate "
                         "curves; belt graph not supported here"
                         % (os.path.basename(path),))

    def _graph_run(self, gcmd, path, args, log, limit):
        """(exit code, output) of one of Klipper's scripts, run with
        graph_python: arguments as a list (no shell), output to a file, a
        time limit."""
        with open(log, 'w') as fh:
            env = dict(os.environ, MPLBACKEND='Agg')
            proc = subprocess.Popen([self.graph_python, path] + list(args),
                                    stdout=fh, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, env=env,
                                    cwd=GRAPH_TMP, close_fds=True)
            start = now = self.reactor.monotonic()
            while proc.poll() is None:
                if now - start > limit:
                    proc.kill()
                    proc.wait()
                    raise gcmd.error("%s took more than %.0f s: stopped"
                                     % (os.path.basename(path), limit))
                now = self.reactor.pause(now + 0.5)
        try:
            with open(log) as fh:
                text = fh.read()
        except OSError:
            text = ''
        return proc.returncode, text

    def _graph_script(self, gcmd, path, args, out_png):
        """Draw one graph; the PNG must exist afterwards."""
        log = out_png[:-4] + '.txt'
        rc, text = self._graph_run(gcmd, path, args, log, GRAPH_SCRIPT_WAIT)
        if rc != 0:
            raise gcmd.error("%s failed (exit %d): %s" % (
                os.path.basename(path), rc,
                " | ".join(text.strip().splitlines()[-3:])))
        if not (os.path.isfile(out_png) and os.path.getsize(out_png) > 0):
            raise gcmd.error("%s made no graph" % (os.path.basename(path),))
        try:
            os.remove(log)
        except OSError:
            pass
        return text

    def _graph_clean(self, files):
        for f in files:
            try:
                os.remove(f)
            except OSError:
                pass

    def cmd_svmax_belt_graph(self, gcmd):
        """_SVMAX_BELT_GRAPH: GENERATE_BELT_TENSION_GRAPH (RatOS). Shakes
        the toolhead along each belt's diagonal and plots both on one
        graph: matching peaks mean matched belts. It compares the two
        belts; it does not measure tension."""
        script = self._graph_ready(gcmd, 'graph_accelerometer.py')
        compare = self._graph_compare(gcmd, script)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        runs = (('1,1', 'svmax_%s_belt_a' % stamp),
                ('1,-1', 'svmax_%s_belt_b' % stamp))
        files = []
        try:
            for axis, name in runs:
                gcmd.respond_info("Belt graph: shaking along AXIS=%s" % (axis,))
                self._run(["TEST_RESONANCES AXIS=%s OUTPUT=raw_data NAME=%s"
                           % (axis, name)])
            for axis, name in runs:
                files.append(self._graph_raw(gcmd, name))
            png = os.path.join(self._graph_dir(),
                               'belt_tension_%s.png' % (stamp,))
            gcmd.respond_info("Belt graph: drawing (up to a minute)")
            self._graph_script(gcmd, script, compare + files + ['-o', png],
                               png)
        finally:
            self._graph_clean(files)
        gcmd.respond_info(
            "Belt graph saved: input_shaper/%s (Mainsail: Machine, config "
            "folder). belt_a = AXIS 1,1, belt_b = AXIS 1,-1. Matching peak "
            "frequencies and shapes mean matched belts; it compares the "
            "belts, it does not measure tension." % (os.path.basename(png),))

    def cmd_svmax_shaper_graphs(self, gcmd):
        """_SVMAX_SHAPER_GRAPHS: GENERATE_SHAPER_GRAPHS (RatOS). X and Y
        resonance tests, Klipper's calibrate_shaper.py graph for each, and
        its recommendation. Nothing is changed: set [input_shaper] by hand."""
        script = self._graph_ready(gcmd, 'calibrate_shaper.py')
        stamp = time.strftime("%Y%m%d_%H%M%S")
        files, saved, advice = [], [], []
        try:
            for axis in ('x', 'y'):
                name = 'svmax_%s_%s' % (stamp, axis)
                gcmd.respond_info("Shaper graphs: testing %s" % (axis.upper(),))
                self._run(["TEST_RESONANCES AXIS=%s OUTPUT=raw_data NAME=%s"
                           % (axis.upper(), name)])
                files.append(self._graph_raw(gcmd, name))
                png = os.path.join(self._graph_dir(),
                                   'shaper_%s_%s.png' % (axis, stamp))
                gcmd.respond_info("Shaper graphs: drawing %s" % (axis.upper(),))
                text = self._graph_script(gcmd, script, [files[-1], '-o', png],
                                          png)
                saved.append(os.path.basename(png))
                rec = [l.strip() for l in text.splitlines()
                       if 'ecommended' in l]
                advice.append("%s: %s" % (axis.upper(), rec[-1] if rec
                                          else "(no recommendation printed)"))
        finally:
            self._graph_clean(files)
        gcmd.respond_info(
            "Shaper graphs saved: input_shaper/%s (Mainsail: Machine, config "
            "folder).\n%s\nNothing was changed: to use a recommendation, set "
            "it in [input_shaper] in printer.cfg yourself."
            % (", input_shaper/".join(saved), "\n".join(advice)))

    # ------------------------------------------------------------------
    # Prime blob
    # ------------------------------------------------------------------
    def cmd_PRIME_BLOB(self, gcmd):
        """By hand, with the bed empty: at the usual spot or at X= Y=. Same
        path and same height readings as in a print."""
        if self.job is not None or self._printing(self.reactor.monotonic()):
            # It goes down to 5 mm: a paused print's part may be in the way
            raise gcmd.error("PRIME_BLOB: not during a print")
        x = gcmd.get_float('X', None)
        y = gcmd.get_float('Y', None)
        if x is None and y is None and self.prime_mode == 'off':
            gcmd.respond_info("Prime off (prime: off)")
            return
        x = self.prime_x if x is None else x
        y = self.prime_y if y is None else y
        plan = self._prime_path(x, y)
        if not isinstance(plan, dict):
            raise gcmd.error("PRIME_BLOB: " + plan)
        ext = self.printer.lookup_object('heaters').lookup_heater('extruder')
        if ext.get_temp(self.reactor.monotonic())[0] < 180.:
            raise gcmd.error("Hotend too cold to prime")
        if not self._homed(self.reactor.monotonic()):
            raise gcmd.error("PRIME_BLOB: home first (G28)")
        why = self._prime_heights(plan)
        if why is not None:
            raise gcmd.error("PRIME_BLOB: " + why)
        self._run(self._prime_gcode(plan))
        gcmd.respond_info("Prime blob at X%.0f Y%.0f. Take it off the sheet "
                          "before the next print" % (x, y))
        self.log.mark("prime at X%.0f Y%.0f" % (x, y))

    def _prime_gcode(self, plan):
        """RatOS's blob: 28 mm of filament at Z0.5, 5 mm more while lifting
        to Z5 with the part fan on. Then straight up, across with the whole
        head above the blob, down where the head is past it, and a wipe line
        on the points the probe has read (z0, z: the bed above the mesh).
        exit: XY to go to afterwards, as RatOS does, so that the slicer's
        first move starts at the part and not beside the blob."""
        fan = int(round(self.prime_fan * 255.))
        (ax, ay), (bx, by), (cx, cy) = plan['wipe']
        up = self._prime_up()
        za, zb, zc = [PRIME_WIPE_Z + v + up for v in plan['z']]
        # The filament ends PRIME_DRY before the last point
        f = PRIME_WIPE / (PRIME_WIPE + PRIME_DRY)
        mid = .5 / f                      # share of the filament up to point 2
        wx = ax + (cx - ax) * f
        wz = zb + (zc - zb) * (f - .5) / .5
        g = ["SAVE_GCODE_STATE NAME=_svmax_prime", "G90", "M83",
             "G1 Z5 F600",
             "G1 X%.2f Y%.2f F9000" % (plan['x'], plan['y']),
             "G1 Z%.3f F600" % (0.5 + plan['z0'] + up,),
             "G1 E14 F300", "G1 E14 F300",
             "M106 S%d" % (fan,),
             "G1 Z5 E5 F100",
             "G1 Z%.0f F900" % (PRIME_UP_Z,),
             "G1 X%.2f Y%.2f F9000" % (ax, ay),
             "M106 S0",
             "G1 Z%.3f F900" % (za,),
             "G1 X%.2f Y%.2f Z%.3f E%.2f F1800" % (bx, by, zb,
                                                   PRIME_WIPE_E * mid),
             "G1 X%.2f Y%.2f Z%.3f E%.2f F1800" % (wx, cy, wz,
                                                   PRIME_WIPE_E * (1. - mid)),
             "G1 X%.2f Y%.2f Z%.3f F9000" % (cx, cy, zc),
             "G1 Z%.0f F600" % (PRIME_EXIT_Z,)]
        if plan.get('exit') is not None:
            # First straight back, then across: the direct way to a part near
            # the right edge cuts back past the blob (Astra)
            g.append("G1 Y%.2f F9000" % (plan['exit'][1],))
            g.append("G1 X%.2f F9000" % (plan['exit'][0],))
        g.append("RESTORE_GCODE_STATE NAME=_svmax_prime")
        return g

    # ------------------------------------------------------------------
    # Settings printout
    # ------------------------------------------------------------------
    def cmd_SVMAX_SETTINGS(self, gcmd):
        st = self._status('configfile', self.reactor.monotonic())
        settings = st.get('settings', {})
        lines = []
        for section in ('sv08max_chamber', self.name):
            opts = settings.get(section.lower(), {})
            if not opts:
                continue
            lines.append("[%s]" % (section,))
            for k in sorted(opts):
                lines.append("  %s: %s" % (k, opts[k]))
        coef, source = self._growth_source()
        approved = self._growth_approved()
        unc = self.state.get('nozzle_growth_uncertainty')
        runs = self.state.get('nozzle_growth_runs') or []
        if self.refused:
            lines.append("  " + self.refused)
        lines.append("Saved state (%s):" % (STATE_FILE,))
        for problem in self.state_problems:
            lines.append("  NOT USED: " + problem)
        lines.append("  Z babystep: %+.3f mm%s" % (
            self._saved_offset(),
            (" (saved %s)" % self.state['z_offset_saved'])
            if self.state.get('z_offset_saved') else ""))
        if self.state.get('z_offset_old_mm'):
            lines.append("  Z babystep from before P2.12, not used: %+.3f mm"
                         % (self.state['z_offset_old_mm'],))
        lines.append("  nozzle growth in use: %s" % (
            ("%.4f mm per 100 C (%s%s)" % (
                coef, "auto, " if self.growth_cfg is None else "", source))
            if coef > 0. else source))
        if coef > 0.:
            lines.append("  nozzle growth counted from %.0f C: %s"
                         % (self.growth_zero, self._height_examples()))
        if approved is not None:
            lines.append("  nozzle growth approved: %.4f%s mm per 100 C "
                         "(runs %s)" % (
                             approved, (" +- %.4f" % unc) if unc is not None
                             else "", " and ".join(
                                 (self.state.get('nozzle_growth_approved')
                                  or {}).get('runs', ['?']))))
        for r in runs[-2:]:
            if r.get('pairs'):
                detail = "pairs %.4f / %.4f, %s" % (
                    r['pairs'][0], r['pairs'][1],
                    "agree" if r.get('consistent') else "DO NOT agree")
            else:
                detail = "+- %.4f, before P2.7.6, cannot confirm" % (
                    r.get('unc') or 0.,)
            lines.append("  nozzle growth run %s: %.4f (%s)" % (
                r.get('time', '?'), r.get('coef', 0.), detail))
        if self.toolhead_limit and not self.toolhead_problem:
            warn_at, off_at = self._toolhead_levels()
            lines.append(
                "  toolhead board (%s): shutdown limit %.0f C, warning %.0f C, "
                "%s" % (self.toolhead_obj, self.toolhead_limit, warn_at,
                        ("protection on: chamber goal -%.0f C per step (again "
                         "after %.0f min if still hot, sooner on a fast rise), "
                         "not below %.0f C; chamber heat off at %.0f C"
                         % (self.toolhead_step, TOOLHEAD_RECHECK / 60.,
                            self.toolhead_floor, off_at))
                        if self.toolhead_protect else
                        "protection off (warnings only)"))
        else:
            lines.append("  toolhead board (%s): NO VALID READING: %s" % (
                self.toolhead_obj, self.toolhead_problem or "unknown"))
        offset = getattr(self.zoc, 'internal_endstop_offset', None)
        if self._has_mainline_tap():
            fix_limit = self.zero_fix_max if self.zero_fix_max > 0. else 0.50
            cx, cy = self._touch_center()
            lines.append("  print zero: Mainline EddyTap native TapBestFit "
                         "contact (limit %.2f mm)" % (fix_limit,))
            lines.append("  print head warmed before the zero: %s" % (
                "yes, at most %.0f extra min (head_warm)" % (self.head_max,)
                if self.head_warm else "no"))
            lines.append("  touch-off center (touch_xy): X%.1f Y%.1f"
                         % (cx, cy))
        elif offset is not None:
            lines.append("  print zero: %s" % (
                "from the contact itself (zero_from_contact)"
                if self.zero_contact else "0.2 mm above the stop, as Sovol"))
            lines.append("  print head warmed before the zero: %s" % (
                "yes, at most %.0f extra min (head_warm)" % (self.head_max,)
                if self.head_warm else "no"))
            lines.append("  room left by Sovol's touch-off "
                         "(internal_endstop_offset): %s mm" % (offset,))
        if self.follow_step:
            lines.append("  bed mesh: height followed in steps of %s" % (
                "%.3f mm (Klipper's own: %.3f)" % (self.follow_step,
                                                   self.follow_was)
                if self.follow_was is not None else
                "Klipper's own size, mesh_follow_step NOT USED"))
        cap = (self.chamber.get_status(self.reactor.monotonic())
               .get('protect_cap') if self.chamber is not None else None)
        if cap is not None:
            lines.append("  chamber goal capped for this print: %s" % (
                "%.0f C" % cap if cap > 0. else "heat off"))
        # P2.14.1 (Astra): which macro file is loaded, by its own name
        macros = self.printer.lookup_object(
            'gcode_macro _SVMAX_MACROS_VERSION', None)
        got = getattr(macros, 'variables', None) or {}
        lines.append("Versions: sv08max_print %s, SV08Max_Print.cfg %s, %s %s"
                     % (VERSION, self.config_version,
                        got.get('file', "macro file"),
                        got.get('version', "missing")))
        gcmd.respond_info("\n".join(lines))

    def get_status(self, eventtime):
        return {
            'phase': self.phase,
            'start_active': self.start_active,
            # On another printer our parking positions are not its own, so
            # end, cancel and pause never lift or park there, homed or not
            # (P2.15.2, Astra).
            'park_blocked': bool(self.park_blocked or self.pa_stuck
                                 or self.refused),
            'soak_mode': self.soak_mode, 'soak_quality': self.soak_quality,
            'z_offset_saved': self._saved_offset(),
            'nozzle_growth': self._growth_coef(),
            'nozzle_growth_source': self._growth_source()[1],
            'pa_tower': self.pa_active,
            'toolhead_warning': self.toolhead_warned,
            'growth_applied': self.growth_applied,
            'zero_fix': self.zero_fix,
            'zero_from': self.zero_from,
            'head_warming': self.head_on,
            'mesh_follow_step': (self.follow_step
                                 if self.follow_was is not None else 0.),
            'touch_spot': list(self.touch_spot) if self.touch_spot else None,
            'log_file': (os.path.basename(self.log.path)
                         if self.log.active() and self.log.path else ''),
            'version': VERSION, 'config_version': self.config_version}


def load_config(config):
    # P2.15.0: the files got new names. With the old ones still included, two
    # copies of the same commands would load; say so in plain words.
    for old in ('sv08_print', 'chamber_supervisor'):
        if config.has_section(old):
            raise config.error(
                "Old and new Wingman files are both loaded. At the top of "
                "printer.cfg, remove or put a # in front of the lines "
                "[include SV08_Print.cfg], [include SV08_Chamber.cfg], "
                "[include SV08_Macros.cfg] and [include SV08_Macros_Stock.cfg]"
                ". Keep the ones that start with SV08Max_.")
    return SV08Print(config)
