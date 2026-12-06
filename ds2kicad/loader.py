"""Open a DesignSpark PCB .sch/.pcb file and decode its object graph."""
import os
import struct
from . import archive, recovery


def _cfb_streams(data):
    """Minimal OLE2 / Compound File Binary reader -> {name: bytes}."""
    if data[:8] != b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1':
        raise ValueError('not an OLE compound file (is this a DesignSpark 8.x .sch/.pcb?)')
    sec_shift, mini_shift = struct.unpack_from('<HH', data, 0x1e)
    ssz, msz = 1 << sec_shift, 1 << mini_shift
    n_fat, dir_start, _, mini_cutoff, mini_fat_start, n_mini_fat, difat_start, n_difat = \
        struct.unpack_from('<IIIIIIII', data, 0x2c)
    difat = list(struct.unpack_from('<109I', data, 0x4c))
    s = difat_start
    for _ in range(n_difat):
        off = (s + 1) * ssz
        vals = struct.unpack_from('<%dI' % (ssz // 4), data, off)
        difat += vals[:-1]
        s = vals[-1]
    fat = []
    for sec in difat[:n_fat]:
        fat += struct.unpack_from('<%dI' % (ssz // 4), data, (sec + 1) * ssz)

    def chain(start, table):
        out, s, seen = [], start, set()
        while s < 0xFFFFFFFA and s not in seen:
            seen.add(s)
            out.append(s)
            s = table[s]
        return out

    def read(start, size=None):
        b = b''.join(data[(s + 1) * ssz:(s + 2) * ssz] for s in chain(start, fat))
        return b if size is None else b[:size]
    d = read(dir_start)
    entries = []
    for i in range(0, len(d), 128):
        e = d[i:i + 128]
        nl = struct.unpack_from('<H', e, 64)[0]
        name = e[:max(nl - 2, 0)].decode('utf-16-le', 'replace')
        typ = e[66]
        start, size = struct.unpack_from('<II', e, 116)
        entries.append((name, typ, start, size))
    root = entries[0]
    ministream = read(root[2], root[3]) if root[2] < 0xFFFFFFFA else b''
    minifat = []
    if n_mini_fat:
        mf = read(mini_fat_start)
        minifat = list(struct.unpack_from('<%dI' % (len(mf) // 4), mf))
    out = {}
    for name, typ, start, size in entries[1:]:
        if typ != 2:
            continue
        if size < mini_cutoff:
            out[name] = b''.join(ministream[s * msz:(s + 1) * msz] for s in chain(start, minifat))[:size]
        else:
            out[name] = read(start, size)
    return out


# class schema numbers seen in the test corpus (they did not change across file versions
# 20000-23000 even where layouts did, so a new number would mean a deliberate format change)
KNOWN_SCHEMAS = {
    'CDesignCutout': 2, 'CDesignShape': 2, 'CPcbComponent': 2, 'CScmComponent': 2, 'CSymbol': 2, 'CTrack': 2,
}
NEEDED = {'.pcb': ['CBoardArray', 'CLayerArray', 'CNetArray', 'CPadStyleArray', 'CComponentInstanceArray'],
          '.sch': ['CNetArray', 'CSymbolArray', 'CComponentInstanceArray']}


class DecodeError(RuntimeError):
    def __init__(self, msg, diagnostic):
        super().__init__(msg)
        self.diagnostic = diagnostic


def diagnostic(path, att, changes, ver):
    """Plain-text dump of where and why decoding stopped, for adding support for a new version."""
    r, e = att.r, att.err
    off = getattr(e, 'off', None) or r.p
    lines = ['ds2kicad decode diagnostic', 'file: %s' % path, 'header version: %s' % ver,
             'contents bytes: %d, stopped at 0x%x (%.1f%%)' % (len(r.d), off, 100.0 * off / max(1, len(r.d))),
             'error: %s: %s' % (type(e).__name__, e), '',
             'layout changes tried and kept by recovery: %s' % ([recovery.describe(c) for c in changes] or 'none'), '',
             'last fields read (class, object#, field#, kind, offset):']
    for cls, idx, k, kind, o in list(r.trace)[-40:]:
        lines.append('  %-24s #%-6d f%-3d %-8s 0x%06x' % (cls, idx, k, kind, o))
    lines += ['', 'bytes around the failure ([..] marks it):', archive.hexdump(r.d, (off & ~15) - 128, 320, off), '',
              'classes loaded: ' + ', '.join(sorted({o[1] for o in r.load if isinstance(o, tuple)}))]
    return '\n'.join(lines) + '\n'


class Design:
    """Decoded DesignSpark document. `objs` is every deserialised object (dicts)."""

    def __init__(self, path, recover=True, rep=None, partial=False):
        from .report import R
        from . import invariants
        rep = rep or R
        raw = open(path, 'rb').read()
        streams = _cfb_streams(raw)
        if 'Contents' not in streams:
            raise ValueError('no Contents stream in %s' % path)
        self.path = path
        self.filetype = streams.get('\x05FileType', b'').decode('ascii', 'replace').strip()
        self.data = streams['Contents']
        ver = int.from_bytes(self.data[4:8], 'little') if len(self.data) >= 8 else None
        att = recovery.parse(self.data)
        changes, best_partial = [], None
        if not att.complete and recover:
            ratt, rch = recovery.recover(self.data)
            if ratt.complete:
                att, changes = ratt, rch
            else:
                best_partial = (ratt, rch)  # never used for output: only reported
        r = att.r
        self.reader = r
        self.complete = att.complete
        self.changes = changes
        self.warning = None
        self.diagnostic = None
        name = os.path.basename(path)
        rep.file_versions[name] = r.ver
        for c in changes:
            rep.recovered.append(dict(c, file=name, desc=recovery.describe(c)))
            if c['kind'] in ('skip', 'skipobj'):
                rep.skipped.append({'file': name, 'cls': c['cls'], 'bytes': c['bytes']})
        names = {o['_cls'] for o in r.load if isinstance(o, dict)}
        need = NEEDED.get(os.path.splitext(path)[1].lower(), ['CComponentInstanceArray'])
        missing = [n for n in need if n not in names]
        if not att.complete:
            if best_partial:
                self.diagnostic = diagnostic(path, best_partial[0], best_partial[1], ver) + \
                    '\nThe changes above are recovery\'s best partial explanation; it did not reach the end of the file,\n' \
                    'so they were not used.  They are a starting point for updating schema.py.\n'
            else:
                self.diagnostic = diagnostic(path, att, changes, ver)
            off = getattr(att.err, 'off', None) or r.p
            if missing or not partial:
                raise DecodeError('could not decode %s: stopped at offset 0x%x of 0x%x (%s)%s'
                                  % (path, off, len(self.data), att.err,
                                     '; missing ' + ', '.join(missing) if missing else
                                     '; --partial would try to convert what was read'), self.diagnostic)
            # --partial: keep only objects that were read completely
            open_ = {id(o) for o in r.stack}
            objs = [o for o in r.load if isinstance(o, dict)]
            for o in objs:
                if id(o) in open_ or '_end' not in o:
                    o['_partial'] = True
            changed = True
            while changed:                  # anything that refers to a dropped object goes too
                changed = False
                for o in objs:
                    if o.get('_partial'):
                        continue
                    for k, v in o.items():
                        if k[0] != '_' and ((isinstance(v, dict) and v.get('_partial')) or
                                            (isinstance(v, list) and any(isinstance(x, dict) and x.get('_partial') for x in v))):
                            o['_partial'] = True; changed = True
                            break
            dropped = sum(1 for o in objs if o.get('_partial'))
            rep.notes.append('%s: PARTIAL: %d objects not converted' % (name, dropped))
            self.warning = 'PARTIAL: stopped at 0x%x of 0x%x (%s); the rest of the file was not read' % (
                off, len(self.data), att.err)
            rep.stop[name] = self.warning
            rep.notes.append(name + ': ' + self.warning)
        else:
            rep.stop[name] = 'complete' + (' (end of file)' if att.err is None else ' (at %s)' % att.err.cls)
        for o in r.load:
            if isinstance(o, tuple) and o[1] in KNOWN_SCHEMAS and o[2] != KNOWN_SCHEMAS[o[1]]:
                rep.unknown_value('class_schema', '%s=%d' % (o[1], o[2]), name)
            elif isinstance(o, tuple) and o[2] != 1 and o[1] not in KNOWN_SCHEMAS:
                rep.unknown_value('class_schema', '%s=%d' % (o[1], o[2]), name)
        self.objs = [o for o in r.load if isinstance(o, dict) and not o.get('_partial')]
        for cls, field, got in recovery.type_violations(att)[:20]:
            rep.unknown_value('field_type', '%s.%s=%s' % (cls, field, got), name)
        for check, detail in invariants.check(self):
            rep.invariant(name, check, detail)

    def of(self, cls):
        return [o for o in self.objs if o['_cls'] == cls]
