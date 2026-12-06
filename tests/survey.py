"""Decode every DesignSpark file given and summarise: version, plain parse, recovery, checks.
usage: python3 tests/survey.py FILE... [--budget S]"""
import os, sys, time, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ds2kicad import recovery, invariants
from ds2kicad.loader import _cfb_streams


class D:  # minimal Design stand-in for invariants
    def __init__(self, att):
        self.objs = [o for o in att.r.load if isinstance(o, dict)]

    def of(self, c):
        return [o for o in self.objs if o['_cls'] == c]


budget = 120
args = sys.argv[1:]
if '--budget' in args:
    i = args.index('--budget'); budget = float(args[i + 1]); del args[i:i + 2]
rows = []
for p in args:
    row = {'file': p}
    try:
        st = _cfb_streams(open(p, 'rb').read())
        data = st['Contents']
        row['ver'] = int.from_bytes(data[4:8], 'little')
        row['ftype'] = st.get('\x05FileType', b'').decode('ascii', 'replace').strip()[:20]
        t = time.time()
        a = recovery.parse(data)
        row['plain'] = 'complete' if a.complete else 'stops 0x%x/%x: %s' % (a.reached, len(data), str(a.err)[:70])
        if not a.complete:
            ra, ch = recovery.recover(data, budget_s=budget)
            row['recovered'] = ra.complete
            row['changes'] = [recovery.describe(c)[:150] for c in ch]
            row['rec_s'] = round(time.time() - t)
            if ra.complete:
                a = ra
            else:
                row['rec_reached'] = '0x%x' % ra.reached
        if a.complete:
            row['invariants'] = [c for c, d in invariants.check(D(a))]
            row['implausible'] = recovery.implausible(a)
    except Exception as e:
        row['error'] = '%s: %s' % (type(e).__name__, str(e)[:100])
    rows.append(row)
    print(json.dumps(row), flush=True)
