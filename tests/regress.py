"""Regression suite: convert every design in a corpus and run every check.

usage: python3 tests/regress.py <corpus dir> [--out DIR] [--only NAME,...] [--save-baseline] [-j N]

The corpus holds one folder per design (<name>/<name>.sch, <name>.pcb, gerbers/) and a
manifest.json naming each design's Gerbers.  Results go to <out>/results.json; with a
tests/baseline.json present, any change from it is reported and the exit code is 1.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
BASELINE = os.path.join(HERE, 'baseline.json')


def run_one(args):
    name, corpus, outroot, m = args
    from ds2kicad.loader import Design
    from ds2kicad import verify
    d = os.path.join(corpus, name); g = os.path.join(d, 'gerbers')
    out = os.path.join(outroot, name); work = os.path.join(outroot, '_work', name)
    subprocess.run(['rm', '-rf', out, work]); os.makedirs(work)
    t0 = time.time()
    p = subprocess.run([sys.executable, '-m', 'ds2kicad', os.path.join(d, name + '.sch'), os.path.join(d, name + '.pcb'),
                        '-o', out, '-n', name, '--report', os.path.join(work, 'report.json')],
                       cwd=ROOT, capture_output=True, text=True)
    r = {'convert_ok': p.returncode == 0, 'convert_s': round(time.time() - t0, 1)}
    if p.returncode != 0:
        r['convert_error'] = (p.stderr or p.stdout)[-1500:]
        return name, r
    try:
        rep = json.load(open(os.path.join(work, 'report.json')))
        r['report'] = {k: rep[k] for k in ('file_versions', 'invariant_failures', 'unknown_values', 'recovered_layouts', 'skipped_classes') if k in rep}
    except Exception as e:
        r['report'] = {'error': str(e)}
    rules = verify.kicad_rules(out, work)
    r['drc'], r['erc'] = rules['drc'], rules['erc']
    subprocess.run(['kicad-cli', 'sch', 'export', 'netlist', '-o', os.path.join(work, 'k.net'), os.path.join(out, name + '.kicad_sch')], capture_output=True)
    nr = verify.nets(os.path.join(work, 'k.net'), Design(os.path.join(d, name + '.pcb')), rules['erc_json'])
    r['nets'] = {k: v for k, v in nr.items() if not k.endswith('examples')}
    if nr['partition_mismatch']: r['nets']['mismatch_examples'] = nr['mismatch_examples']
    pcb = os.path.join(out, name + '.kicad_pcb')
    if m.get('top_paste'):
        pr = verify.paste(pcb, os.path.join(g, m['top_paste']))
        r['paste'] = {k: v for k, v in pr.items() if k != 'bad_examples' or v}
    if m.get('top_copper') and m.get('bottom_copper'):
        r['copper'] = verify.copper(pcb, os.path.join(g, m['top_copper']), os.path.join(g, m['bottom_copper']), work,
                                    signal_only=m.get('signal_only', False))
    if m.get('planes'):
        pl = verify.planes(pcb, [os.path.join(g, x) for x in m['planes']], work)
        r['planes'] = {k: {kk: vv for kk, vv in v.items() if kk != 'examples' or vv} for k, v in pl.items()}
    return name, r


def verdict(r, m):
    """Pass/fail for one design, independent of the baseline."""
    bad = []
    if not r.get('convert_ok'): return ['conversion failed']
    rep = r.get('report', {})
    if rep.get('invariant_failures'): bad.append('invariants: %d' % len(rep['invariant_failures']))
    if r['drc'].get('schematic_parity'): bad.append('parity %d' % r['drc']['schematic_parity'])
    if r['drc'].get('unconnected_items'): bad.append('unconnected %d' % r['drc']['unconnected_items'])
    n = r['nets']
    if n['partition_mismatch'] or n['only_kicad'] or n['only_ds_with_net'] or n.get('erc_unexplained'):
        bad.append('nets %s' % {k: v for k, v in n.items() if k in ('partition_mismatch', 'only_kicad', 'only_ds_with_net', 'erc_unexplained') and v})
    if r.get('paste', {}).get('bad'): bad.append('paste %d' % r['paste']['bad'])
    for side, c in r.get('copper', {}).items():
        lim = 0.15 if m.get('signal_only') else 0.0   # pour thermal spokes remain when pours are removed
        if c['largest_blob_mm2'] > lim: bad.append('copper %s blob %.3f mm2' % (side, c['largest_blob_mm2']))
    for pn, p in r.get('planes', {}).items():
        if p.get('disagree') or p.get('error'): bad.append('plane %s %s' % (pn, p.get('disagree', p.get('error'))))
    return bad


def diff(a, b, path=''):
    out = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k in ('convert_s',): continue
            out += diff(a.get(k), b.get(k), path + '.' + str(k))
    elif a != b:
        out.append('%s: %s -> %s' % (path.lstrip('.'), a, b))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('corpus'); ap.add_argument('--out', default='/tmp/ds2kicad_regress')
    ap.add_argument('--only'); ap.add_argument('--save-baseline', action='store_true'); ap.add_argument('-j', type=int, default=2)
    a = ap.parse_args()
    man = json.load(open(os.path.join(a.corpus, 'manifest.json')))
    names = a.only.split(',') if a.only else list(man)
    os.makedirs(a.out, exist_ok=True)
    res = {}
    with ProcessPoolExecutor(a.j) as ex:
        for name, r in ex.map(run_one, [(n, a.corpus, a.out, man[n]) for n in names]):
            res[name] = r
            v = verdict(r, man[name])
            print('%-22s %-4s %5.0fs  %s' % (name, 'PASS' if not v else 'FAIL', r.get('convert_s', 0), '; '.join(v)), flush=True)
    json.dump(res, open(os.path.join(a.out, 'results.json'), 'w'), indent=1, default=str)
    rc = 0 if all(not verdict(res[n], man[n]) for n in res) else 1
    if a.save_baseline:
        base = json.load(open(BASELINE)) if os.path.exists(BASELINE) else {}
        base.update(json.loads(json.dumps(res, default=str)))
        json.dump(base, open(BASELINE, 'w'), indent=1, sort_keys=True)
        print('baseline saved for %d designs' % len(res))
    elif os.path.exists(BASELINE):
        base = json.load(open(BASELINE)); changed = 0
        for n in res:
            if n not in base: print('  %s: no baseline' % n); continue
            dd = diff(base[n], json.loads(json.dumps(res[n], default=str)))
            if dd:
                changed += 1; print('  %s changed vs baseline:' % n)
                for x in dd[:15]: print('     ', x)
        print('%d of %d designs differ from baseline' % (changed, len(res)))
        rc = rc or (1 if changed else 0)
    sys.exit(rc)


if __name__ == '__main__':
    main()
