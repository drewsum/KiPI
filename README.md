<p align="center">
  <img src="resources/kipi.gif" alt="KiPI logo" width="128">
</p>

# KiPI — DC, AC and Coupled Noise Power Integrity Simulator (Standalone or KiCad Plugin)

[![CI](https://github.com/drewsum/KiPI/actions/workflows/ci.yml/badge.svg)](https://github.com/drewsum/KiPI/actions/workflows/ci.yml)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![KiCad 9.0.3+](https://img.shields.io/badge/KiCad-9.0.3%2B-314cb0.svg?logo=kicad&logoColor=white)](#requirements)
[![Platform: Windows | Linux | macOS](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey.svg)](#requirements)
[![Python 3.10–3.13](https://img.shields.io/badge/python-3.10%E2%80%933.13-3776ab.svg?logo=python&logoColor=white)](#requirements)

**New to power integrity? Read the [Solver Guide](https://drewsum.github.io/KiPI/solver-guide.html)**
([source](docs/solver-guide.html)): what PI analysis is, why it matters, and how KiPI's mesh
and its DC, thermal, AC and coupled noise solvers work.

**How does KiPI compare to a commercial tool? See the
[HyperLynx PI comparison report](https://drewsum.github.io/KiPI/hyperlynx-comparison.html)**
([source](docs/hyperlynx-comparison.html)): KiPI and HyperLynx PI
solve the same Glasgow revC3 board, compared on DC drop pin by pin, board temperature,
and AC impedance at the FPGA.

KiPI is a power integrity analyzer that runs standalone or as a KiCad 9 and 10 IPC plugin. It has four
analysis modes:

* **DC: Voltage Drop.** Define voltage regulators (VRMs), loads (current into pins) and series
  parts (beads, resistors, load switches), then simulate the voltage drop net by net, across
  every copper layer. Inspect voltage, current density, via currents, copper power
  dissipation and (optionally) board temperature in a rotatable 3D view, with PASS/FAIL
  checks for loads, VRMs, vias and temperature, and write an interactive HTML report or a
  PDF.
* **AC: PDN Impedance.** Give the decoupling capacitors RLC models and put probes on a
  device's power pins, then sweep the impedance of the power distribution network (planes,
  vias, mounting and capacitors) over frequency. Check it against a flat or custom target
  impedance, with a calculator that determines the target from the load's transient spec.
* **Coupled Noise: Switcher Noise on Signal Nets.** Treat a buck or boost regulator as an
  aggressor: KiPI builds its switch node, inductor and capacitor ripple waveforms from the
  layout, then works out the noise they couple onto the signal nets you name (the victims)
  through capacitance, mutual inductance and shared ground. Each victim's receiver is
  checked against its logic family's noise margin, with the line held high and held low, and
  the 3D view shows where along its traces the noise couples in.
* **Loop Impedance: The Inductance of Any Current Loop.** Put a probe between any two sets
  of pads and name the parts and capacitors that close the loop: a converter's hot loop, a
  gate drive loop, a decoupling capacitor's mounting, a snubber. KiPI solves the copper of
  every net in the loop with a PEEC field solver, return currents in nearby planes included,
  and gives the loop's inductance and resistance over frequency, the share of the current
  each part carries, and the current density on every layer.

**Learning KiPI? Follow the [Tutorial](https://drewsum.github.io/KiPI/tutorial.html)**: one
real board set up and solved in DC, AC and Coupled Noise from scratch, every step
screenshotted. It covers VRMs, loads, series links, capacitor models from a datasheet,
probes and targets, aggressors and victims.

Setting up a board with an AI agent? Give it **[AGENTS.md](AGENTS.md)**: how to write
KiPI's setup file from the board and its datasheets.

**Solving from a script or CI? Use the [command line](https://drewsum.github.io/KiPI/cli.html)**
([source](docs/cli.html)): `kipi dc solve`, `kipi ac solve` and `kipi noise solve` run a
board's solves from its setup file without the window, write the results and reports, print
a summary (or JSON), and exit non-zero when the board fails the setup's requirements.
`kipi check` checks a setup against its board. Get the `kipi` command with
`python kipi_launcher.py --install-cli`.

New to KiPI? The **[user guide](https://drewsum.github.io/KiPI/help.html)** ([source](docs/help.html); also the **Help** button in KiPI, or
**F1**) walks through every button, the workflows and what the results mean. Every
control in KiPI has a tooltip. This README is an overview; the user guide has the details.

![Current density with flow arrows through the +12V input path and the U201 eFuse, with the Series links table](docs/images/current_density.png)

**Status: 1.0.2 (stable)** ([changelog](docs/CHANGELOG.md)). KiPI runs on its own too, with an app launcher that handles dependencies, and imports boards from other layout tools. The author wants to add support for more PCB file formats. If you have an example with good complexity which uses a wide variety of your PCB design tool's features that you are willing to share, please open an [issue](https://github.com/drewsum/KiPI/issues) and attach your PCB file there.

## Install

KiPI runs two ways, from the same folder:

* **As a KiCad plugin**, the main way: click the **KiPI** button in the PCB editor and KiPI
  reads the board open there. For this, the KiPI folder **must be in KiCad's plugins
  folder**, and KiCad installs its dependencies.
* **Standalone**: KiPI started on its own, with its launcher, opens board files and needs
  no KiCad. The folder can be **anywhere**; the launcher installs the dependencies on the
  first start. It opens KiCad 7 to 10 board files (`.kicad_pcb`), ODB++ jobs, HyperLynx
  files (`.hyp`) and KiPI snapshots (`.kipi.json.gz`). Reading CCE files is on the way
  ([#143](https://github.com/drewsum/KiPI/issues/143)).

### As a KiCad plugin

#### Requirements

* **KiCad 9.0.3 or later.** Developed on KiCad 10 and confirmed on KiCad 9. The Plugin and
  Content Manager offers KiPI from 9.0.3. A manual install still runs on 9.0.0 to 9.0.2,
  with less: KiCad cannot say which layers a plated pad has copper on there, so pads are
  kept on every layer (KiPI warns in its log), and 9.0.0 cannot report net classes.
* **Python 3.10 to 3.13**, the one KiCad runs plugins with (some dependencies have no
  prebuilt packages for Python 3.14 yet).
  * **Windows:** KiCad's own Python 3.11. Nothing to do.
  * **Linux:** KiCad uses the system Python. On a distribution with Python 3.14 (Ubuntu
    26.04, Fedora 43), pip has to compile some packages, which needs
    `sudo apt install build-essential python3-dev` or similar.
  * **macOS:** KiCad bundles Python 3.9, which is too old. Install Python 3.10 to 3.13
    (for example 3.12 from python.org or Homebrew), but leave KiCad's **Python
    interpreter** in *Preferences → Plugins* as it is. On the first click, KiPI finds
    the newer Python and sets up an environment of its own from it, in
    `~/Library/Application Support/KiPI`. Do not select the newer Python in KiCad:
    KiCad passes its own Python's `PYTHONHOME` and `PYTHONPATH` to it, and it stops
    before KiPI starts (KiCad reports `exited with code 1` and
    `No module named 'encodings'`, #237). If you selected one already, set it back and
    use *Recreate Plugin Environment* on KiPI.

#### From the Plugin and Content Manager

1. In KiCad, enable **Preferences → Plugins → Enable KiCad API**.
2. Open **Plugin and Content Manager** from the KiCad project window, find **KiPI** under
   *Plugins*, and click **Install**. Until KiPI is listed in KiCad's repository, download
   `KiPI-<version>-pcm.zip` from the
   [latest release](https://github.com/drewsum/KiPI/releases/latest) and use
   **Install from File…** instead.
3. Restart the PCB editor and click **KiPI**, as in steps 3 and 4 below: the first click
   sets up KiPI's packages. PCM offers each new release as an update.

PCM keeps KiPI in its own folder (`3rdparty/plugins/com_github_drewsum_kipi` beside the
plugins folder) and replaces it on update. If you also have a manual copy in
`plugins/KiPI`, remove it first, or KiCad shows two KiPI buttons. Shortcuts made by the
standalone launcher from a PCM install point into that folder, so they stop working if
you uninstall KiPI in PCM.

#### Manually

1. In KiCad, enable **Preferences → Plugins → Enable KiCad API**.
2. Clone, link (or copy) this repo into your KiCad plugins folder, or uncompress the release source zip. The examples use KiCad 10's
   folder: for KiCad 9, put `9.0` in place of `10.0`. On Windows, KiCad uses your
   *Documents* folder, which may be redirected to OneDrive:

   ```powershell
   $plug = "$([Environment]::GetFolderPath('MyDocuments'))\KiCad\10.0\plugins"
   New-Item -ItemType Junction -Path "$plug\KiPI" -Target "<path to this repo>"
   ```

   On macOS the folder is `~/Documents/KiCad/10.0/plugins`, and on Linux
   `~/.local/share/kicad/10.0/plugins`:

   ```sh
   ln -s "<path to this repo>" ~/Documents/KiCad/10.0/plugins/KiPI          # macOS
   ln -s "<path to this repo>" ~/.local/share/kicad/10.0/plugins/KiPI       # Linux
   ```

   Or, without git, download `KiPI-<version>.zip` from the
   [latest release](https://github.com/drewsum/KiPI/releases/latest) and unzip it into the
   plugins folder, which gives `plugins/KiPI`.

3. Restart the PCB editor. KiCad makes the plugin's Python environment in the background
   with only what KiPI needs to start (kicad-python), so the **KiPI** toolbar button appears
   within seconds. If it never appears, right-click the action in *Preferences → Plugins*
   and choose *Recreate Plugin Environment*.
4. Click **KiPI**. The first time, KiPI shows its setup window: every package it will install
   into KiCad's environment for it, with sizes (about 254 MB to download on Windows), and
   the optional [PARDISO](#optional-faster-solves-on-large-boards-windows-and-linux-x86-64)
   solver. Nothing is installed until you click **Install**, and KiPI opens once it is done.
   Later clicks open KiPI straight away. The window uses wxPython, which KiCad's Python
   has; where it has neither wx nor Tk, KiPI asks with the desktop's own dialogs (macOS,
   or Linux with `zenity` or `kdialog`), and with none of those it installs without asking.
   The packages stay through plugin reloads; *Recreate Plugin Environment* removes them, and
   the next click sets up again.

### Standalone

1. Install **Python 3.10 to 3.13** if you do not have one (from
   [python.org](https://www.python.org/downloads/), or your package manager). On Linux, add
   `python3-venv` (Debian, Ubuntu) and, for the setup window, `python3-tk`.
2. Put the KiPI folder anywhere: clone this repo, or unzip `KiPI-<version>.zip` from the
   [latest release](https://github.com/drewsum/KiPI/releases/latest).
3. Start KiPI with its launcher: double-click **`kipi_launcher.pyw`** (Windows), or run

   ```sh
   python kipi_launcher.py                      # or: python kipi_launcher.py <board>.kipi.json.gz
   ```

   On Windows the first start leaves a **KiPI** shortcut next to it. On Linux and macOS, run
   `python3 kipi_launcher.py --create-shortcut` once to add KiPI to the applications menu
   (Linux) or `~/Applications` (macOS).

The first start sets up KiPI. The setup window lists every package KiPI will install with
its size (about 254 MB to download on Windows), and nothing is installed until you click
**Install**. On Windows and Linux x86-64 it also offers
[PARDISO](#optional-faster-solves-on-large-boards-windows-and-linux-x86-64). Everything goes
into an environment of KiPI's own, outside the KiPI folder (`KIPI_HOME` puts it elsewhere):

| | KiPI's environment |
|---|---|
| Windows | `%LOCALAPPDATA%\KiPI` |
| macOS | `~/Library/Application Support/KiPI` |
| Linux | `~/.local/share/kipi` |

A KiPI that KiCad installed (from the Plugin and Content Manager, or copied into KiCad's
`plugins` folder) runs standalone in the environment KiCad made for its plugin instead,
so the packages are installed once for both. The launcher adds what is missing there, and
uses an environment of its own when KiCad has not made one yet, the Python it was made
from is gone, or it is not Python 3.10 to 3.13. `--own-env` always uses KiPI's own.

![The launcher's setup window on a first start: every package with its size, and the optional PARDISO solver](docs/images/launcher_setup.png)

Use **Open…** to open a board and **Reload** to read it again. KiCad boards keep the same
setup file standalone and in the plugin. KiPI uses the zone fills saved in the file, so
**fill the zones in KiCad (B) and save** before opening a `.kicad_pcb`. ODB++ jobs and
HyperLynx files share a board's setup when exported next to it with the same name
(`Board.zip`, `Board.hyp`). The [user guide](https://drewsum.github.io/KiPI/help.html) lists what each format does
and does not carry.

To change the setup later, use **About → Manage dependencies…** in KiPI, or the launcher:

```sh
python kipi_launcher.py --setup              # the setup window again (add or remove PARDISO)
python kipi_launcher.py --add-pardiso        # or --remove-pardiso, without questions
python kipi_launcher.py --repair             # reinstall everything from scratch
python kipi_launcher.py --reset              # delete KiPI's environment
python kipi_launcher.py --own-env            # KiPI's own environment, not KiCad's plugin one
python kipi_launcher.py --create-shortcut    # add KiPI to the Start menu / app menu / ~/Applications
```

If setup fails, the launcher says why; everything the installer printed is in the `logs`
folder next to the environment.

### Optional: faster solves on large boards (Windows and Linux, x86-64)

If the optional [`pypardiso`](https://pypi.org/project/pypardiso/) package is installed,
KiPI solves with Intel MKL's multithreaded PARDISO solver in place of SciPy's
single-threaded one. On a 645k-unknown rail one solve drops from about 8 s to 1.2 s. Small
boards gain little. It costs about 210 MB of download on Windows (320 MB on Linux) and
there are no MKL packages for macOS or ARM.

KiPI installs it by default where it can, with an opt-out: in the launcher's first setup
standalone, or in a prompt the first time the plugin opens. *About → Manage dependencies…*
adds or removes it later, and *About → Copy version info* shows which solver is in use. If
PARDISO cannot load, KiPI falls back to SciPy and says so in the log.

## Using KiPI

### 1. Open your board in KiCad

Open your board in the PCB editor and click the **KiPI** toolbar button. KiPI opens in its
own window and reads the board through the KiCad API; the log at the bottom streams each
stage as it runs.

* **Load from KiCad** re-reads the board after you edit it in KiCad, and reloads the saved PI setup.
* **Refill zones** (on by default) refills every zone in KiCad before reading, so the zone
  fills KiPI sees match your current routing. KiPI analyzes filled copper only.
* **Save snapshot… / Open snapshot…** store the extracted board as a file that KiPI can open
  later without KiCad. See example snapshots in the repo to experiment!
* **Mode: DC / AC / Noise** (right end of the toolbar, or **Ctrl+1** / **Ctrl+2** / **Ctrl+3**)
  picks the analysis mode. Readme sections 2 to 5 are DC, the default;
  [section 6](#6-ac-pdn-impedance) covers AC and [section 7](#7-coupled-noise) Coupled Noise.
  The VRMs, series links and capacitor models are shared by all three.
* **Help** (or **F1**) opens the [user guide](https://drewsum.github.io/KiPI/help.html) in your browser.

### 2. Pick Power Nets from Netlist

The **Board** panel on the left lists every net in the extracted design. Tick the nets you
want to analyze: only ticked nets can be simulated, and they are offered in the PI setup pin
pickers. **Power & ground only**, **All power** and **None** help pick them, and the ticks
are saved with the setup.

Below that are the **Copper layers**, the **Display** options (color by layer or net, Z
scale, vias, pads, mask, silkscreen, part **3D Models**), and **PI Models**, which marks the
parts of the current analysis in 3D. Clicking a part in 3D selects it in the setup, and the
**Info** box shows whatever you last clicked, with **Select in KiCad** to find it in the PCB
editor.

![PI Models marking the parts of the analysis, snapped to the selected +3.3V switcher](docs/images/pi_models.png)

The **Power tree** toolbar button opens a block diagram of the modelled power network, left
to right in the direction power flows, and can be saved as a PNG.

![The power tree of the multiphase buck example: a 12 V source, the 4-phase switcher, the 0.9 V core rail, its load and capacitor models](docs/images/power_tree.png)

The **Stackup** toolbar button lists every copper and dielectric layer with its thickness,
material, εr, thermal conductivity and resistivity, with a cross-section drawn to scale.
Untick **Lock to imported values** to try other thicknesses and materials: every analysis
uses the edited stackup.

![The Stackup window: copper and dielectric layers with thickness, material, εr, thermal conductivity and resistivity](docs/images/stackup.png)

Drag to rotate, scroll to zoom and shift-drag (or middle-drag) to pan; the
[user guide](https://drewsum.github.io/KiPI/help.html#keys) lists every keyboard shortcut.

### 3. Model the Power Distribution System

The **PI setup** panel on the right holds the power tree. Each list has **Add**,
**Duplicate** and **Remove** buttons, and every field has a tooltip. Pins are chosen with a
picker: the net, then the part, then optionally the pin numbers. As you pick pins, KiPI
pre-fills what usually follows from them (a VRM's target voltage from the net name, ground
pins, a series link's other side and a resistor's value), and problems are shown in red.
**Import…** fills the power tree from a Tomachie power-tree file (`<design>.pdn.json`).
It also reads a HyperLynx BoardSim session file (`.bud`): its power nets are ticked, and its
`DC_CONN` series links, decoupling capacitor groups, VRMs (as ideal sources, with their
remote sense) and DC sinks (as loads) are added to the setup.

**VRMs tab**: one entry per regulator, power input, or ideal supply. A VRM is a **Source**,
**LDO**, **Switcher** or **Isolated** converter, with its output pins and target voltage,
its input pins (which link it to the rail upstream), efficiency or quiescent current, and
optional remote sense, ground pins, load line, dropout, input range, DC accuracy, current
limit and multiple **Phases**. KiPI works out each VRM's input current from what it feeds.

To try it without a design of your own, open the example board in
[`examples/multiphase_buck`](examples/multiphase_buck): a 4-phase 12 V → 0.9 V, 40 A core rail
(`python -m kipi --snapshot examples/multiphase_buck/multiphase_buck.kipi.json.gz`).

**Loads tab**: one entry per consumer: its **Supply pins**, **Current** (split evenly or by
pin group), optional **Ground pins** and a **Tolerance** for PASS/FAIL. **Load models**
(**Model ▾**) save and apply a part's supplies as a YAML file. They also read a
HyperLynx PI model (`.hlpimodel`): its DC sink currents, pin by pin, as a load on each net
the pins are on, on as many parts as you tick.

![Load editor](docs/images/setup_loads.png)

**Series links tab**: parts that pass DC from one net to another, such as sense
resistors, ferrite beads, fuses, load switches and 0 Ω links: **Side A pins**, **Side B
pins** and a **Resistance**. **Import SPICE model…** uses the maker's SPICE model of the part
for both DC and AC, including diodes and multi-pin parts such as common-mode chokes.
**In order to assign a series link, the nets on either side must both be defined as power
nets in the net selection pane.**

**Solve tab**: every combined rail, with a checkbox. Untick the rails that are not modeled or
routed yet to solve the rest.

![The Solve tab: tick the net groups to solve](docs/images/dc_solve_tab.png)

**Mesh tab**: **Max edge** is the largest FEA mesh triangle edge in mm; smaller is more
accurate and slower. **Via plating** sets each kind of via's plating thickness and fill.

![The Mesh tab with the via plating rules](docs/images/setup_mesh.png)

**Thermal tab** (off by default): tick **Electro-thermal co-simulation** to make losses heat
the board and the warmer copper become more resistive. Each copper layer has its own
temperature, with heat crossing the laminate and running down vias. Inspired by
[KiCad Thermal Sim](https://github.com/PoeAlex/KiCad_Thermal_Sim) by
[PoeAlex](https://github.com/PoeAlex).

![Thermal settings](docs/images/setup_thermal.png)

The setup is saved as `<board>.kipi-setup.yml` next to the board when you click **Save** and
every time you solve. It travels with the project and can go into version control. AI agents
can make quick work of power tree modelling by editing this file directly: point them at
**[AGENTS.md](AGENTS.md)**, which describes every key of the file and where on a datasheet
to find each value (load currents and tolerances, regulator accuracy and efficiency,
series parts, capacitor and SPICE models, AC targets, Coupled Noise aggressors and
victims), with scripts to list the board's pins and check the setup.

### 4. Solve

Click **Solve all**. Every rail is meshed and solved, downstream loads first, so each VRM's
input current includes everything it feeds. Progress streams into the log; **Cancel** stops
the run.

Click **Report** to write an HTML report next to the board, or choose **PDF**. The HTML
report is a single portable file with the summary and every results table, an interactive 3D
view per rail, per-layer voltage and current-density maps, the board temperature map when
thermal is on, and a **User notes** box.

| Summary tables | Interactive 3D per net group |
|---|---|
| ![Report summary tables](docs/images/report_tables.png) | ![Report 3D voltage view](docs/images/report_3d.png) |

### 5. Read the results

In the **Results** pane, choose a **net group** and a **field** to show in 3D: **Voltage**,
**Current density** (tick **Arrows** to see the flow), **Power density**, **Via current**
or **Temperature**. Click any point to probe it in the Info box, and set the **Color
scale** to look closer.

![Voltage drop along the +12V input plane, from the input connector to the two loads, with the Loads results table](docs/images/voltage.png)

![Current density with flow arrows through the +12V input path and the U201 eFuse, with the Series links table](docs/images/current_density.png)

| Via current | Temperature |
|---|---|
| ![Via current, with the Vias table ranked by current](docs/images/via_current.png) | ![Board temperature from the electro-thermal solve, with the Thermal results tab](docs/images/temperature.png) |

The result tabs give **Loads** (effective voltage, drop and PASS/FAIL), **VRMs**, **Series
links** (I²R losses), **Vias** ranked by current, **Losses**, **Thermal** and **Notes**.
**Export ▾** writes CSV or ParaView files, and **Save results…** writes a results file that
**Open results…** reloads without solving again.

### 6. AC: PDN impedance

Switch **Mode** to **AC**. The **AC setup** shares the VRMs and series links with DC mode and
adds:

* **Capacitors tab**: RLC models (capacitance, ESL, ESR) for the decoupling capacitors, each
  shared by a group of identical parts, or the maker's SPICE model. **Models from values**
  starts one model per capacitor value, and **Import…** / **Export…** move a model between
  setups as a YAML file named after it. Models can be derated for DC bias, temperature,
  aging and tolerance. **Important**: model capacitors of the same value in different case
  sizes separately.
* **Probes tab**: where to plot the PDN impedance, usually a device's supply and ground pins,
  each with a **flat** or **custom** target. The **Target Impedance/Frequency Calculator**
  works out a flat target from the device's voltage tolerance and load step, following Smith
  et al., ["Power Distribution System Design Methodology and Capacitor Selection for Modern
  CMOS Technology"](https://doi.org/10.1109/6040.784476), IEEE Trans. Adv. Packaging, 1999.
  Targets apply above the VRM's **Control loop bandwidth**.
* **Sweep tab**: frequency range and resolution, and the capacitor deratings.
* **Mesh tab**: mesh size and minimum edge at plated holes. Ground far from the rail is
  meshed coarsely, every piece of copper that can carry current kept.

| Capacitor models | Target calculator |
|---|---|
| ![Capacitors tab](docs/images/ac_capacitors.png) | ![Target impedance calculator](docs/images/ac_target_calc.png) |

Pick the **Rail** and **Ground** and click **Solve rail**. The rail's copper and its ground
are field-solved, so plane resistance, spreading inductance, plane capacitance, cavity
resonances and via inductance all come from the layout; the capacitors and series links are
attached at every frequency. The VRM is not modeled as an impedance (the open-loop PDN).
**Important:** AC analysis is a massive compute problem. Many probes and a finer mesh
increase simulation time dramatically.

The **Impedance** tab plots |Z| against frequency for every probe, with its target, and a
cursor to read values. The **Board map** tab shows the mesh, probes and capacitors, and the
**Transient** tab estimates each probe's undershoot and overshoot for its load step.
**Report**, **Export CSV…** and **Save results…** work as in DC mode.

![The Board map of the core rail's solve: the VCORE and GND mesh, the probe and the capacitors by model](docs/images/ac_board_map.png)

![The impedance plot of the example's 0.9 V core rail against its custom target, with the cursor on the anti-resonance and its values in the Info box](docs/images/ac_impedance.png)

### 7. Coupled Noise

Switch **Mode** to **Noise**. The **Coupled Noise setup** treats one of the setup's
**Switcher** VRMs as an *aggressor* and the signal nets you name as *victims*. The
screenshots below are the `examples/validation/coupled_noise` example: a 12 V to 1.8 V,
1 MHz buck over a ground plane, with three victims. Open its snapshot to try it.

* **Aggressors tab**: **Add** makes an aggressor from a switcher VRM and fills it in from the
  board: the switching device, inductor, switch node and capacitors. Give the switching
  frequency and edge times; datasheet values such as Coss and Qrr are optional. KiPI traces
  each capacitor's hot loop through the copper for its inductance and its coupling.
* **Victims tab**: each victim is a net with its driver and receiver pins and a **Type**
  (CMOS, open drain, terminated, LVDS, analog input or undriven) and **Logic level**, which
  set its loading and noise margin.
* **Capacitors tab**: the same capacitor models as AC mode.
* **Settings tab**: harmonics, damping, victim resolution and the **Board model**, the slow
  but more accurate field model of the converter's copper (untick it for a quick look).

Pick the **Aggressor** and click **Solve**. Tick **Scan nearby nets** to also check every
signal net near the aggressor. The **Waveforms** tab plots the switch node with its ringing,
the inductor and capacitor currents and the rail ripple, in time or as a spectrum.

![The Waveforms tab: the buck's switch node over two periods, ringing at 179 MHz on each hard rising edge while the soft falling edge settles at once](docs/images/noise_waveforms.png)

The **Results** table lists each victim's peak noise at its receiver, its margin, the
dominant mechanism and PASS or FAIL. **Victim noise** plots the noise, as a whole or by
mechanism (capacitive, inductive, common ground).

![Victim noise for SIG_SW: the superposition at the receiver with its capacitive and inductive parts, and the results table](docs/images/noise_victim.png)

**Victim held high and low** draws the noise riding on the receiver's high and low levels
against its thresholds.

![SIG_SW held high and low, with the noise riding on each level](docs/images/noise_states.png)

**Coupling in 3D** colors the selected victim's traces by their share of the peak noise, so
the pieces to move stand out. **Hot loops in 3D** draws the capacitor loops' current, and
**Fields in 3D** the H and E fields over the board, with near-field hotspots and a first
radiated estimate against CISPR 32 class B. Victims crossing a split in their reference
plane are noted.

![Coupling in 3D for SIG_LOOP: the victim colored by its share of the 631 mV peak, beside the capacitor loops](docs/images/noise_coupling_3d.png)

The mechanisms point to different fixes: capacitive noise comes from the switch node's
dV/dt, inductive noise from the hot loop's dI/dt and common noise from the switching
current's return. **Report** and **Save results…** work as in the other modes.

### 8. Loop Impedance

Switch **Mode** to **Loop impedance**. This mode answers one question: what is the
inductance and resistance of *this* current loop, as laid out? A loop is any closed path
for a fast current. It can run through several nets, crossing between them through parts:
a switch that is on, a resistor, a capacitor. KiPI makes no assumption about the circuit
around it. A half bridge's hot loop is the classic case, but a gate loop, a decoupling
capacitor's mounting or a snubber is set up the same way.

**How it differs from Coupled Noise.** Coupled Noise starts from a switcher and asks what
it does to its *neighbours*: the noise it couples onto signal nets through capacitance,
mutual inductance and shared ground, checked against each receiver's noise margin. Loop
Impedance looks at the loop *itself*: one number pair, L and R, that sets the overshoot and
ringing on the switch node (V = L · dI/dt), the gate's edge, or how well a capacitor
decouples. A small loop inductance is also what keeps coupled noise low, so the two modes
go together: Loop Impedance to get the loop small, Coupled Noise to check what is left.

![Loop impedance against coupled noise: one loop's own L and R from a probe, against an aggressor loop coupling onto a victim trace](docs/images/loop_vs_noise.png)

**Where loop inductance matters:**

* **Switching converters' hot loops.** In a buck, the input capacitor, high-side switch,
  switch node, low-side switch and ground form the loop whose current changes in
  nanoseconds at each edge. Its inductance sets the voltage spike across the switches, the
  switch node ringing and much of the radiated noise. With GaN and fast silicon switches,
  fractions of a nanohenry count.
* **Gate loops.** Driver, gate resistor, gate, source and the return to the driver. The
  loop's L slows the gate's edge and rings with the gate capacitance; a shared (non-Kelvin)
  source return adds the power current's dI/dt to the gate drive.
* **Decoupling capacitors.** A capacitor is only as good as the inductance of its pads,
  vias and the plane path to the device it decouples. Loop Impedance gives that mounting
  inductance for one capacitor and one device; **AC** mode gives the impedance of the
  whole power distribution network.
* **Snubbers and clamps.** A snubber placed far from its switch adds the very inductance it
  was meant to damp.
* **Comparing layouts.** Place a part two ways, solve both and compare L. The current
  density shows where the loop is wide, where the return current detours around a gap in a
  plane, and which capacitor carries the current.

![Four loops set up in Loop Impedance: a buck's input loop, a gate loop, a decoupling capacitor's loop and a snubber loop, each with its probe and the parts that close it](docs/images/loop_examples.png)

**Setting up a loop.** The **Loop impedance setup** has five tabs:

* **Probes tab**: the port the loop is seen from, a **+** set and a **−** set of pads on
  any nets. KiPI drives 1 A into the + pads and takes it back from the − pads, and the
  loop's L and R are what that current sees. Several probes give their impedance matrix.
* **Loop parts tab**: the parts that close the loop between two nets, each with side A and
  side B pins and a state. **On**: a conducting switch or a resistor, with its resistance
  and package inductance. **Short**: 0 Ω. **Open**: left out of the solve but kept in the
  setup.
* **Capacitors tab**: the same capacitor models as AC mode. **Capacitors with a model,
  within** takes in every modelled capacitor on two of the loop's nets within that distance
  of the probes' and parts' pads, and lists the ones it takes. Unticked **Include their
  capacitance**, each capacitor is its ESR and ESL, as a hot loop's L is usually given; set
  the ESL to 0 to see the board's copper alone.
* **Sweep tab**: the frequency range, the plot's points per decade and how many field
  solves per decade.
* **PEEC tab**: the copper model (adaptive bars, built in; fixed-grid bars; or voxels from
  the optional PyPEEC), its cell size, **Accuracy**, skin effect, how much copper around the
  pads is solved, and the **Layers**. Tick the plane layers the return current runs in: a
  ground plane 0.1 to 0.2 mm under a power layer cancels much of the loop's field, and the
  solve only sees that if the plane is in it.

The loop must close: the current from the probe's + pads has to find a way back to its −
pads through copper, loop parts and capacitors. Parts that do not carry the edge's current
stay out. For a buck's input loop, put the probe across the low-side switch (switch node to
ground), make the high side a loop part that is **On**, and let the input capacitors close
the loop from their models. The inductor is not part of it: it carries a steady current
over the edge. A probe whose loop does not close gives a huge resistance and a meaningless
inductance.

Click **Solve loop**. The **Loop impedance** tab plots L(f) and R(f) for each probe (|Z|
when the capacitances are included). The **Results** table gives each probe's L and R at
the lowest and highest frequency solved, or the impedance matrix with several probes. The
notes below it list the capacitors in the loop and each part's share of the current. Tick
**Current density in 3D** for the current on each layer, per ampere into the probe, and
**Arrows** for its direction.

![U1's input loop on the coupled_noise example: the current density on F.Cu and on the In1 ground plane at 100 kHz and 100 MHz, beside the loop's L and R over frequency](docs/images/loop_example_density.png)

The figure is the input loop of the `examples/validation/coupled_noise` board, with the
probe across U1's VIN and GND pins and C1 closing the loop (its ESL set to 0, so only the
copper counts). At 100 kHz the return current spreads through the ground plane by its
resistance. At 100 MHz it gathers in the plane right under the VIN trace, the loop's
area shrinks, and L falls from 1.74 nH to 1.17 nH. The inductance a fast edge sees is the
high-frequency one.

Tips for loops:

* **Fill the zones.** A board whose zones are not filled has no pours, and the loop's return
  path is missing from the solve. Refill the zones in KiCad (**B**) before solving.
* **Solve what you will change.** Copy the setup, move a capacitor or add a via in KiCad,
  solve again and compare: the difference between two layouts is more reliable than either
  number on its own.
* **Accuracy** trades the mesh's size for speed. **Fast** is good for trying layouts;
  solve the final one with **Accurate**.

### Tips and troubleshooting

* **A load shows DISCONNECTED** usually means unrouted copper, an unfilled zone, or a
  missing series link for a part between two power nets.
* **Unexpected voltage drop:** thermal reliefs, necked traces, via counts and anti-pads in
  planes dominate DC drop; the Current density view with Arrows shows the bottleneck.
* **Slow solves:** raise **Max edge**, or analyze fewer nets at a time. On Intel x86, install
  the PARDISO solver (above).
* **"KiPI works with one KiCad at a time"** although only one is open: a KiCad that did not
  exit cleanly may still be running; end it in the task manager.
* **Logs:** each session writes to `kipi/kipi-<date>-<time>-<pid>.log` in the temporary
  folder (`%TEMP%` on Windows, `$TMPDIR` on macOS, `/tmp` on Linux), with a matching
  `.crash.log`. Setup and the plugin's first start write `launcher-*.log` to the `logs`
  folder beside KiPI's environment (see the table above). Attach them, and
  **About → Copy version info**, to bug reports. The [user guide](https://drewsum.github.io/KiPI/help.html) has more troubleshooting.
* **Have Fun:** The author asks that you share what projects this package has simulated, and what power integrity issues you have found with it. Conductor simulation gives incredible insight into how PCBs actually function in practice. See what happens when you pump 10 amps into a 5 mil trace with the temperature results view.

## Development

From a checkout, KiPI runs standalone, or as the plugin against the running PCB editor:

```powershell
python -m venv --system-site-packages .venv   # use KiCad's bundled python.exe
.venv\Scripts\pip install -r requirements.txt -r requirements-standalone.txt -r requirements-dev.txt
.venv\Scripts\python -m kipi tests\data\synthetic.kipi.json   # standalone, opening a board
$env:KIPI_HOST = "plugin"; .venv\Scripts\python -m kipi        # the plugin: connect to KiCad
.venv\Scripts\python -m kipi --dump board.kipi.json.gz   # extract from KiCad only, no window
.venv\Scripts\python -m pytest tests
.venv\Scripts\ruff check .                    # lint, as CI does (ruff check . --fix fixes most)
```

`requirements.txt` is what KiCad installs into the plugin's venv (kicad-python only), and
`requirements-standalone.txt` what KiPI installs on top on the first click, and the
launcher into its own environment; `tests/core/test_requirements.py`
keeps them in step with `pyproject.toml`. After changing them, run
`python .github/scripts/dep_sizes.py`.

The tests follow the package (`tests/core`, `tests/dc`, `tests/ac`, `tests/noise`,
`tests/sources`, `tests/gui`, `tests/scripts`). `tests/accuracy` solves the boards in
[`examples/validation`](examples/validation) and compares the results with hand
calculations, to help gain confidence that an open-source tool can compare to professional
tools:

| Board | Checks |
|---|---|
| `skinny_traces` | 0.15 mm and 0.1 mm tracks on outer and inner layers (ρL/wt), an arc track (annular sector) |
| `right_angle` | an L route and a Z route: 0.5587 squares per right-angle corner |
| `layer_change` | a strip dropping from F.Cu to In2.Cu through a row of vias: barrels in parallel, current crowding, equal sharing |
| `planes` | two pads on a disc-shaped inner plane (method of images); one strip on two layers of different weights |
| `power_chain` | source, switcher, ferrite series link and remote-sensed LDO over a ground strip: every voltage and current |
| `ac_plane` | plane-pair capacitance ε₀εrA/h and the first cavity resonance c/(2a√εr) |
| `ac_decap` | a mounted capacitor as a series RLC: low-frequency capacitance, mounted inductance, ESR at resonance |
| `ac_ferrite` | a ferrite (R + L link) feeding a small plane: lumped impedance and its LC resonance |

After changing a board there, rerun `python examples/validation/make_boards.py [name]` (or
`python examples/multiphase_buck/make_board.py` for the example) and commit its files.

CI runs ruff and the test suite for every push and pull request on Windows, Linux (Python
3.10 to 3.13) and macOS; the accuracy tests run for pull requests into `main`.
`tests/helpers/kicad_fake.py` stands in for each KiCad version from 9.0.0 to 10.0.6.

### Releases

Publishing a GitHub release runs `.github/workflows/release.yml`, which attaches three
files:
- `KiPI-<tag>.zip`, for manual installs.
- `KiPI-<tag>-pcm.zip`, the same files for KiCad's Plugin and Content Manager.
- `metadata.json`, that version's entry with its sha256 and sizes.

The PCM metadata that stays the same from release to release is in
`.github/pcm/metadata.json`. To publish a version in PCM, add its entry (the job summary
shows it too) to `packages/com.github.drewsum.kipi/metadata.json` in a merge request to
[KiCad's metadata repository](https://gitlab.com/kicad/addons/metadata). The first time,
add `resources/kipi_64.png` there as `icon.png` as well. Once a version is merged, its zip
can't change, so never replace a release's PCM zip. Tag a release `vX.Y.Z`: a tag like
`v1.0.0-rc1` gets the manual zip only, since PCM version numbers can't have suffixes.

### [Codebase Layout](https://drewsum.github.io/KiPI/architecture.html)

**[Open the interactive architecture diagram](https://drewsum.github.io/KiPI/architecture.html)**
([source](docs/architecture.html)): KiPI's modules as cards you can drag, with a step-through of
how a board flows from launch to results. Use the bottom dock, the arrow keys or Space to
step, **0**–**9** to jump to a phase, **F** to fit and **R** to reset.

| Path | Purpose |
|---|---|
| `kipi_entry.py`, `plugin.json` | KiCad IPC plugin action (runs KiPI as the plugin) |
| `kipi/__main__.py` | `python -m kipi` / `kipi`: standalone, or the plugin with `KIPI_HOST=plugin` |
| `kipi_launcher.py`, `.pyw` | Standalone launcher: sets up KiPI's environment on the first start, then starts KiPI in it |
| `kipi/launcher/` | The launcher itself, standard library only: environment, Python discovery, package list, installer and setup screens (Tk, wx, console, the desktop's dialogs); the plugin's first-click setup and KiCad's plugin environment |
| `kipi/host.py` | Plugin or standalone: how KiPI was started |
| `kipi/core/` | Shared by every analysis: board model, copper geometry, meshing, sparse solvers, 3D meshes, progress reporting |
| `kipi/sources/` | Where boards come from: the running KiCad (IPC), `.kicad_pcb` files, ODB++, HyperLynx and snapshots |
| `kipi/dc/` | DC analysis: conduction FEM, power-tree setup and solve, thermal, reports, results views and panel |
| `kipi/ac/` | AC analysis: PDN impedance over frequency, field solver and sweep, targets, transient, report and panel |
| `kipi/noise/` | Coupled Noise analysis: waveforms, hot loop parasitics, coupling extraction, victim solves, report and panel |
| `kipi/loop/` | Loop Impedance analysis: loop parts and probes, the PEEC copper model (`bars/`, with PyPEEC optional), the circuit solve, current density and panel |
| `kipi/gui/` | PySide6 application shell shared by every mode: main window, mode switch, 3D viewer, worker threads, About and Help |
| `kipi/cli/` | The command line (`kipi dc\|ac\|noise solve\|report`, `check`, `describe`, `inventory`): no Qt, no window |
| `docs/help.html` | The user guide opened by **Help**; a single offline HTML file |
| `docs/solver-guide.html` | The Solver Guide: PI background and how the solvers work |
| `docs/cli.html` | The command line: commands, options, exit codes and the JSON summary |
| `kipi/compat.py` | Opens results files saved by earlier versions, from before modules moved |
| `examples/` | Example boards as snapshots with their PI setups, and the scripts that generate them |

## License

KiPI is free software: you can redistribute it and/or modify it under the terms of the
[GNU General Public License](LICENSE) as published by the Free Software Foundation, either
version 3 of the License, or (at your option) any later version. It is distributed WITHOUT
ANY WARRANTY; see the license for details. Copyright © 2026 Drew Maatman.

**Note on the mesher.** KiPI meshes copper with Jonathan Shewchuk's
[Triangle](https://www.cs.cmu.edu/~quake/triangle.html), through the
[`triangle`](https://pypi.org/project/triangle/) Python package. Triangle is not open source
in the OSI sense. Its author's terms allow free use and redistribution, but it **may not be
sold or included in commercial products without a license from its author**. Using KiPI for
your own design work is fine. The meshing code is isolated in `kipi/core/mesh/` for this reason.

The other dependencies are under permissive licenses, apart from PySide6 (LGPL-3.0). All of
them are compatible with the GPL.

The author of KiPI prohibits the package from inclusion in commercial software. Use it, fork it, and modify it to your heart's content.
