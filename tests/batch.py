"""Convert every DesignSpark file under the given folders (each file on its own) and check that
KiCad can open each result.  usage: python3 tests/batch.py FOLDER... [--out DIR]"""
import os, subprocess, sys, json
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
args = sys.argv[1:]; out = '/tmp/ds2kicad_batch'
if '--out' in args:
    i = args.index('--out'); out = args[i + 1]; del args[i:i + 2]
files = sorted(os.path.join(dp, f) for a in args for dp, _, fs in os.walk(a) if '.git' not in dp
               for f in fs if f.lower().endswith(('.pcb', '.sch')))
for p in files:
    stem = os.path.splitext(os.path.basename(p))[0]
    name = ''.join(c if c.isalnum() or c in '-_' else '_' for c in stem) or 'design'
    od = os.path.join(out, os.path.basename(os.path.dirname(p)) + '_' + name + '_' + p[-3:])
    rep = os.path.join(od, 'report.json')
    r = subprocess.run([sys.executable, '-m', 'ds2kicad', p, '-o', od, '-n', name, '--report', rep],
                       cwd=ROOT, capture_output=True, text=True, timeout=900)
    status = 'converted' if r.returncode == 0 else ('refused' if 'could not decode' in r.stderr else 'CRASH')
    loads = '-'
    if status == 'converted':
        if p.lower().endswith('.pcb'):
            c = subprocess.run(['kicad-cli', 'pcb', 'drc', os.path.join(od, name + '.kicad_pcb'), '-o', os.path.join(od, 'drc.rpt')], capture_output=True, text=True)
        else:
            c = subprocess.run(['kicad-cli', 'sch', 'erc', os.path.join(od, name + '.kicad_sch'), '-o', os.path.join(od, 'erc.rpt')], capture_output=True, text=True)
        loads = 'no' if ('Failed to load' in c.stdout + c.stderr or c.returncode not in (0, 5)) else 'yes'
    probs = []
    try:
        probs = json.load(open(rep)).get('problems', [])
    except Exception:
        pass
    print(json.dumps({'file': p, 'status': status, 'kicad_loads': loads, 'problems': len(probs),
                      'first': [x[:110] for x in probs[:3]], 'err': (r.stderr.strip().splitlines() or [''])[-1][:150] if status != 'converted' else ''}), flush=True)
