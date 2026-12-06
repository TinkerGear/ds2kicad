"""Conversion report: everything the converter had to guess, recover or skip.

One module-level Report collects entries from the parser and both writers.  The CLI prints a
summary and can write the full report as JSON (--report).  Anything listed here is a place a
new DesignSpark version is most likely to have produced wrong output.
"""
from collections import Counter, defaultdict

# what the converter has been verified against (15 designs, three file versions)
KNOWN_VERSIONS = {20000, 21000, 23000}
# classes with no handler that recovery may skip without affecting the output
BENIGN_SKIPS = {'CError'}          # design-rule-check markers saved with the board


class Report:
    def __init__(self):
        self.reset()

    def reset(self):
        self.file_versions = {}                     # path -> header version
        self.unknown = defaultdict(Counter)         # kind -> Counter(value)
        self.unknown_where = {}                     # (kind, value) -> first example context
        self.invariant_failures = []                # (file, check, detail)
        self.recovered = []                         # dicts from layout recovery
        self.skipped = []                           # dicts for skipped classes
        self.stop = {}                              # path -> where/why decoding stopped
        self.fallbacks = Counter()                  # informational design-data fallbacks
        self.notes = []

    def unknown_value(self, kind, value, where=''):
        self.unknown[kind][str(value)] += 1
        self.unknown_where.setdefault((kind, str(value)), where)

    def fallback(self, kind):
        self.fallbacks[kind] += 1

    def invariant(self, path, check, detail):
        self.invariant_failures.append({'file': path, 'check': check, 'detail': detail})

    # ------------------------------------------------------------------ output
    def problems(self):
        """Entries that mean the output may be wrong (as opposed to informational)."""
        out = []
        out += [n for n in self.notes if 'PARTIAL' in n or n.startswith('OUTPUT')]
        for p, v in self.file_versions.items():
            if v not in KNOWN_VERSIONS:
                out.append('%s: file version %d has not been tested' % (p, v))
        for r in self.recovered:
            if r.get('kind') in ('skip', 'skipobj') and r['cls'] in BENIGN_SKIPS:
                continue
            out.append('%s: %s' % (r['file'], r['desc']))
        for k, c in self.unknown.items():
            for v, n in c.items():
                out.append('unknown %s %s x%d (e.g. %s)' % (k, v, n, self.unknown_where[(k, v)]))
        for f in self.invariant_failures[:20]:
            out.append('%s: consistency check %s failed: %s' % (f['file'], f['check'], f['detail']))
        if len(self.invariant_failures) > 20:
            out.append('... %d more consistency failures' % (len(self.invariant_failures) - 20))
        return out

    def info(self):
        out = ['%s: %s' % (r['file'], r['desc']) for r in self.recovered if r.get('kind') in ('skip', 'skipobj') and r['cls'] in BENIGN_SKIPS]
        out += ['%s (x%d)' % (k, n) for k, n in self.fallbacks.items()]
        return out

    def to_json(self):
        return {
            'file_versions': self.file_versions,
            'stop': self.stop,
            'recovered_layouts': self.recovered,
            'skipped_classes': self.skipped,
            'unknown_values': {k: dict(v) for k, v in self.unknown.items()},
            'invariant_failures': self.invariant_failures,
            'fallbacks': dict(self.fallbacks),
            'notes': self.notes,
            'problems': self.problems(),
            'info': self.info(),
        }


R = Report()
