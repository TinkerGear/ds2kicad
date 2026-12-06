"""Build the regression corpus from clones of damienmaguire's repositories.

usage: python3 tests/make_corpus.py REPOS_DIR CORPUS_DIR

REPOS_DIR must contain clones of Tesla-Model-3-Charger, Tesla-Model-3-Drive-Unit, Tesla-Charger,
Nissan-Leaf-Inverter-Controller, Tesla-Drive-Unit and Tesla-Model-3-Battery-BMS.  Each design gets a
folder with its .sch/.pcb and the Gerbers from its plot zip, and manifest.json names the Gerbers
tests/regress.py should use.
"""
import json, os, shutil, sys, zipfile

DESIGNS = {
    # name: (design path without extension, plot zip or Gerber folder, repository)
    'M3_PCSController_V1': ('Tesla-Model-3-Charger/Controller/M3_PCSController_V1', None, 'Tesla-Model-3-Charger'),
    'Tesla_M3_RDU_V2': ('Tesla-Model-3-Drive-Unit/Hardware/V2/Tesla_M3_RDU_V2', None, 'Tesla-Model-3-Drive-Unit'),
    'Charger_Gen2_V1': ('Tesla-Charger/Charger_Gen2_V1', 'Tesla-Charger/Plots_Charger_G2V1.zip', 'Tesla-Charger'),
    'Charger_Gen2_V2': ('Tesla-Charger/Charger_Gen2_V2', 'Tesla-Charger/Plots_TeslaCharger_Gen2_V2.zip', 'Tesla-Charger'),
    'Charger_Gen2_V3': ('Tesla-Charger/Charger_Gen2_V3', 'Tesla-Charger/Plots_Gen2_Charger_V3.zip', 'Tesla-Charger'),
    'Charger_Gen2_V4': ('Tesla-Charger/LogicBoardV4/Charger_Gen2_V4', 'Tesla-Charger/LogicBoardV4/Plots_Gen2_charger_V4.zip', 'Tesla-Charger'),
    'Charger_Gen2_V5': ('Tesla-Charger/V5/Charger_Gen2_V5', 'Tesla-Charger/V5/Plots_Gen2_chg_V5.zip', 'Tesla-Charger'),
    'Leaf_VCU_V1': ('Nissan-Leaf-Inverter-Controller/Leaf_VCU_V1', 'Nissan-Leaf-Inverter-Controller/Plots_Leaf_VCU_v1.zip', 'Nissan-Leaf-Inverter-Controller'),
    'Tesla_V1': ('Tesla-Drive-Unit/Tesla_V1', None, 'Tesla-Drive-Unit'),
    'Tesla_V2': ('Tesla-Drive-Unit/Tesla_V2', 'Tesla-Drive-Unit/Plots_Tesla_LDU_v2.zip', 'Tesla-Drive-Unit'),
    'Tesla_V3': ('Tesla-Drive-Unit/Tesla_V3', 'Tesla-Drive-Unit/Plots_Tesla_LDU_V3.zip', 'Tesla-Drive-Unit'),
    'Tesla_V4a': ('Tesla-Drive-Unit/V4A/Tesla_V4a', 'Tesla-Drive-Unit/V4A/Plots_LDUV4a.zip', 'Tesla-Drive-Unit'),
    'Tesla_V4B': ('Tesla-Drive-Unit/V4b/Tesla_V4B', 'Tesla-Drive-Unit/V4b/Plots_LDU_V4B.zip', 'Tesla-Drive-Unit'),
    'batman_test_v1': ('Tesla-Model-3-Battery-BMS/Hardware/Batman_Breakout/batman_test_v1',
                       'Tesla-Model-3-Battery-BMS/Hardware/Batman_Breakout/Plots_batman_test_V1a.zip', 'Tesla-Model-3-Battery-BMS'),
    'M3_spi_decoder_v1': ('Tesla-Model-3-Battery-BMS/ISO_SPI_Decoder/M3_spi_decoder_v1',
                          'Tesla-Model-3-Battery-BMS/ISO_SPI_Decoder/Plots.zip', 'Tesla-Model-3-Battery-BMS'),
}


def find_plots(repos, design):
    """PCS controller and RDU keep their Gerbers in a zip next to the design: find it by name."""
    folder = os.path.dirname(os.path.join(repos, design))
    stem = os.path.basename(design)
    for f in os.listdir(folder):
        if f.lower().endswith('.zip'):
            with zipfile.ZipFile(os.path.join(folder, f)) as z:
                if any(n.endswith(stem + ' - Top Copper.gbr') for n in z.namelist()):
                    return os.path.join(folder, f)
    return None


def main():
    repos, corpus = sys.argv[1:3]
    os.makedirs(corpus, exist_ok=True)
    man = {}
    for name, (design, plots, repo) in DESIGNS.items():
        src = os.path.join(repos, design)
        if not os.path.exists(src + '.pcb'):
            print('missing %s.pcb - skipped' % src)
            continue
        d = os.path.join(corpus, name)
        os.makedirs(os.path.join(d, 'gerbers'), exist_ok=True)
        shutil.copy(src + '.sch', os.path.join(d, name + '.sch'))
        shutil.copy(src + '.pcb', os.path.join(d, name + '.pcb'))
        zp = os.path.join(repos, plots) if plots else find_plots(repos, design)
        if zp and os.path.exists(zp):
            with zipfile.ZipFile(zp) as z:
                for n in z.namelist():
                    if n.lower().endswith('.gbr'):
                        open(os.path.join(d, 'gerbers', os.path.basename(n)), 'wb').write(z.read(n))
        gs = os.listdir(os.path.join(d, 'gerbers'))
        pick = lambda pat: next((x for x in gs if pat in x), None)
        man[name] = {'repo': repo, 'top_copper': pick(' - Top Copper.gbr'), 'bottom_copper': pick(' - Bottom Copper.gbr'),
                     'top_paste': next((x for x in gs if 'Top' in x and 'Paste' in x), None),
                     'planes': sorted(x for x in gs if 'plane' in x.lower() and 'Paste' not in x),
                     'signal_only': name == 'M3_spi_decoder_v1'}
        print('%-22s gerbers: %s' % (name, 'yes' if man[name]['top_copper'] else 'none'))
    json.dump(man, open(os.path.join(corpus, 'manifest.json'), 'w'), indent=1)


if __name__ == '__main__':
    main()
