> [!WARNING]
> **UNOFFICIAL BETA — Mainline Klipper (`v0.14.0+`) Port by Wayne Bronikowski**
>
> This repository (**`Wingman-SV08-Max-Mainline-Unofficial`**) is an **unofficial community beta port** of Brian Dreger's [Wingman-SV08-Max](https://github.com/brianadreger/Wingman-SV08-Max) adapted for **Mainline Klipper (`v0.14.0+`)**.
>
> - **Brian Dreger has NOT tested this Mainline Klipper version** and is staying on Sovol's version of Klipper (`2.1.9`) for now.
> - **Please do NOT contact Brian Dreger or open Mainline issues on his repository.**
> - Direct all Mainline Klipper questions, bug reports, and feedback to **Wayne Bronikowski** in **[this repository's Issues](https://github.com/waynebronikowski/Wingman-SV08-Max-Mainline-Unofficial/issues)** or contact me via **Discord: `dex3d_prints`**.
> - Looking for the **official Sovol `2.1.9` version** with Ground Crew? Use **[brianadreger/Wingman-SV08-Max](https://github.com/brianadreger/Wingman-SV08-Max)**.
> - **Config comment tags:** Anything from **Brian Dreger's Tuning Guide** is commented as **`# DTG`**, and anything from this **Unofficial Klipper** port/setup is marked as **`# UK`**.

<p align="center">
  <img src="images/banner.webp" alt="Wingman for the Sovol SV08 Max. You focus on what to print. Wingman takes care of the details." width="100%">
</p>

<p align="center">
  <a href="GEMINI_INSTALL_FORMULA.md"><b>Gemini Install Formula (Stock → Mainline → Wingman)</b></a> &nbsp;·&nbsp;
  <a href="MAINLINE_PORT.md"><b>Mainline Port Notes</b></a> &nbsp;·&nbsp;
  <a href="CHANGES_FOR_DREGER.md"><b>Changelog &amp; Field Notes</b></a> &nbsp;·&nbsp;
  <a href="source/UK_Macros.cfg"><b>UK Companion Macros</b></a> &nbsp;·&nbsp;
  <a href="docs/Wingman_SV08_Max_Guide.pdf"><b>Original Guide</b></a>
</p>

## Press print. Skip the babystepping.

Wingman is a free add-on for the Klipper software your SV08 Max already runs. It takes over everything between "print" and the first line: it warms up, waits until the printer holds still, sets the first-layer height itself, and prints.

**Only Sovol hardware needed.** Same printer, same Mainsail screen, and nothing gets flashed. (For Sovol's chamber heater, add one small thermistor and a printed pipe.)

- **Autopilot (almost):** press print, and it does everything up to the first line. Almost, because a good pilot stays in the seat.
- **Touch and Go:** nails the first-layer height, with a whole process behind it. The printer settles, the nozzle checks that it really holds still, the bed is leveled and mapped hot, and then 11 touches find where the nozzle meets the sheet. It even allows for the nozzle getting longer as it heats up. On every print.
- **Cabin Heat:** manages the chamber heat intelligently from start to finish, with Sovol's own heater. It warms up fast, holds steady, and eases off when the toolhead board gets too hot.
- **Descent:** after a hot print, bed and chamber come down slowly, in steps, so a big part doesn't cool too fast.
- **Ground Crew:** installs it all from a page in your browser, and shows you every change first.
- **Return to Base:** if you two don't get along, one command puts your old settings back. No hard feelings.

<p align="center">
  <img src="images/sequence.webp" alt="The start of every print: pre-flight checks, warm up, hold until it settles, double-check with the nozzle, level and map the bed, set the height with 11 touches, print." width="100%">
</p>

## A virtually perfect first layer. 498 × 498 mm. On a taco bed.

<table>
<tr>
<td width="50%" valign="top">
<img src="images/square_498.webp" alt="A closed white first layer that fills the whole bed of the SV08 Max. Sovol's logo and the warning signs on the sheet shine through." width="100%">
</td>
<td width="50%" valign="top">
<img src="images/square_498_heightmap.webp" alt="Mainsail's height map of the bed under it, height much exaggerated. Red on the left is high, blue in the middle is low, 0.398 mm between them." width="100%">
</td>
</tr>
</table>

One layer of PLA, 0.3 mm thick, as big as the bed. The bed under it is bent like a taco: 0.40 mm between its highest and lowest point, more than the layer is thick. Printed in 3 hours and 27 minutes, with Sovol's own probe. **No gaps found between the lines, no babystep.**

<p align="center">
  <img src="images/square_498_peeled.webp" alt="The same layer, peeled off the sheet in one piece." width="60%">
</p>

## New tricks for a printer you already own

<table>
<tr>
<td width="50%" valign="top">
<img src="images/card_settle.webp" alt="Chart: the gap between nozzle and bed moves for almost an hour after the heat comes on, then settles." width="100%">
<h3>It waits for the printer, not a timer</h3>
While it warms up, the gap between nozzle and bed moves by more than half a millimeter. That is almost two first layers. Wingman watches it settle, then starts.
</td>
<td width="50%" valign="top">
<img src="images/card_height.webp" alt="Console: 11 touches found the print's zero 0.032 mm too high and corrected it." width="100%">
<h3>Touch and Go: a whole process for one height</h3>
Settle, check with the nozzle, level, map the bed hot. Only then the nozzle taps the bed 11 times and takes out the error it finds. A hotter nozzle is longer, so PLA and ASA each get their own height. On every print.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<img src="images/card_chamber.webp" alt="Chart of one ASA run: the chamber reaches 59 degrees in about 15 minutes and reads 60.1 to 60.2 while printing." width="100%">
<h3>Cabin Heat and Descent: the chamber, managed from start to finish</h3>
On December 20: within a degree of 60 °C after about 15 minutes, then 59.8 to 60.2 °C over 1.9 hours of recorded ASA printing. When the print is done, bed and chamber come down in steps. If the toolhead board gets too hot, Wingman lowers the chamber to protect it (<a href="docs/Wingman_SV08_Max_Guide.pdf">guide</a>, 3.6).
</td>
<td width="50%" valign="top">
<img src="images/card_tuning.webp" alt="Belt comparison and input shaper graphs made by the printer." width="100%">
<h3>Guided tuning tests</h3>
Do your belts match? Is the input shaper right? What pressure advance does this filament want? Three commands run the tests, you read the graphs.
</td>
</tr>
</table>

## There's a lot in that printer already

The SV08 Max ships with better hardware than its stock software asks of it. Wingman puts it to work:

| Already in your printer | What Wingman does with it |
|---|---|
| **Eddy current probe** | Watches the printer settle, maps the bed, and feels the nozzle touch the sheet |
| **Accelerometer in the toolhead** | Compares the two belts and measures the input shaper |
| **Temperature reading of the toolhead board** | Protects the electronics in a hot chamber |
| **Speed sensor on the hotend fan** | Pauses the print when the fan gets too slow |
| **Four Z motors** | Level the gantry hot, before every print |

## Sound familiar?

<details>
<summary><b>Why is every first layer different?</b></summary>
<br>
Because the printer is still moving when it gets measured. Wingman waits until it holds still, maps the bed, and only then sets the height with the nozzle itself.
</details>

<details>
<summary><b>How long should I heat soak?</b></summary>
<br>
As long as your printer needs, and that is different every time. Wingman measures it instead of guessing.
</details>

<details>
<summary><b>I fixed the Z offset. Where did it go?</b></summary>
<br>
Sovol's start sets it back to zero on every print. Wingman is made to need no offset at all. If you still want one, press Save once and it stays.
</details>

<details>
<summary><b>PLA was perfect. Why is ASA squished?</b></summary>
<br>
A nozzle at 260 °C is longer than one at 220. Wingman measures how much yours grows, once, in about 15 minutes. After that, each material gets its own height.
</details>

<details>
<summary><b>Why do my big ASA parts lift?</b></summary>
<br>
Often because they cool unevenly, and the end of the print counts as much as the print itself. Wingman holds the chamber as steady as the toolhead board allows, then brings bed and chamber down in steps. Leave the door closed until it's done.
</details>

<details>
<summary><b>What if something fails?</b></summary>
<br>
A bad sensor, a lost heater or touches that don't agree stop the start with the heat off. If the contact with the sheet can't be read clearly, Wingman sets the height the simpler way and says so in red. In a long pause the nozzle turns off after 30 minutes, and Resume reheats. These are some of the <b>24 safety checks</b> that Wingman adds. It is still a printer: stay nearby.
</details>

## What changes

| | Sovol's start | With Wingman |
|---|---|---|
| **First-layer height** | Set before leveling | **Touch and Go:** set after the mesh, by the nozzle itself, with 11 touches |
| **Warm-up** | No wait for the printer to settle | Starts when the printer holds still |
| **Z offset** | Back to zero at every start | Made to need none. One you save is kept |
| **PLA and ASA** | Same height for both | Each gets its own |
| **Chamber heater** | Switches on and off around the goal | **Cabin Heat:** held steady |
| **End of a hot print** | Heat off at once | **Descent:** a slow cool-down in steps (ASA profile included) |
| **Hotend fan** | Stops the printer when the fan has stood still for 20 seconds | Also pauses the print when the fan gets too slow |
| **Toolhead board in a hot chamber** | Temperature not watched | Lowers the chamber goal before it gets too hot, and prints on |
| **Safety checks** | A few | **24 more:** 13 on every SV08 Max, 11 for the chamber heater. The [guide](docs/Wingman_SV08_Max_Guide.pdf) lists them all |
| **Color change from the slicer** | Pauses | Pauses, unloads and tells you the next steps |
| **Long pause** | Heat stays on | Heat off after 30 minutes, in a color change the bed after 2 hours. Resume reheats |

<sub>Compared with the configuration files Sovol publishes on GitHub. Your printer's may differ.</sub>

## Get it (Mainline Klipper Beta)

> [!IMPORTANT]
> **This branch is for Mainline Klipper (`v0.14.0+`) on the Sovol SV08 Max.** `GroundCrew.html` is for Sovol software `2.1.9` only — if you are staying on stock Sovol `2.1.9`, please use Brian Dreger's official release at **[brianadreger/Wingman-SV08-Max](https://github.com/brianadreger/Wingman-SV08-Max)**.

- **Complete AI-guided migration (Stock Sovol → Mainline Klipper `v0.14.0+` → Wingman Mainline):** Follow **[GEMINI_INSTALL_FORMULA.md](GEMINI_INSTALL_FORMULA.md)** — includes a copy-paste prompt for Gemini / Antigravity that backs up your printer, flashes all MCUs in the right order, asks whether you want to apply **Brian Dreger's SV08 Max tuning (`# DTG`)** or leave your existing tuning untouched, installs Wingman `0.9.0-mainline` with a one-click **`WINGMAN_ON` / `WINGMAN_OFF` / `WINGMAN_STATUS`** toggle, and walks you through supervised Eddy + EddyTap + `NOZZLE_GROWTH_CALIBRATE` setup.
- **Technical diff & Mainline architecture:** See **[MAINLINE_PORT.md](MAINLINE_PORT.md)** and **[CHANGES_FOR_DREGER.md](CHANGES_FOR_DREGER.md)**.
- **Config comment tags used across this port:**
  - `# DTG` — anything from **Brian Dreger's Tuning Guide**
  - `# UK` — anything from this **Unofficial Klipper** port/setup (Wayne Bronikowski's custom settings & macros)

### Companion UK Macros (`source/UK_Macros.cfg`, `# UK`)

Optional utility macros included in **[`source/UK_Macros.cfg`](source/UK_Macros.cfg)** that work cleanly alongside Wingman (and standalone on any Klipper printer):

| Macro | What it does |
|---|---|
| **`UK_HEATSOAK`** | Opens a zero-motion Mainsail popup (`TPU 50 °C`, `PLA 60 °C`, `PETG 80 °C`, `ABS/ASA 100 °C`) that ramps the 500×500 mm bed slowly (`+1 °C` every `30 s`) and holds for 10 minutes. Zero homing/motion makes it safe when drying filament spools directly on the bed; the slow ramp reduces thermal shock, keeps average bed draw low (~395 W) so two SV08 Maxes can share a 15 A circuit, and auto-cancels whenever a print starts. |
| **`UK_COOLDOWN`** | Immediately cancels any active `UK_HEATSOAK` ramp/soak timer, shuts off all heaters (`TURN_OFF_HEATERS`), and turns off the part cooling fan (`M107`) so no background timer can turn the bed back on later. |
| **`UK_PRESENT_TOOLHEAD`** | Parks the toolhead at front-center (`X251 Y24 Z200` by default; optional `X`, `Y`, `Z`, `SPEED` parameters) for loading/unloading filament, manually cleaning or swapping the nozzle, and general toolhead maintenance. Blocked while printing, auto-homes if needed, and lifts Z before XY travel when below target height. |

---

### Original Sovol `2.1.9` Overview *(for reference — use [brianadreger/Wingman-SV08-Max](https://github.com/brianadreger/Wingman-SV08-Max) for official Sovol `2.1.9`)*

**You need** an SV08 Max with Sovol's original parts and Sovol software **2.1.9**, a computer with a browser, and PrusaSlicer or OrcaSlicer. For PrusaSlicer the profiles are included. For OrcaSlicer the [guide](docs/Wingman_SV08_Max_Guide.pdf) has the steps (6.5); we haven't tested that one ourselves yet.

**With Sovol's chamber heater** get these first. Part 2 of the guide shows how it all goes together:

- a 100K 3950 glass-bead thermistor, with leads that reach the mainboard
- the printed [recirculation pipe](https://www.printables.com/model/1791346-sv08-max-chamber-heater-recycler) by Morganator, in ABS, ASA or PC-CF, not PLA
- 8 screws M4×45 and 4 screws M4×50 for the pipe, and aluminum foil HVAC tape for the vent on top of it
- every enclosure panel fitted, the top included

No chamber heater? Then there is nothing to buy.

1. **[Download the ZIP](https://github.com/brianadreger/Wingman-SV08-Max/releases/latest/download/Wingman-SV08-Max.zip)** and unpack it.
2. **Open `GroundCrew.html`.** It reads your printer's settings, shows every change before it is made, and gives you a checklist made for your printer. It works offline, and nothing leaves your computer.
3. **Upload the files it names,** then type this in Mainsail's console:

   ```
   GROUND_CREW_INSTALL
   ```

   When it is done, Wingman shows up at the top of Mainsail, next to your printer's name.

   <img src="images/badge.webp" alt="The top of Mainsail: the printer's name, and next to it a badge with Wingman's logo and version." width="550">
4. **Work through your checklist.** It leads you step by step, with a copy button on every command. Then print something small in PLA and enjoy the view.

**Changed your mind? Return to Base.** Type this, and your old `printer.cfg` comes back exactly as it was. What you calibrated since then is kept as a copy.

```
RETURN_TO_BASE
```

> [!IMPORTANT]
> **For the Sovol SV08 Max with software 2.1.9 only,** not for the standard SV08. Please don't update to 2.2.0 yet if you want to use Wingman.

## Get the most out of it

Wingman gets the print off the ground. A well-tuned printer makes it a good one. **Part 1 of the [guide](docs/Wingman_SV08_Max_Guide.pdf)** has everything we learned in more than 1,100 hours on this machine: belts, motor currents, speeds, extruder calibration, leveling and mesh.

Two things are worth doing first:

- **Check the screws,** the eight under the steel sheet of the bed too. Bed cold, only snug.
- **Bypass the filament buffer** and feed the filament from the top. It is simpler, and Wingman does not need it. Want to keep it? There is a macro file for that too.

**How long does a start take?** From cold about 40 to 50 minutes for PLA, 70 to 80 for ASA with a hot chamber. That is the time the printer needs to hold still. In a hurry? One word in the slicer skips the wait.

## Where it stands

This is the first public release, **0.9.0**. It was built and tested on one SV08 Max, with Sovol's chamber heater and the buffer bypassed. The other setups have only been tested in simulation so far. The known limits are in the guide, 7.1. **Running one of the other setups? Tell us how it went.** It helps everyone with the same printer.

Want to know how it all works, with the measurements behind it? It's all in the [full guide](docs/Wingman_SV08_Max_Guide.pdf).

> [!WARNING]
> Stay near the printer while it heats and prints. Nothing here is certified, and you are responsible for your printer.

## Questions and problems

- **For this unofficial Mainline Klipper Beta port:** Open an [issue in this repository](https://github.com/waynebronikowski/Wingman-SV08-Max-Mainline-Unofficial/issues) (addressed to **Wayne Bronikowski**) or contact me via **Discord: `dex3d_prints`**. Include what you were printing, what `SVMAX_SETTINGS` prints in the console, and a photo if it is about the first layer. Please don't post your whole `klippy.log`: it contains your printer's configuration and board IDs.
- **Please do NOT ask Brian Dreger for Mainline Klipper help.** For official Sovol `2.1.9` Wingman issues only, use [brianadreger/Wingman-SV08-Max/issues](https://github.com/brianadreger/Wingman-SV08-Max/issues).

## Who made it

- **Brian Dreger:** original creator of Wingman for the SV08 Max — the idea, the hardware testing, the design decisions, and the 1,100+ hour Sovol `2.1.9` tuning guide
- **Astra** (ChatGPT, OpenAI) & **Claude** (Anthropic): original QA, Klipper modules, Ground Crew, simulations, and documentation
- **Wayne Bronikowski** *(with Gemini / Antigravity)*: maintainer of this **unofficial Mainline Klipper (`v0.14.0+`) beta port**, `WINGMAN_ON` / `WINGMAN_OFF` toggle, `UK_HEATSOAK` / `UK_COOLDOWN` / `UK_PRESENT_TOOLHEAD` companion macros, OrcaSlicer live testing, and the `GEMINI_INSTALL_FORMULA.md` migration guide

## Built on

- [Klipper](https://www.klipper3d.org), which does the real flying
- [RatOS](https://os.ratrig.com), which showed how good a print start can be
- [Sovol's published SV08 Max files](https://github.com/Sovol3d/SV08MAX)
- [The chamber heater recirculation pipe](https://www.printables.com/model/1791346-sv08-max-chamber-heater-recycler) by Morganator

An independent project by Brian Dreger. Not affiliated with Sovol, Rat Rig or Klipper.

Wingman is free. If it saved you some filament, you can [buy Brian a coffee on Ko-fi](https://ko-fi.com/briandreger).

**License:** the software is GNU GPLv3, like Klipper. The code is in [`source`](source). The guide, the other documents and the pictures are [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): share and translate them, and name Brian Dreger. [`NOTICE`](NOTICE) says what comes from where.
