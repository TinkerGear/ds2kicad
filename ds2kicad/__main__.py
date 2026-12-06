import argparse, json, os, sys
from .loader import Design, DecodeError
from .report import R
from .pcb import PcbWriter
from .sch import SchWriter


def kicad_netlist_names(schpath, P):
    """Ask kicad-cli how it names each net so the board matches 'Update PCB from Schematic'."""
    import re, shutil, subprocess, tempfile
    cli = shutil.which('kicad-cli')
    if not cli:
        return {}
    tmp = tempfile.mktemp(suffix='.net')
    try:
        subprocess.run([cli, 'sch', 'export', 'netlist', '--format', 'kicadsexpr', schpath, '-o', tmp],
                       check=True, capture_output=True)
        txt = open(tmp).read()
    except Exception:
        return {}
    pin2net = {}
    for m in re.finditer(r'\(net \(code "?\d+"?\) \(name "((?:[^"\\]|\\.)*)"\)(.*?)(?=\(net \(code|\Z)', txt, re.S):
        for n in re.finditer(r'\(node \(ref "([^"]+)"\) \(pin "([^"]+)"', m.group(2)):
            pin2net[(n.group(1), n.group(2))] = m.group(1).replace('\\"', '"')
    votes = {}
    nc = {}
    for si in P.of('CSymbolInstance'):
        for pi in si['pads']['items']:
            if pi.get('node') is None or pi['node'].get('net') is None:
                key = (si['comp']['name'], str(int.from_bytes(pi['pad']['t'][:4], 'little')))
                if pin2net.get(key, '').startswith('unconnected-'):
                    nc[key] = pin2net[key]
                continue
            key = (si['comp']['name'], str(int.from_bytes(pi['pad']['t'][:4], 'little')))
            if key in pin2net:
                votes.setdefault(pi['node']['net']['name'], set()).add(pin2net[key])
    out = {k: v.pop() for k, v in votes.items() if len(v) == 1}
    out['__nc__'] = nc
    return out


def main(argv=None):
    try:
        return _main(argv)
    except Exception as e:                       # a writer met data it does not understand
        import traceback
        diag = 'ds2kicad conversion failure\n\n%s\nreport so far:\n%s\n' % (
            traceback.format_exc(), json.dumps(R.to_json(), indent=1, default=str))
        path = os.path.abspath('ds2kicad_failure.txt')
        try:
            open(path, 'w').write(diag)
        except Exception:
            path = None
        print('error: conversion failed while writing KiCad files (%s: %s)' % (type(e).__name__, e), file=sys.stderr)
        if path:
            print('details were written to %s' % path, file=sys.stderr)
        return 1


