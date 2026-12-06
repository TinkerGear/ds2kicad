"""Low-level reader for DesignSpark PCB (Number One Systems) MFC CArchive streams.

Every field a class handler reads is counted per object (its *field ordinal*).  Layout recovery
(see recovery.py) uses that to test hypotheses such as "CPadInstance gained 4 bytes before
field 6" without editing the handlers: `adjust[(class, ordinal)] = delta` skips `delta` bytes
before that field, or, for a raw byte field, shortens it when delta is negative.
"""
import struct
from collections import deque


class ParseError(Exception):
    def __init__(self, msg, off=None, kind='error', cls=None):
        super().__init__(msg)
        self.off = off
        self.kind = kind
        self.cls = cls


_NOVAL = object()


def _empty(kind):
    if kind == 'str':
        return ''
    if kind == 'obj':
        return None
    if kind.startswith('raw'):
        return bytes(int(kind[3:]) if kind[3:] else 0)
    if kind == 'f64':
        return 0.0
    return 0


class Obj(dict):
    __getattr__ = dict.get

    def __repr__(self):
        return '<%s#%d@%x>' % (self['_cls'], self['_idx'], self['_off'])


class Reader:
    def __init__(self, data, handlers, adjust=None, fallback=None, ops=None):
        self.d = data
        self.p = 0
        self.load = [None]          # index 0 = NULL
        self.handlers = handlers
        self.stack = []
        self.ver = 21000
        self.adjust = adjust or {}
        self.ops = ops or {}
        self.fallback = fallback    # handler for classes with no handler (recovery only)
        self.trace = deque(maxlen=600)   # (cls, obj idx, ordinal, kind, offset)
        self.adjust_hits = set()
        self.bad_inserts = 0
        self.quiet = 0              # >0 while reading the elements of a list: one field per list

    # --- field bookkeeping --------------------------------------------
    # ops[(class, ordinal)] is a list of structural hypotheses applied at that field:
    #   ('insert', kind)       an extra field of `kind` precedes it (read and discarded)
    #   ('take', kind, slot)   a field moved here from later: read it now, keep it for `slot`
    #   ('give', slot)         this field moved earlier: return the value taken for it
    #   ('absent',)            this field no longer exists: return an empty value
    def _field(self, kind):
        """Returns (byte delta, override).  override is _NOVAL unless the field must not be read."""
        if not self.stack or self.quiet:
            return 0, _NOVAL
        o = self.stack[-1]
        o['_n'] += 1
        k = o['_n']
        self.trace.append((o['_cls'], o['_idx'], k, kind, self.p))
        d, val = 0, _NOVAL
        if self.adjust:
            key = (o['_cls'], k)
            d = self.adjust.get(key, 0)
            if d:
                self.adjust_hits.add(key)
                if d > 0:
                    self.p += d
        if self.ops:
            for op in self.ops.get((o['_cls'], k), ()):
                self.adjust_hits.add((o['_cls'], k))
                if op[0] == 'insert':
                    self._check(self._read_kind(op[1]))
                elif op[0] == 'take':
                    o.setdefault('_stash', {})[op[2]] = self._check(self._read_kind(op[1]))
                elif op[0] == 'give':
                    val = o.get('_stash', {}).get(op[1], _empty(kind))
                elif op[0] == 'absent':
                    val = _empty(kind)
        return d, val

    def _check(self, v):
        """Values read for a hypothesis must look like real data, or the hypothesis is doubtful."""
        if isinstance(v, str) and (len(v) > 300 or any(ord(c) < 32 and c not in '\r\n\t' for c in v)):
            self.bad_inserts += 1
        return v

    def _read_kind(self, kind):
        """Read one field of `kind` without counting it as a handler field."""
        st = self.stack
        self.stack = []
        try:
            if kind == 'obj':
                return self.obj()
            if kind.startswith('raw'):
                return self.raw(int(kind[3:]))
            return getattr(self, kind)()
        finally:
            self.stack = st

    def _need(self, n):
        if self.p + n > len(self.d) or self.p < 0:
            raise ParseError('read past end at %x' % self.p, self.p, 'eof')

    # --- primitives (field level) ---------------------------------------
    def u8(self):
        d, v = self._field('u8')
        if v is not _NOVAL: return v
        self._need(1); v = self.d[self.p]; self.p += 1; return v

    def u16(self):
        d, v = self._field('u16')
        if v is not _NOVAL: return v
        return self._u16()

    def i16(self):
        d, v = self._field('i16')
        if v is not _NOVAL: return v
        self._need(2); v = struct.unpack_from('<h', self.d, self.p)[0]; self.p += 2; return v

    def u32(self):
        d, v = self._field('u32')
        if v is not _NOVAL: return v
        self._need(4); v = struct.unpack_from('<I', self.d, self.p)[0]; self.p += 4; return v

    def i32(self):
        d, v = self._field('i32')
        if v is not _NOVAL: return v
        self._need(4); v = struct.unpack_from('<i', self.d, self.p)[0]; self.p += 4; return v

    def f64(self):
        d, v = self._field('f64')
        if v is not _NOVAL: return v
        self._need(8); v = struct.unpack_from('<d', self.d, self.p)[0]; self.p += 8; return v

    def raw(self, n):
        d, v = self._field('raw%d' % n)
        if v is not _NOVAL: return v
        if d < 0:
            n = max(0, n + d)
        self._need(n)
        v = self.d[self.p:self.p + n]; self.p += n; return v

    def str(self):
        d, v = self._field('str')
        if v is not _NOVAL: return v
        n = self._u8()
        if n == 0xff:
            n = self._u16()
            if n == 0xfffe:
                raise ParseError('unicode CString at %x' % self.p, self.p)
            if n == 0xffff:
                n = self._u32()
        if n > 1 << 20:
            raise ParseError('implausible string length %d at %x' % (n, self.p), self.p)
        self._need(n)
        s = self.d[self.p:self.p + n]
        self.p += n
        return s.decode('cp1252', 'replace')

    def count(self):
        d, v = self._field('count')
        if v is not _NOVAL: return v
        n = self._u16()
        if n == 0xffff:
            n = self._u32()
        return n

    # --- internal primitives (not fields) --------------------------------
    def _u8(self):
        self._need(1); v = self.d[self.p]; self.p += 1; return v

    def _u16(self):
        self._need(2); v = struct.unpack_from('<H', self.d, self.p)[0]; self.p += 2; return v

    def _u32(self):
        self._need(4); v = struct.unpack_from('<I', self.d, self.p)[0]; self.p += 4; return v

    # --- objects ----------------------------------------------------
    def tag_ok(self, at):
        """Could a valid object tag start at `at`, given what has been loaded so far?"""
        if at + 2 > len(self.d):
            return False
        tag = int.from_bytes(self.d[at:at + 2], 'little')
        if tag == 0:
            return True
        if tag == 0xffff:
            n = int.from_bytes(self.d[at + 4:at + 6], 'little')
            name = self.d[at + 6:at + 6 + n]
            return 2 <= n <= 64 and name[:1] == b'C' and all(48 <= c < 123 for c in name)
        if tag == 0x7fff:
            return False   # possible but rare; not used as a resync anchor
        if tag & 0x8000:
            ci = tag & 0x7fff
            return ci < len(self.load) and isinstance(self.load[ci], tuple)
        return tag < len(self.load) and isinstance(self.load[tag], dict)

    def obj(self):
        d, v = self._field('obj')
        if v is not _NOVAL:
            return v
        start = self.p
        tag = self._u16()
        if tag == 0x7fff:
            big = self._u32()
            if big & 0x80000000:
                ci = big & 0x7fffffff
                cls = self.load[ci] if ci < len(self.load) else None
                if not isinstance(cls, tuple):
                    raise ParseError('bad big class ref %x at %x' % (big, start), start, 'tag')
                return self._new(cls[1], cls[2], start)
            if big >= len(self.load):
                raise ParseError('bad big obj ref %x at %x (have %d)' % (big, start, len(self.load)), start, 'tag')
            return self.load[big]
        if tag == 0xffff:
            schema = self._u16()
            n = self._u16()
            self._need(n)
            raw = self.d[self.p:self.p + n]
            if not (2 <= n <= 64 and raw[:1] == b'C' and all(48 <= c < 123 for c in raw)):
                raise ParseError('bad class name at %x' % start, start, 'tag')
            name = raw.decode('ascii')
            self.p += n
            self.load.append(('class', name, schema))
            return self._new(name, schema, start)
        if tag & 0x8000:
            ci = tag & 0x7fff
            if ci >= len(self.load) or not isinstance(self.load[ci], tuple):
                raise ParseError('bad class ref %x at %x' % (tag, start), start, 'tag')
            cls = self.load[ci]
            return self._new(cls[1], cls[2], start)
        if tag >= len(self.load):
            raise ParseError('bad obj ref %x at %x (have %d)' % (tag, start, len(self.load)), start, 'tag')
        o = self.load[tag]
        if isinstance(o, tuple):
            raise ParseError('obj ref to class %x at %x' % (tag, start), start, 'tag')
        return o

    def _new(self, name, schema, start):
        o = Obj(_cls=name, _idx=len(self.load), _off=start, _schema=schema, _n=0)
        self.load.append(o)
        h = self.handlers.get(name)
        if h is None:
            if self.fallback is None:
                raise ParseError('no handler for %s (obj#%d at %x, body %x)' % (name, o['_idx'], start, self.p),
                                 start, 'no_handler', name)
            h = self.fallback
            o['_unknown'] = True
        self.stack.append(o)
        q, self.quiet = self.quiet, 0
        try:
            h(self, o)
        finally:
            self.quiet = q
        if self.adjust or self.ops:            # hypotheses about fields after the last known one
            o['_n_end'] = o['_n']
            key = (name, 'end')
            d = self.adjust.get(key, 0)
            if d > 0:
                self.adjust_hits.add(key); self.p += d
            for op in self.ops.get(key, ()):
                self.adjust_hits.add(key)
                if op[0] == 'insert':
                    self._check(self._read_kind(op[1]))
        self.stack.pop()
        o['_end'] = self.p
        return o

    def objlist(self):
        """header word + null-terminated object list."""
        self.u16()
        return self.nulllist()

    def nulllist(self):
        """Null-terminated object list.  Counts as a single field of the object that holds it, so
        fields after a list have the same ordinal in every object whatever the list length."""
        d, v = self._field('list')
        if v is not _NOVAL:
            return v or []
        out = []
        self.quiet += 1
        try:
            while True:
                o = self._obj_quiet()
                if o is None:
                    break
                out.append(o)
        finally:
            self.quiet -= 1
        return out

    def counted(self, n, read):
        """n elements read with `read` (a bound method): one field for the whole group."""
        d, v = self._field('list')
        if v is not _NOVAL:
            return v or []
        self.quiet += 1
        try:
            return [read() for _ in range(n)]
        finally:
            self.quiet -= 1

    def _obj_quiet(self):
        return self.obj()


def hexdump(d, a, n, mark=None):
    lines = []
    for o in range(max(0, a), min(a + n, len(d)), 16):
        b = d[o:o + 16]
        s = ' '.join(('[%02x' % x if mark == o + i else '%02x' % x) for i, x in enumerate(b))
        lines.append('%06x  %-50s %s' % (o, s, ''.join(chr(x) if 32 <= x < 127 else '.' for x in b)))
    return '\n'.join(lines)
