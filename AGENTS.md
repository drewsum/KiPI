# AGENTS.md: writing a KiPI setup file for a board

This guide is for AI agents (and people) who write or edit a **KiPI setup file**
(`<board>.kipi-setup.yml`) for a board design: the power tree, loads, series parts,
capacitor models, AC probes and Coupled Noise aggressors and victims that KiPI solves.
To work on KiPI's own code, read [CONTRIBUTING.md](CONTRIBUTING.md) and the
[codebase layout](https://drewsum.github.io/KiPI/architecture.html) instead.

The [user guide](https://drewsum.github.io/KiPI/help.html) ([source](docs/help.html))
explains every field as the GUI shows it, and the
[tutorial](https://drewsum.github.io/KiPI/tutorial.html) sets up one board from scratch.
This file maps those fields to their YAML keys and says where on a datasheet to find
each value. The format is defined in code by `PISetup.from_dict` in
[`kipi/dc/pi/model.py`](kipi/dc/pi/model.py), [`kipi/ac/model.py`](kipi/ac/model.py) and
[`kipi/noise/model.py`](kipi/noise/model.py). If this guide and the code disagree, the
code is right.

---

## 1. What to produce, and where

| File | Holds | Where |
|---|---|---|
| `<board stem>.kipi-setup.yml` | the whole setup (this guide) | next to the board file, same stem: `MyBoard.kicad_pcb` → `MyBoard.kipi-setup.yml` |
| `<name>.kipi-load.yml` | optional **load model**: one part's supplies, reusable on other boards ([§13](#13-load-model-files-kipi-loadyml)) | anywhere; the user applies it from **Loads → Model ▾** |
| `<model name>.yml` | optional **capacitor model**, reusable ([§14](#14-capacitor-model-files)) | anywhere; **Capacitors → Import…** |

KiPI finds the setup by the board's stem in the board's folder. That works for KiCad
(`.kicad_pcb`), ODB++ (`Board.zip`), HyperLynx (`Board.hyp`) and snapshots
(`Board.kipi.json.gz`).

**KiPI rewrites the setup file** whenever the user clicks **Save** and on every solve,
from what it holds in memory. If KiPI is open on the board while you edit the file, tell
the user to reload it: **Load from KiCad** (plugin) or **Reload** (standalone) reads the
saved setup again. Otherwise the next solve overwrites your edits.

## 2. Workflow

1. **Gather the inputs.** You need:
   * the **board** (`.kicad_pcb`, ODB++ `.zip`/folder, `.hyp` or `.kipi.json.gz`),
     for reference designators, pad numbers and net names;
   * the **schematic or BOM**, for part numbers, values and feedback dividers;
   * the **datasheet** of every regulator, every powered IC, and the series parts and
     capacitors you model;
   * the **design intent**: worst-case currents (from a power budget or a vendor power
     estimator), the input supply, the ambient temperature and airflow.

   If something is missing, ask the user. Do not invent currents or tolerances; when
   you must estimate, say so in your reply and give the source of the estimate.
2. **Take an inventory of the board** with `kipi inventory <board>` (or the script in
   [§15.1](#151-board-inventory)).
   Every `ref`, `net` and pad number in the setup must match the board exactly (case
   included).
3. **Draw the power tree** before writing YAML: each source → regulator → rail → loads,
   and the series parts (sense resistors, ferrites, fuses, load switches, 0 Ω links,
   diodes) between nets.
4. **Write the setup**, starting with [§4](#4-nets) to [§7](#7-series-links-links), then the AC and
   Coupled Noise sections if the user wants those analyses.
5. **Validate** with `kipi check <board>` (or the script in
   [§15.2](#152-validate-a-setup)), and fix every error until it prints `OK`.
6. **Solve**, if the user wants results now: `kipi dc solve <board> --json` (and
   `kipi ac solve`, `kipi noise solve`). Read the verdicts and margins from the JSON; the
   exit code is 0 when everything judged passes, 1 when something fails the setup's
   requirements, 3 when the solve cannot run (see [§15](#15-scripts)).
7. **Hand over:** tell the user to open (or reload) the board in KiPI to look at the
   results, or solve there. Point out every value you estimated rather than read from a
   document.

## 3. File basics

* **YAML.** Write `format_version: 2` at the top. A file with a higher version than
  KiPI knows is refused.
* **Omitted keys take their defaults.** A minimal file is fine: KiPI writes every key
  back the next time it saves. Required keys are marked **required** below.
* **Units are SI** (V, A, Ω, F, H, Hz, s) unless the key's name says otherwise
  (`_mm`, `_khz`, `_mohm`, `_pct`, `_c` for °C, `_a_per_us`, `_ns`). Write
  `1.0e-6` (KiPI also reads `1e-6`), not `1u`: these are YAML numbers, not
  SPICE values.
* **Names must be unique** across all VRMs, loads and series links together.
* `null` means "not set".

### 3.1 Pin references (`PinRef`)

Every place that names pins uses the same object:

```yaml
{ref: U3, net: +3V3, pins: ['4', '5']}
```

* `ref`: the footprint's reference designator.
* `net`: the net those pads are on. Only the pads of `ref` on this net are used.
* `pins`: pad numbers, **as quoted strings** (`'1'`, not `1`; BGA balls as `A1`).
  An unquoted number becomes a YAML integer and does not match the pad. An empty list
  `[]` means **every pad of `ref` on `net`**, usually what you want for an IC's
  supply or ground.

Pins are matched by reference and pad number, so the setup survives re-reading the board.

## 4. Nets

```yaml
nets: [VIN, +5V, +3V3, VCORE, GND]   # the nets ticked in KiPI's Board panel
excluded_nets: []                    # DC: net groups containing these are not solved
```

* `nets` lists the nets in scope. **Include every net that any pin reference, probe or
  victim uses, ground nets included.** Series links only work between ticked nets.
  `null` (or leaving it out) makes the GUI guess the power and ground planes.
* `excluded_nets` leaves part of the power tree out of the DC solve, e.g. a rail not
  routed yet. A VRM whose output is excluded becomes a constant load on its input; one
  whose input is excluded becomes an ideal source.

## 5. VRMs (`vrms`)

One entry per voltage source: a power input connector, battery or bench supply
(`source`), linear regulator (`ldo`), switching regulator (`smps`) or isolated
converter (`isolated`). **Every supply rail needs exactly one VRM**: a rail is a group
of nets joined by series links, and only one VRM may drive each group. The power tree
is formed by each regulator's `input` pins sitting on another VRM's rail. KiPI works
out each regulator's input current from what it feeds, so **never model a downstream
regulator as a load.**

```yaml
vrms:
  - name: J1                                   # required
    kind: source
    voltage: 12.0                              # required
    output: {ref: J1, net: VIN, pins: ['1']}   # required
    ground: {ref: J1, net: GND, pins: ['2']}   # holds GND at 0 V: needed to solve ground
  - name: U5 3V3 buck
    kind: smps
    voltage: 3.3
    efficiency: 0.90
    quiescent_a: 0.002
    output: {ref: L5, net: +3V3, pins: ['2']}  # the inductor's output side
    input:  {ref: U5, net: VIN, pins: []}      # VIN pins of the IC
    ground: {ref: U5, net: GND, pins: []}      # PGND / exposed pad
    sense:  {ref: R21, net: +3V3, pins: ['1']} # top of the feedback divider
    acc_min: -1.5                              # DC accuracy, % (acc_pct defaults true)
    acc_max: 1.5
    vin_min: 4.5                               # input range, volts
    vin_max: 17.0
    current_limit_a: 3.0
    bandwidth_khz: 60
```

### 5.1 Fields

| Key | Meaning |
|---|---|
| `name` | **required**, unique. Usually the reference designator, plus the rail if one part makes several. |
| `kind` | `source`, `ldo`, `smps` (switcher), `isolated`. Default `source`. |
| `voltage` | **required.** The regulated output, V. Negative for a negative rail. |
| `output` | **required.** Where the regulator's current enters the rail. |
| `input` | **required for `ldo`, `smps`, `isolated`**: where it draws its input current. |
| `ground` | Ground pins. On a `source` they hold that ground net at 0 V, and **a ground net is only solved if a `source` (or an isolated converter's output side) has ground pins on it.** On a regulator they carry its input return and its output reference. On `isolated`: the *output* side's ground. |
| `input_ground` | `isolated` only: the input side's ground pins. |
| `efficiency` | `smps`/`isolated`: P_in = P_out / efficiency, 0 to 1. Default 0.9. |
| `quiescent_a` | Extra input current, A (LDO ground current, switcher Iq). |
| `dropout_v` | `ldo`: least Vin − Vout at which it regulates. |
| `vin_min`, `vin_max` | Input range it regulates over. In V by default. With `vin_pct: true`, % of the input rail's nominal voltage (e.g. -10 / 10); with `vin_dv: true`, ±V from it. The relative forms need a VRM driving the input rail. |
| `acc_min`, `acc_max` | DC accuracy of the output. In % by default (`acc_pct: true`); `acc_pct: false, acc_dv: true` for ±V from the target; `acc_pct: false, acc_dv: false` for absolute lowest/highest volts. Used by the AC target calculator. |
| `current_limit_a` | PASS/FAIL limit on the total output current (all phases). |
| `load_line_mohm` | Adaptive voltage positioning: the output droops this many mΩ × output current. 0 = none. |
| `bandwidth_khz` | AC only: control loop crossover frequency, kHz. **Required for an AC solve** of the VRM's rail. Default 50. |
| `sense`, `ground_sense` | Remote sense: the VRM regulates `voltage` at `sense`, above `ground_sense` (which needs `ground` set). |
| `phases` | Phases 2..N of a multi-phase regulator: a list of `{output, input, ground}`. Phase 1 is the top-level `output`/`input`/`ground`. The phases share the output current equally. |
| `mesh_sense`, `sense_points` | Several sense points held at the target at once: `mesh_sense: true` and a list of `{sense, ground_sense}`. Point 1 is the top-level `sense`/`ground_sense`. Rarely needed. |

### 5.2 Which pins

* **Source:** the connector's power pins (`output`) and return pins (`ground`). For a
  bench supply or battery, use the input connector or the battery's pads.
* **LDO:** `output` = OUT pins, `input` = IN pins, `ground` = GND/exposed pad.
* **Switcher, discrete or integrated:** `output` = **the output-side pad of the power
  inductor** (where DC current enters the rail), not the IC's SW pin. `input` = the IC's
  VIN pins, or the high-side FET's drain for a controller with external FETs. `ground` =
  PGND or the low-side FET's source pins. A power module with an internal inductor:
  its VOUT pins.
* **Boost:** `output` = the rectifier's (diode or synchronous FET's) output-side pads;
  `input` = the inductor's input-side pad.
* **Sense:** where the feedback divider's top resistor connects to the rail, or the
  remote-sense pins of the regulator if they are routed to the load. Without `sense`
  the VRM holds `voltage` at its output pins.
* **Multi-phase:** one entry per phase, each with its own inductor output pad, its own
  power stage input pins and ground pins. The phases' pins must not overlap.

### 5.3 From the datasheet

* **`voltage`:** the regulated output. With an adjustable part, compute it from the
  schematic's divider: `Vout = Vref × (1 + Rtop / Rbottom)` (check the datasheet's own
  formula; some add a term for FB bias current). Fixed parts: the part-number voltage.
* **`acc_min`/`acc_max`:** the *Electrical Characteristics* table's "output voltage
  accuracy", "feedback voltage tolerance" or "VFB" min/max over temperature, plus the
  feedback resistors' tolerance (each 1 % resistor adds up to about ±1 % × Rtop/(Rtop+Rbot)
  worst case), plus line and load regulation if specified separately. Example: VFB
  0.591/0.600/0.609 V (±1.5 %) and 1 % divider resistors with Vout = 3.3 V
  (Rtop/(Rtop+Rbot) = 0.82, so the two resistors add up to ±1.6 %) → about ±3.1 %. Use the worst case over the operating temperature range, not the 25 °C figure.
* **`efficiency`:** read the efficiency curve at the expected output current and the
  input voltage of the design. If the curve is not at that Vout, take the nearest one
  and say so. For a worst-case input current, use the lower efficiency at that load.
  Typical: 85–95 % for bucks above a few hundred mA, lower at light load.
* **`quiescent_a`:** LDO: the *ground current* at the expected load (often far above the
  no-load Iq). Switcher: the operating supply current, plus gate-drive current
  (Qg × fsw) for a controller driving external FETs.
* **`dropout_v`:** LDO dropout at the expected output current and the hottest operating
  temperature.
* **`vin_min`/`vin_max`:** the *Recommended Operating Conditions* input range. For an LDO
  KiPI also checks `dropout_v`, so do not add it to `vin_min`. Also check the UVLO
  thresholds: a part whose UVLO falling threshold is above the datasheet's VIN min
  needs that threshold as `vin_min`.
* **`current_limit_a`:** the part's rated (continuous) output current, not the
  current-limit trip point. For an LDO also consider its package's thermal limit.
* **`load_line_mohm`:** only for regulators with adaptive voltage positioning (CPU and
  FPGA core VRs that specify a load line, e.g. "1.0 mΩ"). Otherwise 0.
* **`bandwidth_khz`:** the loop crossover frequency. Datasheets with Bode plots or a
  compensation section give it, as does the design calculator the user used. Rules of
  thumb when nothing does: current-mode bucks with external compensation are often set
  to fsw/10 to fsw/5; internally compensated bucks typically 20–100 kHz; LDOs 100 kHz to
  1 MHz (read it from the PSRR curve's corner or the error amplifier's bandwidth).
  Say in your reply that it is an estimate: the AC targets are judged only above it.

### 5.4 Isolated converters

`kind: isolated`, one phase only. `ground` is the output side's ground (KiPI holds it at
0 V as the reference for everything on that side), `input_ground` the input side's.
The two grounds must not be joined by series links.

## 6. Loads (`loads`)

One entry per **supply rail of a consuming part**: an IC with VCCINT, VCCAUX and VCCO
gets three loads. The current is drawn from the `supply` pins and returns through the
`ground` pins.

```yaml
loads:
  - name: U1 VCCINT            # required, unique
    supply: {ref: U1, net: +1V0, pins: []}   # required
    ground: {ref: U1, net: GND, pins: []}
    current: 2.4               # required, A (total; ignored if groups are given)
    tol_min: -3                # tolerance, % of nominal by default
    tol_max: 3
  - name: U2 VDD
    supply: {ref: U2, net: +3V3, pins: []}
    current: 0.15
    tol_pct: false             # absolute volts
    tol_min: 3.0
    tol_max: 3.6
```

| Key | Meaning |
|---|---|
| `current` | Total DC current, A, split evenly over the supply pins. |
| `groups` | Optional: `[{name: core, pins: ['F7', 'F9'], current: 0.8}, ...]`. Each group of supply pins draws its own current; the load's total is their sum and `current` is ignored. Group pins must be among `supply.pins` (when it lists pins) and in at most one group. |
| `tol_min`, `tol_max` | PASS/FAIL range at every supply pin. Units by flags: `tol_pct: true` (default) = % of nominal; `tol_pct: false, tol_dv: true` = ±V from nominal; `tol_pct: false, tol_dv: false` = absolute volts. Nominal is the `voltage` of the VRM driving the rail. Either end may be `null`. |
| `dc_tol_min`/`dc_tol_max` (+ `dc_tol_pct`, `dc_tol_dv`) | Optional DC share of the tolerance (VRM accuracy plus copper drop), same unit rules. |
| `ac_tol_min`/`ac_tol_max` (+ `ac_tol_pct`, `ac_tol_dv`) | Optional AC share (ripple and transient). |
| `sources` | `true` if the part pushes `current` *into* the rail (back-feeding) instead of drawing it. |

Do not write the old `tolerance_pct` key; use `tol_min`/`tol_max`.

### 6.1 Load current from datasheets

DC drop is a worst-case check: use the **maximum** current the part draws in the
board's worst operating mode, not typical, unless the user asks for typical.

* **FPGAs, SoCs, large processors:** the static and dynamic current from the vendor's
  power estimator (AMD/Xilinx XPE or the Vivado report, Intel/Altera PTPE or the
  Quartus Power Analyzer, Lattice Radiant, Microchip Libero), for this design's
  utilization, clocks and toggle rates, at max junction temperature and the
  "maximum" process corner. The datasheet's static current alone is far too low.
  Ask the user for the report; one supply rail of the part becomes one load.
* **MCUs:** the *Supply current* table's run-mode maximum at the clock the firmware
  uses with the peripherals it enables, plus the current the I/O pins source (sum
  of the loads they drive), plus analog blocks (ADC, PLL) where listed separately.
* **DRAM:** the IDD values from the JEDEC datasheet (DDR4/DDR5: IDD4R/IDD4W for reads and
  writes, IDD7 for worst case), × the number of devices on the rail, for VDD and VDDQ
  separately; VPP from IPP. Add the controller-side PHY from the SoC's estimator.
* **Analog and interface ICs:** the maximum supply current (ICC/IDD/IQ) at the operating
  supply voltage, plus what the part delivers to its loads (an op-amp's output current,
  a line driver's termination current, an LED driver's LED current).
* **Datasheets that give power:** I = P / V at the rail's nominal voltage.
* **Parts with several pins on one rail drawing different currents** (an FPGA's VCCO
  banks on one net, a part with separate analog and digital pins on the same rail):
  use `groups`.
* **Two copies of the same part:** two loads, one per reference.
* **Inrush and transient peaks** are not DC loads. Put load steps into the AC probe's
  `step_a` ([§10](#10-ac-probes-and-targets-probes)) instead.

### 6.2 Load tolerance from datasheets

Take it from the **Recommended Operating Conditions** table (never *Absolute Maximum
Ratings*): the supply voltage's min and max.

* **Symmetric range around the nominal:** e.g. VCCINT 0.97 / 1.00 / 1.03 V →
  `tol_min: -3, tol_max: 3` (percent).
* **Asymmetric or wide range:** e.g. VDD 1.71 V to 3.6 V on a 3.3 V rail → absolute volts:
  `tol_pct: false, tol_dv: false, tol_min: 1.71, tol_max: 3.6`.
* **Tolerance in mV:** e.g. ±50 mV → `tol_pct: false, tol_dv: true, tol_min: -0.05,
  tol_max: 0.05`.
* **Separate DC and AC limits** (Intel and AMD FPGAs and CPUs, some SoCs, DDR's
  "DC tolerance" and "AC noise"): put the overall range in `tol_*`, the DC limit in
  `dc_tol_*` and the AC (ripple + noise) limit in `ac_tol_*`. If the datasheet gives
  only DC and AC, the total is their sum.
* **Tolerance includes ripple:** most datasheets' recommended range is the total the
  pin may see, DC plus ripple and noise. DC solves compare the DC voltage only, so the
  DC result should leave room for ripple. Say so in your reply when the margin is thin.
* **A regulator's own input** is not a load: its tolerance is the VRM's
  `vin_min`/`vin_max` ([§5](#5-vrms-vrms)).

## 7. Series links (`links`)

Parts that pass DC between two nets: sense resistors, ferrite beads, fuses and
polyfuses, load switches and eFuses (as their on-resistance), 0 Ω resistors and net ties,
filter inductors, series diodes, common-mode chokes. Nets joined by links form one
rail group solved together; **both nets must be in `nets`**.

```yaml
links:
  - name: R12                  # required, unique
    side_a: {ref: R12, net: +5V_IN, pins: ['1']}    # required
    side_b: {ref: R12, net: +5V, pins: ['2']}       # required
    resistance: 0.010          # required, Ω; 0 = a short
    esl_h: null                # AC only: series inductance, H
```

### 7.1 From the datasheet

| Part | `resistance` | `esl_h` |
|---|---|---|
| Resistor, current sense resistor | its value | ~0.4–1 nH by case size if the AC rail runs through it, else `null` |
| 0 Ω resistor, jumper | its max resistance (e.g. 0.05 for "≤ 50 mΩ"), or 0 for an ideal short | as above |
| Ferrite bead | **DC resistance (DCR) max** | the inductance at low frequency, from the impedance curve: `X / (2πf)` on its rising, inductive slope (e.g. 100 kHz to 1 MHz). Better: the bead's SPICE model ([§8](#8-spice-models)), which keeps its resistive peak. |
| Inductor in a filter | DCR max | its inductance |
| Fuse, PTC | cold resistance (max); a PTC's "R1max" after trip if the user wants the worst case | `null` |
| Load switch, eFuse, ideal-diode controller with FET | RON / RDS(on) at the hottest junction temperature, max column. For many drain/source pins, see the multi-pin FET subcircuit in [§8.3](#83-multi-pin-parts) | `null` |
| Series diode | use a SPICE model ([§8](#8-spice-models)); side A is the **anode** | — |
| Common-mode choke, feedthrough filter | use a multi-pin SPICE model ([§8.3](#83-multi-pin-parts)) | — |

## 8. SPICE models

A capacitor (`caps[].spice`) or series link (`links[].spice`) can carry the maker's
SPICE model. The netlist text is **stored in the setup file**:

```yaml
spice:
  subckt: GRM155R61A105KE15     # the .SUBCKT (or diode .model) name to use
  netlist: |                    # the subcircuit's text, and everything it calls
    .SUBCKT GRM155R61A105KE15 1 2
    C1 1 3 1u
    L1 3 4 0.45n
    R1 4 2 8m
    .ENDS
  file: GRM155R61A105KE15.mod   # where it came from (shown to the user only)
  use: true                     # false keeps the model but solves the RLC values
  values: {capacitance_f: 1.0e-06, esl_h: 4.5e-10, esr_ohm: 0.008}
```

`values` are the RLC values fitted to the model, and fill the part's own fields:
`capacitance_f`, `esl_h`, `esr_ohm` for a capacitor; `resistance` and `esl_h` for a
series link. **Copy them into the part's own fields too** (`caps[].capacitance_f`... or
`links[].resistance`, `links[].esl_h`): DC uses the link's `resistance`, and the tables
show those fields.

**Do not fit the values by hand. Let KiPI do it** with this script, run with KiPI's
Python ([§15](#15-scripts)). It reads the file the way KiPI's *Import SPICE model…* does and
prints the `spice:` block and fitted values to paste in:

```python
# spice_block.py <spice file> <subckt name> cap|link
import dataclasses
import sys

import yaml

from kipi.core.model.spice import Library, capacitor_ref, link_ref


def text(dumper, s):            # the netlist as a readable | block
    return dumper.represent_scalar("tag:yaml.org,2002:str", s,
                                   style="|" if "\n" in s else None)


yaml.SafeDumper.add_representer(str, text)
path, name, kind = sys.argv[1:4]
ref, fit = (capacitor_ref if kind == "cap" else link_ref)(Library.read(path), name)
print("#", fit)
print(yaml.safe_dump({"spice": dataclasses.asdict(ref)}, sort_keys=False, width=1000))
```

### 8.1 What KiPI reads

* A `.SUBCKT` of **R, L, C, D, K** (coupled inductors), subcircuit calls and 0 V sources
  (current probes); or a diode `.model NAME D(...)` card.
* Values may be numbers with SPICE suffixes and plain arithmetic of `.param`s.
* **Not read:** transistors, behavioural sources, `.include`/`.lib` (paste what they
  pull in into the netlist), and anything else. A maker's MOSFET model will not import.
* Diodes use IS, N, RS, BV, IBV, CJO, VJ, M, FC, TT, and TEMP/TC1/TC2 for temperature.
* Where to find models: Murata SimSurfing, TDK SEAT, Samsung, KEMET K-SIM, Würth
  REDEXPERT, Taiyo Yuden, Vishay and others publish `.mod`/`.lib`/`.cir` files per
  part number. Use the exact part number from the BOM.

### 8.2 Capacitors and two-pin series parts

Use the script above with `cap` or `link`. For a diode, side A must be the anode.

### 8.3 Multi-pin parts

A common-mode choke, feedthrough capacitor or filter with more than two pins: `side_a`
is the model's pin 1, `side_b` its pin 2, and `more_sides` a list of PinRefs for pins
3..N, in the order of the `.SUBCKT` line. `len(more_sides)` must equal the model's pin
count minus 2.

A load switch or FET with several drain and source pins is best written as a resistor
subcircuit (KiPI does not read transistors), so each pin carries its own share:

```
.SUBCKT FET D1 D2 D3 D4 S1 S2 S3
RD1 D1 d 0.2m
RD2 D2 d 0.2m
RD3 D3 d 0.2m
RD4 D4 d 0.2m
RDS d s 4m
RS1 S1 s 0.3m
RS2 S2 s 0.3m
RS3 S3 s 0.3m
.ENDS
```

with RDS the datasheet's RDS(on) (max, hot), and side A, side B and `more_sides` mapping
D1, D2, D3... to the FET's pads.

## 9. AC: capacitor models (`caps`)

One model per **group of identical parts**: the same part number, or the same value,
voltage, dielectric **and case size**. Parts of the same value in different case sizes
have different ESL, so model them separately.

```yaml
caps:
  - name: 22uF 0805 X5R 10V
    capacitance_f: 22.0e-6       # nominal, at 0 V DC
    esl_h: 0.6e-9                # the part's own ESL, NOT including mounting
    esr_ohm: 0.004
    refs: [C40, C41, C42]        # the footprints using this model
    rated_v: 10                  # enables DC-bias derating (ceramics)
    kept_at_rated_pct: 30        # capacitance left at rated_v, %
    dielectric: X5R              # C0G, X5R, X6S, X7R, X7S, X7T, X8R, Z5U, Y5V or ""
    aging_pct_per_decade: 3.0
    mfg_tolerance_pct: 20        # M = 20, K = 10, J = 5
    spice: null                  # or a SPICE model (§8)
```

All of `capacitance_f`, `esl_h`, `esr_ohm` must be > 0 before an AC solve.

### 9.1 From the datasheet

* **`capacitance_f`:** nominal capacitance at 0 V. Do not pre-derate it when `rated_v`
  is set; KiPI derates for DC bias itself.
* **`esr_ohm`:** the minimum of the |Z| curve (at self-resonance), or the ESR curve's
  value there. Polymer, tantalum and aluminium parts list ESR at 100 kHz.
* **`esl_h`:** the datasheet's ESL figure if given. Otherwise from the self-resonant
  frequency on the |Z| curve: `ESL = 1 / ((2π f_SRF)² × C)`. Typical own ESL by case
  (standard terminations): 0201 ≈ 0.2 nH, 0402 ≈ 0.3–0.4 nH, 0603 ≈ 0.5 nH,
  0805 ≈ 0.6–0.7 nH, 1206 ≈ 0.8–1 nH; reverse-geometry (0204, 0306) and 3-terminal parts
  less. **Never include mounting inductance** (pads, vias, planes): KiPI simulates it
  from the layout. A HyperLynx model's ESL with "includes mounting" counts it twice.
* **`rated_v`, `kept_at_rated_pct`:** the voltage rating and, from the maker's DC-bias
  curve, the share of capacitance left at the rated voltage (often 30–50 %; smaller
  cases and higher-CV parts keep less). Leave `rated_v: null` for C0G, polymer, tantalum
  and electrolytic parts. If the maker's tool gives the effective capacitance at the
  rail's voltage, you can instead enter that as `capacitance_f` with `rated_v: null`.
* **`dielectric`, `aging_pct_per_decade`:** from the part number (X5R, X7R...). Aging
  rate from the datasheet if given; typical: X7R 2, X5R 3, Y5V 7, C0G 0. Leave
  `dielectric: ""` for non-ceramic parts.
* **`mfg_tolerance_pct`:** from the tolerance letter or datasheet.
* **Best:** the maker's SPICE model ([§8](#8-spice-models)), which follows the curve better than a series RLC.

## 10. AC: probes and targets (`probes`)

A probe is where the PDN impedance is looked into: a device's supply and ground pins.

```yaml
probes:
  - name: U1 VCCINT                         # required
    rail:   {ref: U1, net: +1V0, pins: []}  # required
    ground: {ref: U1, net: GND, pins: []}   # required
    target_ohm: 0.0125         # flat target, Ω
    target_hz: 2.0e6           # ...up to this frequency
    step_a: 1.2                # load step, A (for the transient estimate)
    slew_a_per_us: 2.4         # its slew rate, A/µs
    target_custom: false       # true: use target_points instead of the flat target
    target_points: []          # [[f_hz, z_ohm], ...], log-log straight lines
```

### 10.1 Working out the target

KiPI uses the standard target-impedance method (Smith et al., 1999):

```
V_ac      = the AC share of the tolerance, V
            (the tighter side of the load's tolerance, less the VRM's DC accuracy
             and the DC drop, or the datasheet's AC/noise limit directly)
Z_target  = V_ac / I_step
t_rise    = I_step / slew
f_target  = 1 / (π × t_rise)
```

Example: a 1.0 V rail, ±3 % total, VRM accuracy ±1 %, DC drop 5 mV → V_ac = 30 − 10 −
5 = 15 mV; a 1.2 A step at 2.4 A/µs → Z_target = 12.5 mΩ, t_rise = 0.5 µs,
f_target ≈ 640 kHz.

* **`step_a`:** the largest current change the device makes quickly: the vendor's
  transient spec, or about half the rail's maximum current (from no load to typical
  activity) when none is given. Say that it is an estimate.
* **`slew_a_per_us`:** the vendor's slew spec; otherwise estimate from the clock that
  gates the step (a step over a few clock cycles).
* **Target above `f_target`:** many vendors give a mask (impedance rising with
  frequency above a corner), or say the package and die take over above some frequency
  (often 10–100 MHz). Use `target_custom: true` with `target_points` for that.
* The target is judged only **above the VRM's `bandwidth_khz`**; below it the loop
  holds the rail.

### 10.2 Package models (`packages`)

A device's package PI model as an N-port Touchstone file (`.sNp`), on board part `ref`:

```yaml
packages:
  - name: U1 package
    ref: U1
    file: u1_pkg.s4p            # for the user to see
    n_ports: 4                  # needed for Touchstone 1 files
    touchstone: |               # the whole file's text
      ...
    ports:
      - {number: 1, name: VCC_PCB, role: pcb, net: +1V0, pins: [], ground_net: GND, ground_pins: []}
      - {number: 2, name: VCC_DIE, role: die, net: +1V0, ground_net: GND}
      - {number: 3, role: open}
      - {number: 4, role: short}
```

`role` is `pcb` (connects to the board at the part's pins on `net`/`ground_net`), `die`
(a probe point), `open` or `short`. A probe on a die port sets `package: U1 package` and
`die_port: 2`, with `rail`/`ground` on the package part's pins on that port's nets.
Prefer letting the user import packages in the GUI: the file can be large.

### 10.3 AC settings (`ac`)

Defaults suit most boards; change only what the user asks for.

| Key | Default | Meaning |
|---|---|---|
| `f_start_hz`, `f_stop_hz` | 1e3, 300e6 | sweep range |
| `points_per_decade` | 250 | plotted points |
| `field_points_per_decade` | 20 | copper solves per decade (0 = every point, slow) |
| `max_edge_mm`, `min_edge_mm`, `grading` | 1.0, 0.03, 0.3 | AC mesh |
| `grade_near_rail_only`, `coarsen_far`, `far_max_edge_mm` | true, true, 5.0 | mesh economies |
| `loss_tangent`, `default_er` | 0.02, 4.3 | dielectric where the stackup has none |
| `dc_bias`, `mfg_tolerance`, `aging`, `aging_hours` | true, false, false, 87600 | capacitor derating switches |
| `temperature`, `temperature_c` | `none`, 25 | `none`, `fixed` (all at `temperature_c`) or `thermal` (last DC thermal solve) |
| `rail`, `ground` | "" | last solved rail (a VRM name) and ground net |
| `report_format` | `html` | `html` or `pdf` |

## 11. Other DC settings

```yaml
via_current_limit_a: 1.0     # vias above this FAIL; null = no limit
report_format: html          # html or pdf
settings:                    # DC mesh and copper
  max_edge_mm: 0.5           # smaller = more accurate, slower
  min_edge_mm: 0.02
  grading: 0.2
  min_angle_deg: 28.0
  rho_ohm_mm: 1.724e-05      # copper at 20 °C
  tcr_per_c: 0.00393
  rho_by_layer: {}           # e.g. {In1.Cu: 1.9e-05}
  large_pads_as_copper: false
  via_rules:                 # first match wins
    - {kind: micro, plating_mm: 0.012}
    - {kind: through, plating_mm: 0.020, fill: nonconductive}
    - {kind: pth, plating_mm: 0.020}
    - {kind: any, plating_mm: 0.020}
thermal:
  enabled: false             # electro-thermal co-simulation
  ambient_c: 25.0
  airflow_m_s: 0.0
  iterations: 3
  component_heat: false      # loads' and regulators' losses heat the board
  max_temp_c: null           # PASS/FAIL limits
  max_rise_c: null
  edges: []                  # [{name, temp_c, width_mm, points: [[x, y], ...]}] KiCad mm
stackup: null                # leave null: the user edits it in the Stackup window
```

* **Via current limit:** a placeholder of 1 A suits a ~0.3 mm through via. Scale from
  IPC-2152 for the board's via sizes if the user asks for a real limit.
* **Via rules:** `kind` is `through`, `blind`, `buried`, `blind_buried`, `micro`, `pth`
  (component holes) or `any`, with optional `drill_min_mm`/`drill_max_mm`. `fill` is
  `nonconductive`, `copper` or `conductive` (then `fill_rho_ohm_mm`). Defaults are
  IPC-6012 Class 2; use the fabricator's figures if the user has them (Class 3 is
  0.025 mm for through vias).
* **Thermal:** set `ambient_c` and `airflow_m_s` to the product's environment;
  `component_heat: true` to add the parts' dissipation. Edge `points` are board
  coordinates in KiCad's mm (y pointing down).
* **Stackup:** keep `null`. It only holds the user's overrides from the Stackup window
  and must match the board's layer count exactly.

## 12. Coupled Noise (`aggressors`, `victims`, `noise`)

An **aggressor** is a switching VRM (`kind: smps`) as a noise source; **victims** are
signal nets it couples onto. Capacitors named here should also have `caps` models.

```yaml
aggressors:
  - name: U5 buck
    vrm: U5 3V3 buck          # the smps VRM's name
    topology: auto            # auto, buck or boost
    fsw_hz: 2.2e6             # switching frequency
    rise_s: 2.0e-9            # switch-node edges, 0-100 %
    fall_s: 2.0e-9
    vin_v: null               # null: from the input rail
    duty: null                # null: from the voltages and losses
    load_a: null              # null: the DC loads on the output rail
    ripple_probes: []         # AC probe names to show this aggressor's ripple at
    min_ring_zeta: 0.05
    soft_edge_zeta: 0.5
    phases:
      - inductor: L5
        inductance_h: 2.2e-6
        dcr_ohm: 0.03
        switch_net: SW5
        high_side: {ref: U5, net: VIN, pins: []}   # buck: VIN pins; boost: output pins
        low_side:  {ref: U5, net: GND, pins: []}   # power ground pins
        input_caps: [C30, C31]
        output_caps: [C40, C41, C42]
        coss_f: 3.0e-10       # null: 200 pF default
        qrr_c: null           # null: 5 nC default; 0 for Schottky / GaN
        rds_on_hs_ohm: null
        rds_on_ls_ohm: null
        package_l_h: 0.0
        inductor_axis: vertical    # vertical, along or across
        inductor_shielded: true
victims:
  - net: I2C_SDA              # required
    preset: open_drain        # cmos, open_drain, series, parallel, lvds, analog, hiz, custom
    driver:   {ref: U8, net: I2C_SDA, pins: ['5']}
    receiver: {ref: U9, net: I2C_SDA, pins: ['2']}
    logic_v: 3.3
    driver_ohm: 4700          # the file does not apply the preset: write its values
    driver_low_ohm: 20
    receiver_ohm: 1.0e6
    receiver_pf: 5.0
    termination_ohm: null
    noise_margin_v: null      # null: from the JESD8 logic levels of logic_v
noise:
  aggressor: U5 buck
  board_model: true
  scan: false                 # true: also scan nets within scan_radius_mm
  scan_radius_mm: 10.0
  scan_top_n: 10
```

From the datasheets:

* **`fsw_hz`:** the switching frequency the design sets (RT resistor, or the part's
  fixed frequency).
* **`rise_s`/`fall_s`:** switch-node rise/fall times from the datasheet's electrical
  characteristics or switching waveforms; 1–5 ns is typical for integrated bucks, 5–20 ns
  for controllers with external FETs.
* **`inductance_h`, `dcr_ohm`:** the inductor's datasheet (nominal L, DCR max).
  `inductor_shielded`: false for unshielded drum cores. `inductor_axis`: `vertical` for
  flat SMD power inductors.
* **`coss_f`:** the switch's output capacitance (Coss) at the input voltage; for a
  discrete design, the low-side FET's Coss plus the high-side's.
* **`qrr_c`:** the low-side FET body diode's Qrr (buck), or 0 for Schottky or GaN.
* **`rds_on_*`:** RDS(on) of the high- and low-side switches.
* **`package_l_h`:** the hot-loop inductance inside the package, when the datasheet
  gives it.
* **Victim `preset`:** pick from the driver type: `cmos` for push-pull logic,
  `open_drain` for I²C and other pulled-up lines (set `driver_ohm` to the pull-up),
  `series` for series-terminated lines, `parallel` for 50 Ω parallel-terminated ones,
  `lvds` for one leg of a differential pair, `analog` for a high-impedance analog input,
  `hiz` for undriven or unknown, `custom` to set every value. `logic_v` is the I/O
  supply voltage (1.2 to 5 V use JESD8 levels).
* **Victim values:** reading the file does **not** fill in a preset's values (only
  choosing it in the GUI does), so write them out. Without them the defaults are the
  `cmos` ones. Each preset's values:

  | `preset` | `driver_ohm` | `driver_low_ohm` | `receiver_ohm` | `receiver_pf` | `termination_ohm` | margin |
  |---|---|---|---|---|---|---|
  | `cmos` | 33 | null | 1e6 | 3 | null | logic levels |
  | `open_drain` | 4700 (the pull-up) | 20 | 1e6 | 5 | null | logic levels |
  | `series` | 50 | null | 1e6 | 3 | null | logic levels |
  | `parallel` | 25 | null | 1e6 | 3 | 50 | logic levels |
  | `lvds` | 50 | null | 1e6 | 3 | 50 | 0.1 V (preset) |
  | `analog` | 1000 | null | 1e7 | 5 | null | 0.01 V (preset) |
  | `hiz` | 1e6 | null | 1e6 | 5 | null | logic levels, undriven |

  Replace them with the real ones where you know them: the pull-up resistor, the
  series resistor plus the driver's output impedance (IBIS or datasheet), the receiver's
  input capacitance.

## 13. Load model files (`.kipi-load.yml`)

A load model holds what **one part** draws from each of its supplies, so the same part
can be modelled once and applied to every copy of it, on any board. The user applies it
in **Loads → Model ▾**: it adds or updates the loads (and AC probe targets) on the parts
they pick. Write one when a board has several copies of a part or the user wants a
reusable library; otherwise put the loads straight into the setup.

```yaml
kipi_load_model: 1                       # required: marks the file as a load model
part: XC7A35T-1CSG324C                   # what it models (free text)
supplies:                                # one per supply rail of the part
  - name: VCCINT                         # required
    pins: [F7, F9, H7]                   # supply pins, optional (quoted if numeric)
    ground_pins: [A1, A10]               # optional
    current_a: 1.2                       # or pin_groups
    pin_groups: [{name: core, pins: [F7, F9], current_a: 0.8}]
    tolerance: {min: -3, max: 3, unit: "%"}          # unit: V, ±V or %
    dc_tolerance: {min: -1.5, max: 1.5, unit: "%"}   # optional DC share
    ac_tolerance: {min: -0.03, max: 0.03, unit: "±V"} # optional AC share: ±V or %
    target: {ohm: 0.01, up_to_hz: 50.0e6}            # or {points: [[hz, ohm], ...]}
    load_step: {step_a: 0.6, slew_a_per_us: 5}
```

Every key but `name` is optional, and only those given are applied. The values follow
[§6](#6-loads-loads) and [§10](#10-ac-probes-and-targets-probes); a supply with a
`load_step` but no `target` gets its target worked out as the target calculator does.
Pins make the model usable on any copy of the part; without them, the user picks the
pins. KiPI also reads HyperLynx PI models (`.hlpimodel`) as load models.

## 14. Capacitor model files

One capacitor model in a YAML file named after it (e.g. `GRM188R61A226ME15.yml`), to
reuse it between boards: **Capacitors → Import…** adds it with no parts ticked.

```yaml
kind: kipi-capacitor-model       # required
format: 1
name: GRM188R61A226ME15          # required
capacitance_f: 22.0e-6
esl_h: 0.5e-9
esr_ohm: 0.003
rated_v: 10
kept_at_rated_pct: 25
dielectric: X5R
aging_pct_per_decade: 3.0
mfg_tolerance_pct: 20
spice: null                      # or a SPICE block (§8)
```

The keys are those of a `caps` entry ([§9](#9-ac-capacitor-models-caps)) without `refs`.

## 15. Scripts

KiPI's command line ([docs/cli.html](https://drewsum.github.io/KiPI/cli.html)) does what
these scripts do, and solves:

```sh
kipi inventory MyBoard.kicad_pcb [--json]     # §15.1: parts, nets and pads
kipi check MyBoard.kicad_pcb [--json]         # §15.2, plus the AC and noise checks
kipi describe MyBoard.kicad_pcb [--json]      # what the setup holds: VRM, aggressor names
kipi dc solve MyBoard.kicad_pcb --json        # results, report and verdicts
kipi ac solve MyBoard.kicad_pcb --all --json
kipi noise solve MyBoard.kicad_pcb --all --json
```

It never writes the setup file. The `kipi` command comes from
`python kipi_launcher.py --install-cli` or `pip install .`; otherwise run
`python -m kipi ...` with KiPI's Python, as below. Exit codes: 0 everything judged
passes, 1 something fails (`check`: problems found), 2 an input cannot be read, 3 a solve
cannot run.

Run these scripts with a Python that has KiPI's packages: KiPI's environment
(`~/.local/share/kipi/venv/bin/python` on Linux,
`~/Library/Application Support/KiPI/venv/bin/python` on macOS,
`%LOCALAPPDATA%\KiPI\venv\Scripts\python.exe` on Windows), or any Python 3.10–3.13
after `pip install -r requirements-standalone.txt`. Run them from the KiPI folder, or
set `PYTHONPATH` to it.

### 15.1 Board inventory

Lists every footprint with its value and nets, then every net with each part's pads on
it: everything you need to write pin references.

```python
# inventory.py <board file>
import sys
from collections import defaultdict
from kipi.sources.registry import open_board

snap = open_board(sys.argv[1]).load()
pads = {p.id: p for p in snap.pads}
print("Copper layers:", [c.name for c in snap.stackup.copper])
by_net = defaultdict(lambda: defaultdict(list))
for p in snap.pads:
    if p.net and p.footprint:
        by_net[p.net][p.footprint].append(p.number)
for fp in sorted(snap.footprints, key=lambda f: f.reference):
    nets = sorted({pads[i].net for i in fp.pad_ids if i in pads and pads[i].net})
    print(f"{fp.reference:8} {fp.value:20} {fp.footprint:45} nets={nets}")
for net in sorted(by_net):
    print(net, {ref: pins for ref, pins in sorted(by_net[net].items())})
```

A `.kicad_pcb` must have its zones filled and saved in KiCad first.

### 15.2 Validate a setup

Runs KiPI's own checks (the ones that stop a solve) and checks every reference, net and
pad against the board.

```python
# check_setup.py <setup.kipi-setup.yml> [board file]
import sys
from kipi.dc.pi.model import PISetup, validate
from kipi.sources.registry import open_board

setup = PISetup.load(sys.argv[1])
errors = validate(setup)
if len(sys.argv) > 2:
    snap = open_board(sys.argv[2]).load()
    nets = {n.name for n in snap.nets}
    pads = {(p.footprint, p.net, p.number) for p in snap.pads}
    refs = {f.reference for f in snap.footprints}
    errors += [f"net {n!r} is not on the board" for n in setup.pin_nets() if n not in nets]
    errors += [f"reference {r!r} is not on the board" for r in setup.part_refs()
               if r not in refs]

    def check(r, where):
        if r is None:
            return
        on_net = {num for fp, net, num in pads if fp == r.ref and net == r.net}
        if not on_net:
            errors.append(f"{where}: {r.ref} has no pads on {r.net}")
        errors.extend(f"{where}: {r.ref} pad {p} is not on {r.net}"
                      for p in r.pins if p not in on_net)

    for v in setup.vrms:
        for r in v.pin_refs():
            check(r, f"VRM {v.name}")
    for ld in setup.loads:
        check(ld.supply, f"Load {ld.name}")
        check(ld.ground, f"Load {ld.name}")
    for k in setup.links:
        for r in k.sides:
            check(r, f"Series link {k.name}")
    for p in setup.probes:
        if not p.on_die:
            check(p.rail, f"Probe {p.name}")
            check(p.ground, f"Probe {p.name}")
    used = setup.pin_nets()
    if setup.nets is not None:
        errors += [f"net {n!r} is used but not in nets" for n in sorted(used - set(setup.nets))]
print("\n".join(errors) or "OK")
```

You can also build or change a setup in Python (`PISetup.load`, edit the dataclasses,
`setup.save(path)`), which writes every key in KiPI's own layout.

## 16. Checklist and common mistakes

- [ ] Every rail has exactly one VRM; every regulator has `input` pins on a rail that
      has a VRM; the tree has no loops.
- [ ] Downstream regulators are VRMs, not loads.
- [ ] A switcher's `output` is the inductor's output pad, not the SW pin.
- [ ] Ground is solved only if a `source` VRM has `ground` pins on it. Loads and
      regulators that should return current through the copper have `ground` pins.
- [ ] Two nets joined by a part (ferrite, 0 Ω, sense resistor) have a series link;
      otherwise the downstream net has no VRM and fails validation.
- [ ] Analog ground joined to GND by a net tie or 0 Ω: a series link between the two
      ground nets.
- [ ] Pad numbers are quoted strings; refs and nets match the board's case exactly.
- [ ] Every used net is in `nets`.
- [ ] Load currents are worst-case maximums with a stated source; tolerances come from
      Recommended Operating Conditions.
- [ ] Capacitor ESL is the part's own, not mounted; models are split by case size.
- [ ] Every VRM on a rail to be AC-solved has `bandwidth_khz`.
- [ ] `kipi check` (or `check_setup.py`) prints `OK`.
- [ ] Your reply lists every value you estimated.

## 17. Complete example

A 12 V input, a 4-phase 0.9 V / 40 A buck and its load, with decoupling and an AC probe:
[`examples/multiphase_buck/multiphase_buck.kipi-setup.yml`](examples/multiphase_buck/multiphase_buck.kipi-setup.yml)
on the board snapshot
[`multiphase_buck.kipi.json.gz`](examples/multiphase_buck). The setups in
[`examples/validation`](examples/validation) cover series links and ferrites
(`ac_ferrite`, `power_chain`), decoupling (`ac_decap`) and Coupled Noise
(`coupled_noise`). Those files were saved by older versions of KiPI and may hold
legacy keys (`tolerance_pct`, `plating_mm`, `load_power`) that KiPI still reads; write
the current keys described above.