def _main(argv=None):
    ap = argparse.ArgumentParser(prog='ds2kicad', description='Convert DesignSpark PCB (.sch/.pcb) to a KiCad project.')
    ap.add_argument('inputs', nargs='+', help='DesignSpark .sch and/or .pcb files of one design')
    ap.add_argument('-o', '--outdir', default='kicad', help='output directory (default ./kicad)')
    ap.add_argument('-n', '--name', help='project name (default: stem of the first input)')
    ap.add_argument('--no-fill', action='store_true', help='do not try to fill copper zones (needs KiCad pcbnew python)')
    ap.add_argument('--report', metavar='FILE', help='write the conversion report (guesses, recoveries, checks) as JSON')
    ap.add_argument('--strict', action='store_true', help='exit with status 2 if the report lists any problem')
    ap.add_argument('--no-recover', action='store_true', help='do not attempt automatic layout recovery')
    ap.add_argument('--partial', action='store_true',
                    help='if a file cannot be decoded to its end, convert what was read (output will be incomplete)')
    ap.add_argument('--verify', metavar='GERBER_DIR',
                    help='check the result against the original DesignSpark Gerbers in this folder')
    a = ap.parse_args(argv)
    R.reset()
    sch = pcb = None
    for p in a.inputs:
        ext = os.path.splitext(p)[1].lower()
        if ext == '.sch':
            sch = p
        elif ext == '.pcb':
            pcb = p
        else:
            ap.error('unknown input type: %s' % p)
    name = a.name or os.path.splitext(os.path.basename(a.inputs[0]))[0]
    os.makedirs(a.outdir, exist_ok=True)
    out = lambda f: os.path.join(a.outdir, f)
    P = S = None
    try:
        if pcb:
            P = Design(pcb, recover=not a.no_recover, partial=a.partial)
        if sch:
            S = Design(sch, recover=not a.no_recover, partial=a.partial)
    except DecodeError as e:
        diag = out(name + '_decode_diagnostic.txt')
        open(diag, 'w').write(e.diagnostic)
        print('error: %s' % e, file=sys.stderr)
        print('a diagnostic dump was written to %s; it is what is needed to add support for this file' % diag, file=sys.stderr)
        if a.report:
            json.dump(R.to_json(), open(a.report, 'w'), indent=1, default=str)
        return 1
    for D in (P, S):
        if D is not None and D.diagnostic:
            open(out(os.path.splitext(os.path.basename(D.path))[0] + '_decode_diagnostic.txt'), 'w').write(D.diagnostic)
    netmap = {}
    if S:
        sw = SchWriter(S, P, name, name)
        sw.write(out(name + '.kicad_sch'))
        netmap = sw.kicad_net_names()
        if P:
            netmap.update(kicad_netlist_names(out(name + '.kicad_sch'), P))
    if P:
        w = PcbWriter(P, name)
        rules = w.rules()
        w.ncnets = netmap.pop('__nc__', {})
        w.netmap = netmap
        w.write(out(name + '.kicad_pcb'))
        fps = w.write_library(out('DesignSpark.pretty'))
        print('board: %d footprints, %d nets, %d tracks, %d vias -> %s' % (
            len(P.of('CSymbolInstance')), len(w.nets) - 1, sum(len(t['segs']) - 1 for t in P.of('CTrack')),
            len(P.of('CVia')), out(name + '.kicad_pcb')))
        if not a.no_fill:
            try:
                import pcbnew
                b = pcbnew.LoadBoard(out(name + '.kicad_pcb'))
                if b is None:
                    raise RuntimeError('KiCad could not load the generated board')
                pcbnew.ZONE_FILLER(b).Fill(b.Zones())
                b.Save(out(name + '.kicad_pcb'))
                print('       plane zones filled with KiCad pcbnew')
            except ImportError:
                print('       (zones left unfilled - press B in the PCB editor)')
            except Exception as e:
                R.notes.append('OUTPUT: %s (%s)' % (e, out(name + '.kicad_pcb')))
    if S:
        w = sw
        w.write_library(out('DesignSpark.kicad_sym'))
        print('schematic: %d symbols, %d wires, %d labels -> %s' % (
            len(S.of('CSymbolInstance')), sum(len(t['segs']) - 1 for t in S.of('CTrack')),
            len(S.of('CNetName')), out(name + '.kicad_sch')))
    if P:
        open(out('fp-lib-table'), 'w').write(
            '(fp_lib_table\n  (version 7)\n  (lib (name "DesignSpark")(type "KiCad")(uri "${KIPRJMOD}/DesignSpark.pretty")(options "")(descr "Converted from DesignSpark"))\n)\n')
    if S:
        open(out('sym-lib-table'), 'w').write(
            '(sym_lib_table\n  (version 7)\n  (lib (name "DesignSpark")(type "KiCad")(uri "${KIPRJMOD}/DesignSpark.kicad_sym")(options "")(descr "Converted from DesignSpark"))\n)\n')
    pro = out(name + '.kicad_pro')
    data = {'meta': {'filename': name + '.kicad_pro', 'version': 1}}
    if P:
        ru = rules
        r4 = lambda v: round(v, 4)
        data['board'] = {'design_settings': {'rules': {
            'min_clearance': r4(ru['clearance']), 'min_track_width': r4(ru['track']),
            'min_via_diameter': r4(ru['via']), 'min_through_hole_diameter': r4(ru['hole']),
            'min_via_annular_width': r4(ru['annular']), 'min_copper_edge_clearance': 0.0,
            'min_hole_clearance': r4(ru['clearance']), 'min_hole_to_hole': 0.2,
            'min_text_height': 0.0, 'min_text_thickness': 0.0, 'min_silk_clearance': 0.0}}}
        data['net_settings'] = {'classes': [{'name': 'Default', 'clearance': r4(ru['clearance']),
                                             'track_width': r4(ru['track']), 'via_diameter': r4(ru['via']),
                                             'via_drill': r4(ru['via_drill']), 'wire_width': 6, 'bus_width': 12,
                                             'line_style': 0, 'pcb_color': 'rgba(0, 0, 0, 0.000)',
                                             'schematic_color': 'rgba(0, 0, 0, 0.000)',
                                             'diff_pair_gap': 0.25, 'diff_pair_width': 0.2, 'diff_pair_via_gap': 0.25,
                                             'microvia_diameter': 0.3, 'microvia_drill': 0.1, 'priority': 2147483647}],
                                'meta': {'version': 3}}
    json.dump(data, open(pro, 'w'), indent=2)
    print('project: ' + pro)
    rc = 0
    if a.verify and P is not None:
        rc = verify_against(a.verify, out, name, pcb, P)
    probs, info = R.problems(), R.info()
    for x in info:
        print('note: ' + x)
    if probs:
        print('CHECK THE OUTPUT - the converter met things it has not been tested on:')
        for x in probs:
            print('  - ' + x)
    else:
        print('report: file versions %s, no recoveries, no unknown values, consistency checks passed' %
              ', '.join(sorted({str(v) for v in R.file_versions.values()})))
    if a.report:
        json.dump(R.to_json(), open(a.report, 'w'), indent=1, default=str)
    if a.strict and probs:
        return 2
    return rc


