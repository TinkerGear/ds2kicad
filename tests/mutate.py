"""Does layout recovery actually work?  Simulate DesignSpark format changes on real files.

usage: python3 tests/mutate.py <file.pcb|.sch> [...] [--trials N] [--seed S]

For each trial: pick a class and one of its fields, then edit the file's object stream so every
object of that class gains N bytes before that field (a field added in a "new version") or, for
raw byte fields, loses N bytes (a field dropped).  Recovery runs blind.  A trial passes only if
the recovered design decodes to exactly the same content as the unmodified file: every part,
position, rotation, net, track point, via and pad size.  Reaching the end of the file is not
enough (a wrong skip can do that by luck).

Also runs the realistic case: each file parsed with another version's layouts (--cross).
"""
import argparse
import os
import random
import sys
from collections import Counter, deque

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from ds2kicad import archive, recovery, schema          # noqa: E402
from ds2kicad.loader import _cfb_streams                # noqa: E402

SKIP_CLASSES = {'CNetClass'}     # parsed heuristically (scans for its records), not by fixed layout


def fingerprint(r):
    """Content that matters for conversion, independent of byte offsets and object indices."""
    objs = [o for o in r.load if isinstance(o, dict)]
    fp = Counter()
    for o in objs:
        c = o['_cls']
        if c in ('CSymbolInstance',):
            fp[(c, o['comp']['name'] if o.get('comp') else None, o['x'], o['y'], o['rot'])] += 1
        elif c in ('CVia', 'CJunction', 'CTrackSegment', 'CShapeSegment', 'CNode'):
            fp[(c, o['x'], o['y'])] += 1
        elif c == 'CPadStyle':
            fp[(c, o['name'], o['w'], o['h'], o['drill'], o['shape'])] += 1
        elif c in ('CNet', 'CLayer', 'CTextStyle', 'CTrackStyle', 'CSymbol'):
            fp[(c, o['name'])] += 1
        elif c == 'CFreePad':
            fp[(c, o['x'], o['y'], o['rot'], bytes(o['t'][:4]))] += 1
        elif c in ('CValuePosition', 'CFreeText'):
            fp[(c, o['x'], o['y'], o['rot'], o.get('text'))] += 1
        elif c == 'CGatePin':
            fp[(c, o['pin'], o['pad'], o['net'])] += 1
        elif c == 'CAttribute':
            fp[(c, o['value'])] += 1
    return fp


def full_trace_parse(data, ver=None):
    real_init = archive.Reader.__init__
    real_doc = schema.document

    def init(self, *a, **k):
        real_init(self, *a, **k)
        self.trace = deque()

    def doc(r):
        if ver is None:
            return real_doc(r)
        real_hdr = r.d[:0x1c]
        # force the layouts of another file version
        r.d = r.d[:4] + ver.to_bytes(4, 'little') + r.d[8:]
        return real_doc(r)
    archive.Reader.__init__ = init
    try:
        if ver is not None:
            schema.document = doc
            recovery.schema.document = doc
        return recovery.parse(data)
    finally:
        archive.Reader.__init__ = real_init
        schema.document = real_doc
        recovery.schema.document = real_doc


def mutate(data, att, cls, k, delta, rng, pattern):
    """Insert (delta>0) or remove (delta<0) bytes at field k of every object of class cls
    (k='end': after its last field)."""
    if k == 'end':
        offs = sorted({o['_end'] for o in att.r.load if isinstance(o, dict) and o['_cls'] == cls})
    else:
        offs = sorted({off for c, idx, kk, kind, off in att.r.trace if c == cls and kk == k})
    out, last = bytearray(), 0
    for off in offs:
        out += data[last:off]
        if delta > 0:
            out += bytes(0 if pattern == 'zero' else rng.randrange(1, 256) for _ in range(delta))
            last = off
        else:
            last = off - delta          # drop the first |delta| bytes of the raw field
    out += data[last:]
    return bytes(out), len(offs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('files', nargs='+'); ap.add_argument('--trials', type=int, default=12)
    ap.add_argument('--seed', type=int, default=1); ap.add_argument('--cross', action='store_true')
    a = ap.parse_args()
    rng = random.Random(a.seed)
    tally = Counter()
    for path in a.files:
        data = _cfb_streams(open(path, 'rb').read())['Contents']
        base = full_trace_parse(data)
        assert base.complete, 'baseline parse incomplete: %s' % base.err
        ref = fingerprint(base.r)
        name = os.path.basename(path)
        if a.cross:
            v = int.from_bytes(data[4:8], 'little')
            for other in sorted({20000, 21000, 23000} - {v}):
                orig = data
                forced = data[:4] + other.to_bytes(4, 'little') + data[8:]
                att, ch = recovery.recover(forced, budget_s=180)
                same = att.complete and fingerprint(att.r) == ref
                tally['cross_' + ('pass' if same else 'fail')] += 1
                print('%-26s v%d read with v%d layouts: %-6s %s' % (
                    name, v, other, 'PASS' if same else ('FAIL' if att.complete else 'STOP'),
                    '; '.join(recovery.describe(c) for c in ch) if same or att.complete else 'stopped: %s' % str(att.err)[:90]))
            continue
        # realistic targets: the fixed fields of element classes (list classes never changed)
        counts = Counter(o['_cls'] for o in base.r.load if isinstance(o, dict))
        choices = []
        for c, n in counts.items():
            if n < 2 or c in SKIP_CLASSES or c.endswith(('Array', 'List')):
                continue
            for k, kind in recovery.field_kinds(c, base.r.ver).items():
                choices.append((c, k, kind))
            choices.append((c, 'end', 'end'))
        for t in range(a.trials):
            cls, k, kind = rng.choice(choices)
            raw_n = int(kind[3:]) if kind.startswith('raw') and kind != 'raw0' else 0
            if raw_n and rng.random() < 0.4:
                delta = -rng.randint(1, min(raw_n, 8))
            else:
                delta = rng.choice([1, 2, 4, 4, 4, 8])
            pattern = rng.choice(['zero', 'random'])
            mdata, n_objs = mutate(data, base, cls, k, delta, rng, pattern)
            plain = recovery.parse(mdata)
            if plain.complete and fingerprint(plain.r) == ref:
                verdict, desc = 'HARMLESS', 'change did not affect decoding'
            else:
                att, ch = recovery.recover(mdata, budget_s=120)
                same = att.complete and fingerprint(att.r) == ref
                if same:
                    verdict = 'PASS'
                elif att.complete:
                    verdict = 'WRONG'          # parsed to the end but content differs: the dangerous case
                else:
                    verdict = 'STOP'           # gave up: diagnostic, no output
                desc = '; '.join(recovery.describe(c) for c in ch) or str(att.err)[:80]
            tally[verdict] += 1
            print('%-26s %-18s %-4s %-6s %+d %-6s x%-5d -> %-8s %s' % (
                name, cls, k, kind, delta, pattern, n_objs, verdict, desc), flush=True)
    print('\nsummary:', dict(tally))


if __name__ == '__main__':
    main()
