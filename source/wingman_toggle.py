#!/usr/bin/env python3
"""Atomic ON/OFF/STATUS switcher for Wingman-SV08-Max on Mainline Klipper.

Refuses to switch while printing, paused, or any heater target is active.
Never modifies printer.cfg or SAVE_CONFIG — switches only active_mode.cfg
and the marked Wingman badge block in .theme/custom.css, then restarts Klipper.
"""
import json
import os
import re
import sys
import urllib.request

CONFIG_DIR = os.path.expanduser("~/printer_data/config")
ACTIVE_MODE = os.path.join(CONFIG_DIR, "active_mode.cfg")
THEME_DIR = os.path.join(CONFIG_DIR, ".theme")
THEME_CSS = os.path.join(THEME_DIR, "custom.css")
MOONRAKER = "http://127.0.0.1:7125"
VERSION = "0.9.0-mainline"

WINGMAN_LINE = "[include ./Wingman/mode_wingman.cfg]\n"
BASE_LINE = "[include ./DEX3D/mode_base.cfg]\n"

BADGE_START = "/* >>> Wingman badge"
BADGE_END = "/* <<< Wingman badge */"
BADGE_CSS = f"""{BADGE_START} {VERSION}: managed by wingman_toggle.py. Do not edit. */
.topbar .v-toolbar__title {{ text-overflow: clip; }}
.topbar .v-toolbar__title::after {{
  content: "Wingman {VERSION}"; display: inline-block; position: sticky; right: 0;
  vertical-align: middle; height: 24px; line-height: 24px; margin-left: 12px; padding: 0 10px;
  border-radius: 12px; font-size: 12px; font-weight: 600; letter-spacing: .02em;
  color: #cfe3f8; background: #2b4c7e;
}}
.topbar.theme--light .v-toolbar__title::after {{
  color: #1f4f86; background: #dde6ee;
}}
{BADGE_END}
"""


def mr_get(path):
    with urllib.request.urlopen(MOONRAKER + path, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def mr_post(path):
    req = urllib.request.Request(MOONRAKER + path, data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def current_mode():
    if not os.path.exists(ACTIVE_MODE):
        return "unknown"
    txt = open(ACTIVE_MODE, "r", encoding="utf-8").read()
    if "mode_wingman.cfg" in txt:
        return "on"
    if "mode_base.cfg" in txt:
        return "off"
    return "unknown"


def check_safe_to_switch():
    q = mr_get("/printer/objects/query?print_stats&extruder&heater_bed")
    st = q.get("result", {}).get("status", {})
    pstate = st.get("print_stats", {}).get("state", "")
    if pstate in ("printing", "paused"):
        raise SystemExit(f"REFUSED: printer state is '{pstate}'. Wait until idle.")
    ext_t = float(st.get("extruder", {}).get("target", 0) or 0)
    bed_t = float(st.get("heater_bed", {}).get("target", 0) or 0)
    if ext_t > 0 or bed_t > 0:
        raise SystemExit(
            f"REFUSED: heaters active (extruder target={ext_t:.0f}C, bed target={bed_t:.0f}C). "
            "Run UK_COOLDOWN (or TURN_OFF_HEATERS) first."
        )


def strip_badge(css_text):
    pattern = re.compile(
        r"\n?/\* >>> Wingman badge.*?/\* <<< Wingman badge \*/\n?",
        re.DOTALL,
    )
    return pattern.sub("\n", css_text).strip()


def update_badge(enable):
    os.makedirs(THEME_DIR, exist_ok=True)
    existing = ""
    if os.path.exists(THEME_CSS):
        existing = open(THEME_CSS, "r", encoding="utf-8").read()
    cleaned = strip_badge(existing)
    if enable:
        out = (cleaned + "\n\n" + BADGE_CSS) if cleaned else BADGE_CSS
        with open(THEME_CSS, "w", encoding="utf-8") as f:
            f.write(out)
    else:
        if cleaned:
            with open(THEME_CSS, "w", encoding="utf-8") as f:
                f.write(cleaned + "\n")
        elif os.path.exists(THEME_CSS):
            os.remove(THEME_CSS)


def cmd_status():
    mode = current_mode()
    loaded = False
    ver = "not loaded"
    try:
        q = mr_get("/printer/objects/query?sv08max_print")
        sp = q.get("result", {}).get("status", {}).get("sv08max_print")
        if sp:
            loaded = True
            ver = sp.get("version", "unknown")
    except Exception:
        pass
    label = "WINGMAN ON" if mode == "on" else ("WINGMAN OFF (DEX3D Base)" if mode == "off" else "UNKNOWN")
    print(f"Wingman status: {label} | sv08max_print: {ver if loaded else 'not loaded'}")


def cmd_switch(target):
    check_safe_to_switch()
    line = WINGMAN_LINE if target == "on" else BASE_LINE
    tmp = ACTIVE_MODE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(f"# Managed by wingman_toggle.py (mode={target})\n")
        f.write(line)
    os.replace(tmp, ACTIVE_MODE)
    update_badge(enable=(target == "on"))
    print(f"Switched active_mode.cfg -> {'Wingman ON' if target == 'on' else 'Wingman OFF (DEX3D Base)'}. Restarting Klipper...")
    mr_post("/printer/restart")


if __name__ == "__main__":
    arg = (sys.argv[1] if len(sys.argv) > 1 else "status").lower()
    if arg == "status":
        cmd_status()
    elif arg in ("on", "off"):
        cmd_switch(arg)
    else:
        raise SystemExit("Usage: wingman_toggle.py [on|off|status]")