def verify_against(gdir, out, name, pcbpath, P):
    """Compare the converted board with the original Gerbers; print a pass/fail summary."""
    import glob, tempfile
    from . import verify
    gs = sorted(glob.glob(os.path.join(gdir, '*.gbr')) + glob.glob(os.path.join(gdir, '*.GBR')))
    pick = lambda *keys: next((g for g in gs if all(k in os.path.basename(g) for k in keys)), None)
    top, bot = pick('Top Copper.'), pick('Bottom Copper.')
    paste_g = next((g for g in gs if 'Top' in os.path.basename(g) and 'Paste' in os.path.basename(g)), None)
    planes = [g for g in gs if 'plane' in os.path.basename(g).lower() and 'Paste' not in g]
    kpcb = out(name + '.kicad_pcb')
    work = tempfile.mkdtemp(prefix='ds2kicad_verify_')
    ok = True
    print('verify against %s:' % gdir)
    if paste_g:
        r = verify.paste(kpcb, paste_g)
        ok &= not r['bad']
        print('  paste pads: %d checked, %s mismatched' % (r['pads'], r['bad']))
    if top and bot:
        sig = bool(P.of('CArea'))
        r = verify.copper(kpcb, top, bot, work, signal_only=sig)
        lim = 0.15 if sig else 0.0
        for side, c in r.items():
            good = c['largest_blob_mm2'] <= lim
            ok &= good
            print('  %s copper: %s (largest difference %.3f mm2%s)' % (
                side, 'matches' if good else 'DIFFERS', c['largest_blob_mm2'], ', pours excluded' if sig else ''))
    if planes:
        for pn, p in verify.planes(kpcb, planes, work).items():
            good = not p.get('disagree') and not p.get('error')
            ok &= good
            print('  plane %s -> %s: %s' % (pn, p.get('layer'), 'all %d holes/vias agree' % p['items'] if good else p))
    if not (paste_g or (top and bot) or planes):
        print('  no DesignSpark copper/paste/plane Gerbers found')
    return 0 if ok else 3


if __name__ == '__main__':
    sys.exit(main())
