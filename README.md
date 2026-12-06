# ds2kicad
 
**Convert DesignSpark PCB 8.x schematics and boards into editable KiCad projects.**
 
ds2kicad reads DesignSpark `.sch` and `.pcb` files directly and writes a complete KiCad project: schematic, board, symbol and footprint libraries, and project files. It has no dependence on DesignSpark itself, and the result can be checked against the original design's fab Gerbers.

 
```
$ python3 -m ds2kicad Leaf_VCU_V1.sch Leaf_VCU_V1.pcb -o kicad --verify gerbers/
board: 101 footprints, 184 nets, 1221 tracks, 149 vias -> kicad/Leaf_VCU_V1.kicad_pcb
       plane zones filled with KiCad pcbnew
schematic: 150 symbols, 594 wires, 145 labels -> kicad/Leaf_VCU_V1.kicad_sch
project: kicad/Leaf_VCU_V1.kicad_pro
verify against gerbers/:
  paste pads: 356 checked, 0 mismatched
  top copper: matches (largest difference 0.000 mm2)
  bottom copper: matches (largest difference 0.000 mm2)
  plane Leaf_VCU_V1 - +5Vcc Plane (Powerplane).gbr -> +5Vcc_Plane: all 213 holes/vias agree
  plane Leaf_VCU_V1 - GND Plane (Powerplane).gbr -> GND_Plane: all 213 holes/vias agree
report: file versions 21000, no recoveries, no unknown values, consistency checks passed
```
 
## Contents
 
- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Usage](#usage)
- [Output](#output)
- [Checking a conversion](#checking-a-conversion)
- [Files it has not seen before](#files-it-has-not-seen-before)
- [Limitations](#limitations)
- [Development and testing](#development-and-testing)
- [Reporting a file that fails](#reporting-a-file-that-fails)
- [Acknowledgements](#acknowledgements)
 
## Features
 
**Board**
- Copper layers in DesignSpark's stack order. Plane layers and copper pours become filled KiCad zones.
- Board outline, including arcs.
- Footprints with their pads:
  - shapes: round, square, rectangle, oblong and octagon;
  - drills, including NPTH;
  - pads whose style was changed on the board.
- Tracks with per-segment widths, and vias.
- Mounting holes and other board-level pads become board-only footprints.
- Silkscreen goes to F.SilkS and documentation graphics to F.Fab. Footprint and board text keep their positions, and multi-line text converts.
- Every pad, track, via and zone keeps its net. Net names match what KiCad's schematic generates, so **Update PCB from Schematic** has nothing to change.
 
**Schematic**
- Symbols with their original graphics, pin names and pin numbers. Rotation and mirroring are kept.
- Pin numbers come from DesignSpark's gate maps, so schematic-to-board parity holds.
- Power symbols become KiCad power symbols.
- Wires, junctions and net labels convert. Labels are added where DesignSpark joins net fragments by name only.
- Unconnected pins get no-connect flags.
- Reference, value and attribute fields convert, as do free text and frames.
 
**Safety**
- Automatic recovery from small format changes, with every change reported.
- Consistency checks on everything decoded.
- A check that KiCad can open the files it wrote.
- Refuses to convert a file it can't fully decode, and diagnostic output explaining why.
 
## Requirements
 
| Needed for | Requirement |
|---|---|
| Conversion | Python 3.8 or later. No third-party packages. |
| Net naming, zone filling, output load check | KiCad's `kicad-cli` and the `pcbnew` Python module (both ship with KiCad) |
| `--verify` | numpy, scipy, Pillow |
 
The output targets KiCad 9 (tested with 9.0.9). Older KiCad versions have not been tested.
 
Without KiCad installed the conversion still works. The board's nets keep their DesignSpark names, and zones are left unfilled: press **B** in the PCB editor to fill them.
 
## Installation
 
```
git clone https://github.com/TinkerGear/ds2kicad.git
cd ds2kicad
pip install numpy scipy pillow     # only if you want --verify
```
 
Run it from the repository folder with `python3 -m ds2kicad`.
 
On Windows and macOS, use the Python that comes with KiCad so the `pcbnew` module is available:
- **Windows:** `"C:\Program Files\KiCad\9.0\bin\python.exe" -m ds2kicad ...`
- **macOS:** `/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3 -m ds2kicad ...`
 
## Usage
 
```
python3 -m ds2kicad [Design.sch] [Design.pcb] -o OUTDIR [options]
```
 
Give the schematic, the board, or both. With both, the board's nets are named from the schematic, and the footprints are linked to the schematic symbols.
 
| Option | Effect |
|---|---|
| `-o DIR` | Output folder (created if needed; default `./kicad`) |
| `-n NAME` | Project name (default: the input file name) |
| `--verify DIR` | Compare the result with the original DesignSpark Gerbers in DIR (see below) |
| `--report FILE` | Write everything the converter guessed, recovered or skipped, as JSON |
| `--strict` | Exit with status 2 if the report lists any problem |
| `--no-recover` | Don't attempt automatic layout recovery |
| `--partial` | If a file can't be decoded to its end, convert the objects that were read completely. The output is marked incomplete. |
| `--no-fill` | Don't fill copper zones |
 
Exit status: 0 on success, 1 if the file couldn't be converted, 2 for `--strict` with problems, 3 if `--verify` found differences.
 
## Output
 
| File | Contents |
|---|---|
| `<name>.kicad_sch` | One-sheet schematic |
| `<name>.kicad_pcb` | Board |
| `DesignSpark.kicad_sym` | Symbol library pulled out of the design |
| `DesignSpark.pretty/` | Footprint library pulled out of the design |
| `sym-lib-table`, `fp-lib-table`, `<name>.kicad_pro` | Project files pointing at those libraries, with the design's clearance and track rules |
| `<name>_decode_diagnostic.txt` | Only when a file couldn't be decoded: where and why it stopped |
 
Open `<name>.kicad_pro` in KiCad.
 
## Checking a conversion
 
Most DesignSpark projects ship with fab Gerbers. `--verify` compares the converted board against them:
 
- **Paste pads:** every pad's position and size against the paste layer. DesignSpark shrinks paste by 6 mil, and the check allows for that.
- **Outer copper:** both layers are rasterized at 25 um and compared within 0.05 mm. The board outline DesignSpark plots onto copper layers is ignored. Boards with copper pours are compared with the pours removed, because KiCad and DesignSpark fill pours differently.
- **Inner planes:** for every plated hole and via, whether it connects to each power plane, read from DesignSpark's negative plane plots (thermal relief or clearance).
 
The checks were tested against deliberately broken boards. A deleted track or via, a pad shrunk by 0.1 mm per side, and a pin disconnected from a plane are all caught. A size error smaller than about 0.1 mm per side may not be.
 
## Files it has not seen before
 
DesignSpark gives no format specification and no compatibility promise, so any file can hold a surprise. ds2kicad handles that in four layers.
 
1. **Automatic recovery.** When a file doesn't decode to its end, the converter searches for the format change that explains it:
   - bytes added to or removed from a field;
   - a field added, removed or moved;
   - an empty-looking field that really holds an object;
   - a class it has no handler for, skipped object by object.
 
   It keeps several explanations alive at once, and judges them by how far they get and whether the values they decode are plausible. A recovery is accepted only if it decodes the entire file, and every object reference holds a type seen in known-good files (`ds2kicad/field_types.json`). Every accepted change is printed under **CHECK THE OUTPUT**. When two explanations fit equally well but decode different content, the converter says **AMBIGUOUS**.
2. **Consistency checks** on every file: coordinates, rotations, sizes and names in range, owner links consistent, and reference types as expected.
3. **Unknown values.** Things the converter would otherwise default silently (pad shapes, layer names, text justification) are counted and reported.
4. **Refusal over guesswork.** A file that can't be decoded to its end isn't converted unless you pass `--partial`. Instead you get a diagnostic file with:
   - the failure point;
   - the last fields read;
   - a hex dump;
   - recovery's best partial explanation.

## Limitations
 
- **Big version jumps aren't recovered.** Recovery handles one or two changes per file. The jump from file version 21000 to 23000 made seven changes, including a moved field. Recovery finds the first few, and then the file is refused.
- **DesignSpark PCB 13 isn't supported.** It writes format version 29002, which this decoder has never seen.
- **Some features are untested,** because the reference designs don't use them: multi-gate parts, bottom-side components, multiple schematic sheets and dimensions. Seven files from other authors are refused because of variants in gate maps, symbol instances and free text that aren't understood yet.
- **Pad shape code 3 is unidentified.** The evidence points to an oval pad. It converts as a rounded rectangle and is reported.
- **Some settings are skipped:** design rule sets beyond basic clearances, net classes, grids and the DesignSpark defaults block.
- **Text width differs slightly.** Text uses KiCad's stroke font, so its width differs a little from DesignSpark's.
- **Copper pours are refilled by KiCad.** Their outline matches DesignSpark's, but the fill follows KiCad's rules, so small details such as narrow necks and thermal spokes can differ.
 
## Development and testing
 
```
tests/make_corpus.py REPOS CORPUS   # build the 15-design reference set from clones of damienmaguire's repos
tests/regress.py CORPUS             # convert every design, run every check, compare with tests/baseline.json
tests/mutate.py FILE...             # simulate format changes and test recovery (--cross: read with other versions' layouts)
tests/survey.py FILE...             # decode many files and summarise version, recovery and consistency
tests/batch.py FOLDER...            # convert every file found and check KiCad opens each result
```
 
`regress.py` fails on any change from the baseline. Run it before committing. Use `--save-baseline` only when a change in output is intended and has been checked.
 
**Code layout:**
 
| Module | Role |
|---|---|
| `ds2kicad/archive.py` | MFC CArchive reader: object tags, field tracing, recovery hooks |
| `ds2kicad/schema.py` | One handler per DesignSpark class: the decoded layouts |
| `ds2kicad/loader.py` | OLE container, decoding, recovery and refusal policy |
| `ds2kicad/recovery.py` | Layout-change search |
| `ds2kicad/invariants.py` | Consistency checks |
| `ds2kicad/report.py` | Conversion report |
| `ds2kicad/pcb.py`, `ds2kicad/sch.py` | KiCad board and schematic writers |
| `ds2kicad/verify/` | Gerber rasterizer and the `--verify` checks |
 
## Reporting a file that fails
 
Please open an issue and attach:
 
1. the `*_decode_diagnostic.txt` file, or the `--report` JSON if it converted with warnings;
2. the DesignSpark version that saved the file;
3. if you can share it, the `.sch`/`.pcb` file and its Gerbers.
 
A diagnostic alone is often enough to add support: it shows where decoding stopped and what recovery thought had changed.

## Acknowledgements
 
The reference designs come from [Damien Maguire](https://github.com/damienmaguire)'s open-source EV hardware. Additional test files came from public repositories by helioz2000, boggybrn, ArribasRaul and Chirrrag17.
 
DesignSpark is a trademark of RS Group. This project isn't affiliated with or endorsed by RS Group.
 
## License

ds2kicad is free software, licensed the same way as KiCad: under the [GNU General Public License, version 3 or (at your option) any later version](LICENSE) (SPDX: `GPL-3.0-or-later`).

```
This program is free software: you can redistribute it and/or modify it under the terms of
the GNU General Public License as published by the Free Software Foundation, either
version 3 of the License, or (at your option) any later version.
 
This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
See the GNU General Public License for more details.
```
 
The full license text is in [LICENSE](LICENSE).
 
**Your converted designs are not covered by this license.** The KiCad projects ds2kicad produces belong to whoever owns the original DesignSpark design, under that design's own license. Running the tool on a design doesn't change its license.
 
**Contributions** are accepted under the same license, GPL-3.0-or-later.
