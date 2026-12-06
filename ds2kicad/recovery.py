"""Automatic layout recovery for DesignSpark versions the handlers don't know.

Every DesignSpark version change seen so far changed byte counts, not meanings: a class grew or
shrank a few bytes somewhere, and every object after it then misaligns.  The archive format
checks itself (after each object the next two bytes must be a valid tag), so a wrong layout fails
within an object or two of the change.  Parsing a whole file takes ~0.05 s, so recovery simply
re-parses under candidate hypotheses:

  * insert N bytes before field k of class C   (N = 1..8)
  * drop N bytes from raw field k of class C    (N = 1..8)
  * a class with no handler has an N-byte body  (N chosen where a valid tag follows)

The candidates are the classes read just before the failure.  The hypothesis that gets furthest
is kept and the search repeats, until the file parses to its normal end.  A recovered parse is
reported, never silent: the change list goes into the conversion report and the CLI output.
"""
import sys
import threading
import time

from . import archive, schema

TERMINAL = {'CDefaults'}          # the trailing settings block: everything needed comes before it
MAX_SKIP = 1024


def _plain_ok(err):
    return err is None or (isinstance(err, archive.ParseError) and err.kind == 'no_handler' and err.cls in TERMINAL)


def _unknown_body(r, o):
    """Fixed-length skip: the body length comes from adjust[(cls, 1)] (found by search)."""
    o['_body'] = r.p
    o['_loadlen'] = len(r.load)
    o['raw'] = r.raw(0)


def _sibling_body(r, o):
    """Variable-length skip for an unknown class stored in a list: its body ends where the next
    object of the same class starts, or at the list's null terminator when a valid tag follows."""
    o['_body'] = r.p
    o['_loadlen'] = len(r.load)
    ci = next(i for i in range(len(r.load) - 1, 0, -1) if isinstance(r.load[i], tuple) and r.load[i][1] == o['_cls'])
    own = (0x8000 | ci).to_bytes(2, 'little')
    start = r.p
    lim = min(len(r.d), start + MAX_SKIP)
    nxt = r.d.find(own, start, lim)
    if nxt >= 0:
        end = nxt                     # the next sibling of the same class
    else:                             # last in its list: null terminator, then a strong tag
        end = None
        for strong in (True, False):
            for at in range(start, lim - 4):
                if r.d[at:at + 2] != b'\x00\x00':
                    continue
                t = int.from_bytes(r.d[at + 2:at + 4], 'little')
                if t == 0 or not r.tag_ok(at + 2):
                    continue
                if strong and not (t == 0xffff or t & 0x8000):
                    continue
                end = at
                break
            if end is not None:
                break
        if end is None:
            raise archive.ParseError('no end found for unknown %s body at %x' % (o['_cls'], start), start)
    o['raw'] = r.d[start:end]
    o['_skipped'] = end - start
    r.p = end


class Attempt:
    def __init__(self, data, hyps=(), unknown=(), sibling=()):
        self.hyps = list(hyps)
        self.unknown = set(unknown)
        self.sibling = set(sibling)
        self.adjust, self.ops = build(self.hyps)
        handlers = dict(schema.H)
        for c in self.unknown:
            handlers[c] = _sibling_body if c in self.sibling else _unknown_body
        r = archive.Reader(data, handlers, adjust=self.adjust, ops=self.ops)
        self.r = r
        self.err = None
        holder = []

        def run():
            try:
                schema.document(r)
            except Exception as e:
                holder.append(e)
        old = sys.getrecursionlimit()
        sys.setrecursionlimit(200000)
        threading.stack_size(512 * 1024 * 1024)
        t = threading.Thread(target=run)
        t.start(); t.join()
        threading.stack_size(0)
        sys.setrecursionlimit(old)
        if holder:
            self.err = holder[0]
        self.complete = _plain_ok(self.err)
        self.reached = len(data) if self.err is None else max(getattr(self.err, 'off', None) or r.p, 0)


def build(hyps):
    """Hypotheses -> (adjust, ops) for the Reader.
    ('bytes', cls, k, d)     d extra bytes before field k (d<0: raw field k is |d| bytes shorter)
    ('insert', cls, k, kind) an extra field of `kind` before field k ('end' = after the last field)
    ('absent', cls, k)       field k no longer exists
    ('move', cls, k, j, kind) field k is now stored before field j
    ('skip', cls, n)         unknown class: fixed n-byte body (the class is in `unknown`)"""
    adjust, ops = {}, {}
    for h in hyps:
        t, cls = h[0], h[1]
        if t == 'bytes':
            adjust[(cls, h[2])] = adjust.get((cls, h[2]), 0) + h[3]
        elif t == 'skip':
            adjust[(cls, 1)] = h[2]
        elif t == 'insert':
            ops.setdefault((cls, h[2]), []).append(('insert', h[3]))
        elif t == 'absent':
            ops.setdefault((cls, h[2]), []).append(('absent',))
        elif t == 'move':
            ops.setdefault((cls, h[3]), []).append(('take', h[4], h[2]))
            ops.setdefault((cls, h[2]), []).append(('give', h[2]))
        elif t == 'objinraw':        # raw field k actually starts with an object pointer
            ops.setdefault((cls, h[2]), []).append(('insert', 'obj'))
            adjust[(cls, h[2])] = adjust.get((cls, h[2]), 0) - 2
    return adjust, ops


def hook_key(h):
    if h[0] == 'move':
        return (h[1], h[3])
    if h[0] == 'skip':
        return (h[1], 1)
    return (h[1], h[2])


def parse(data, hyps=(), unknown=(), sibling=()):
    return Attempt(data, hyps, unknown, sibling)


_KINDS = {}


def field_kinds(cls, ver):
    """The full field list of a class handler, found by running it on an all-zero buffer
    (every object reference reads as null, every list is empty, every string is blank)."""
    key = (cls, ver)
    if key in _KINDS:
        return _KINDS[key]
    h = schema.H.get(cls)
    out = {}
    if h is not None:
        r = archive.Reader(bytes(4096), schema.H)
        r.ver = ver
        o = archive.Obj(_cls=cls, _idx=1, _off=0, _schema=1, _n=0)
        r.stack.append(o)
        try:
            h(r, o)
        except Exception:
            pass
        out = {k: kind for c, idx, k, kind, off in r.trace if c == cls}
    _KINDS[key] = out
    return out


def _candidates(att, max_objs=8):
    """Classes that may hold the change, most likely first: the objects still open when the parse
    failed (innermost first), then the objects that had just been completed.  Fields not yet
    reached come from the handler's full field list."""
    fields = {}
    for cls, idx, k, kind, off in att.r.trace:
        fields.setdefault((cls, idx), {})[k] = kind
    recent = [(cls, idx) for cls, idx, k, kind, off in reversed(att.r.trace)]
    open_ = [(o['_cls'], o['_idx']) for o in reversed(att.r.stack)]
    order = []
    for i in range(max(len(recent), len(open_))):     # alternate: just-read, still-open, ...
        if i < len(recent): order.append(recent[i])
        if i < len(open_): order.append(open_[i])
    seen, out = set(), []
    for cls, idx in order:
        if cls in seen or _is_list(cls):
            continue
        seen.add(cls)
        f = dict(field_kinds(cls, att.r.ver))
        f.update(fields.get((cls, idx), {}))
        out.append((cls, f))
        if len(out) >= max_objs:
            break
    return out


SCALARS = ('u8', 'u16', 'i16', 'u32', 'i32', 'f64', 'str', 'obj', 'count')


def _is_list(cls):
    return cls.endswith(('Array', 'List'))


def _trials(cls, fields):
    """Hypotheses for one class, simplest first.  Generic list classes (owner + object list)
    never changed between versions; only their elements did, so they are not candidates."""
    if _is_list(cls):
        return
    ks = sorted(fields, reverse=True)                    # tail fields first
    # 1. a few bytes added or removed
    for d in range(1, 9):
        for k in ['end'] + ks:
            yield ('bytes', cls, k, d)
            kind = fields.get(k, '')
            if kind.startswith('raw') and kind != 'raw0' and int(kind[3:]) >= d:
                yield ('bytes', cls, k, -d)
    # 2. a zero-filled raw field that is really an object pointer (null in the files the layout
    #    was learnt from) - the CPadInstance style override was exactly this
    for k in ks:
        kind = fields[k]
        if kind.startswith('raw') and kind != 'raw0' and int(kind[3:]) >= 2:
            yield ('objinraw', cls, k)
    # a whole field added, or removed
    for k in ['end'] + ks:
        for kind in ('str', 'obj', 'u32'):
            if kind == 'u32':
                continue                                  # covered by +4 bytes
            yield ('insert', cls, k, kind)
        if fields.get(k) in SCALARS:
            yield ('absent', cls, k)
    # 3. larger byte changes
    for d in range(9, 17):
        for k in ['end'] + ks:
            yield ('bytes', cls, k, d)
    for k in ks:
        kind = fields[k]
        if kind.startswith('raw') and kind != 'raw0':
            for d in range(9, int(kind[3:]) + 1):
                yield ('bytes', cls, k, -d)
    # 4. a field moved earlier
    for k in ks:
        if fields[k] in SCALARS:
            for j in range(1, k):
                yield ('move', cls, k, j, fields[k])


def _plausible_skips(att, o):
    r, start, loadlen = att.r, o['_body'], o['_loadlen']
    saved = r.load
    r.load = saved[:loadlen]
    try:
        out = [n for n in range(0, MAX_SKIP) if r.tag_ok(start + n)
               and int.from_bytes(r.d[start + n:start + n + 2], 'little') != 0]
    finally:
        r.load = saved
    return out[:96]


def _better(t, best):
    if best is None:
        return True
    if t.complete != best.complete:
        return t.complete
    return t.reached > best.reached


def cost(h):
    """Simplicity of a hypothesis: the search prefers the simplest explanation that works."""
    t = h[0]
    if t == 'bytes':
        return 1.0 + abs(h[3]) / 20.0 if abs(h[3]) <= 8 else 3.0
    if t in ('insert', 'absent', 'objinraw'):
        return 2.0
    if t == 'move':
        return 3.0
    return 1.0


def _expand(data, state, budget_end):
    """All one-hypothesis extensions of a state that get further than it did."""
    att = state
    base, err = att.reached, att.err
    out = []
    hyps, unknown, sibling = att.hyps, att.unknown, att.sibling
    if isinstance(err, archive.ParseError) and err.kind == 'no_handler':
        cls = err.cls
        ts = parse(data, hyps, unknown | {cls}, sibling | {cls})
        ts.tried = 1
        if ts.complete or ts.reached > base + 16:
            out.append(ts)
        if not ts.complete:
            a1 = parse(data, hyps, unknown | {cls}, sibling)
            inst = [o for o in a1.r.load if isinstance(o, dict) and o['_cls'] == cls]
            for n in (_plausible_skips(a1, inst[0]) if inst else []):
                if time.time() > budget_end:
                    break
                t = parse(data, hyps + [('skip', cls, n)], unknown | {cls}, sibling)
                if t.complete or t.reached > base + 16:
                    out.append(t)
                    if t.complete:
                        break
        return out
    changed = {h[1] for h in hyps}
    for cls, fields in _candidates(att):
        if cls in changed:
            continue                      # one change per class (every real change so far was)
        for h in _trials(cls, fields):
            if time.time() > budget_end:
                return out
            if h in hyps:
                continue
            t = parse(data, hyps + [h], unknown, sibling)
            if hook_key(h) not in t.r.adjust_hits:
                continue
            if t.complete or t.reached > base + 16:
                out.append(t)
    return out


_TYPES = None


def type_violations(att, limit=None):
    """Reference fields holding an object of a class never seen there in known-good files."""
    global _TYPES
    if _TYPES is None:
        import json, os
        p = os.path.join(os.path.dirname(__file__), 'field_types.json')
        _TYPES = json.load(open(p)) if os.path.exists(p) else {}
    out = []
    for o in att.r.load:
        if not isinstance(o, dict) or o.get('_unknown'):
            continue
        known = _TYPES.get(o['_cls'])
        if not known:
            continue
        for k, v in o.items():
            if k in known and (v is None or isinstance(v, dict)):
                c = 'null' if v is None else v['_cls']
                if c not in known[k]:
                    out.append((o['_cls'], k, c))
                    if limit and len(out) >= limit:
                        return out
    return out


def implausible(att):
    """How many decoded objects hold values no real design has (misaligned reads produce these)."""
    if hasattr(att, '_bad'):
        return att._bad
    bad = att.r.bad_inserts
    frontier = att.reached - 768        # garbage right before the failure is expected: ignore it
    for o in att.r.load:
        if not isinstance(o, dict) or (not att.complete and o['_off'] > frontier):
            continue
        b = False
        for k, v in o.items():
            if k[0] == '_' or k == 'desc':           # library descriptions are free text
                continue
            if isinstance(v, str):
                if len(v) > 300 or any(ord(ch) < 32 and ch not in '\r\n\t' for ch in v):
                    b = True; break
            elif isinstance(v, int) and not isinstance(v, bool):
                if k in ('x', 'y') and abs(v) > 20000000:
                    b = True; break
                if k == 'rot' and abs(v) > 360000:
                    b = True; break
                if k in ('h', 'w', 'width', 'drill') and not (0 <= v < 1000000):
                    b = True; break
            elif isinstance(v, float):
                if v != v or (v != 0 and not (1e-6 < abs(v) < 1e6)):
                    b = True; break
                if k == 'scale' and not (0.001 < v < 100):
                    b = True; break
        bad += b
    att._bad = bad
    return bad


def content_signature(att):
    """Hash of what matters for conversion (positions, names, sizes), not byte offsets."""
    if hasattr(att, '_sig'):
        return att._sig
    items = []
    for o in att.r.load:
        if not isinstance(o, dict):
            continue
        items.append((o['_cls'],) + tuple(
            (k, v if not isinstance(v, (bytes, bytearray)) else bytes(v[:8]))
            for k, v in sorted(o.items()) if k[0] != '_' and isinstance(v, (int, float, str, bytes))))
    att._sig = hash(tuple(sorted(items)))
    return att._sig


def _score(att):
    """Higher is better: progress through the file, minus a heavy penalty per implausible object."""
    return att.reached - 4000 * implausible(att)


def _total_cost(att):
    return sum(cost(h) for h in att.hyps) + len(att.sibling)


def recover(data, hyps=None, budget_s=180, max_rounds=12, beam=6, log=None):
    """Beam search over layout hypotheses.  Returns (Attempt, changes)."""
    t0 = time.time()
    end = t0 + budget_s
    root = parse(data, list(hyps or []))
    states, best = [root], root
    rounds = 0
    while not best.complete and rounds < max_rounds and time.time() < end:
        rounds += 1
        pool, seen = [], set()
        for s in states:
            for c in _expand(data, s, end):
                key = (tuple(sorted(map(str, c.hyps))), tuple(sorted(c.unknown)), tuple(sorted(c.sibling)))
                if key not in seen:
                    seen.add(key)
                    pool.append(c)
        if not pool:
            break
        # a recovery is only believable if every reference field holds a type seen there before
        done = [c for c in pool if c.complete and not type_violations(c, 1)]
        if done:
            done.sort(key=lambda c: (implausible(c), _total_cost(c)))
            best = done[0]
            # several explanations that fit equally well but decode different content: say so
            top = [c for c in done if implausible(c) == implausible(best)]
            sigs = {content_signature(c) for c in top}
            best.ambiguous = len(sigs) > 1
            best.alternatives = [c.hyps for c in top if content_signature(c) != content_signature(best)][:3]
            break
        pool.sort(key=lambda c: (-_score(c), _total_cost(c)))
        states = pool[:beam]
        if _score(states[0]) > _score(best):
            best = states[0]
        if log:
            log('round %d: best reaches 0x%x, %d implausible, with %s' % (rounds, states[0].reached, implausible(states[0]),
                                                     '; '.join(describe(_change(h)) for h in states[0].hyps)))
    changes = [_change(h) for h in best.hyps]
    for c in sorted(best.sibling):
        sk = [o.get('_skipped', 0) for o in best.r.load if isinstance(o, dict) and o['_cls'] == c]
        changes.append({'kind': 'skipobj', 'cls': c, 'objects': len(sk), 'bytes': sum(sk)})
    best.rounds = rounds
    if getattr(best, 'ambiguous', False):
        changes.append({'kind': 'ambiguous', 'cls': '', 'alternatives': [
            '; '.join(describe(_change(h)) for h in alt) for alt in best.alternatives]})
    return best, changes


def _change(h):
    t = h[0]
    if t == 'bytes':
        return {'kind': 'bytes', 'cls': h[1], 'field': h[2], 'delta': h[3]}
    if t == 'insert':
        return {'kind': 'insert', 'cls': h[1], 'field': h[2], 'field_kind': h[3]}
    if t == 'absent':
        return {'kind': 'absent', 'cls': h[1], 'field': h[2]}
    if t == 'move':
        return {'kind': 'move', 'cls': h[1], 'field': h[2], 'to': h[3], 'field_kind': h[4]}
    if t == 'skip':
        return {'kind': 'skip', 'cls': h[1], 'bytes': h[2]}
    if t == 'objinraw':
        return {'kind': 'objinraw', 'cls': h[1], 'field': h[2]}
    return {'kind': 'skipobj', 'cls': h[1], 'objects': h[2], 'bytes': h[3]}


def describe(ch):
    k, c = ch['kind'], ch['cls']
    if k == 'ambiguous':
        return 'AMBIGUOUS: other explanations fit equally well but decode different content (%s)' % (
            ' | '.join(ch['alternatives']))
    fld = lambda f: 'the end' if f == 'end' else 'field %s' % f
    if k == 'skipobj':
        return 'skipped %d object%s of unknown class %s (%d bytes, each ending where the next begins)' % (
            ch['objects'], 's' if ch['objects'] != 1 else '', c, ch['bytes'])
    if k == 'skip':
        return 'skipped unknown class %s, %d-byte body' % (c, ch['bytes'])
    if k == 'bytes':
        d = ch['delta']
        if d > 0:
            return '%s: %d extra byte%s before %s' % (c, d, 's' if d != 1 else '', fld(ch['field']))
        return '%s: %s is %d byte%s shorter' % (c, fld(ch['field']), -d, 's' if d != -1 else '')
    if k == 'insert':
        return '%s: a new %s field before %s' % (c, {'str': 'text', 'obj': 'object'}.get(ch['field_kind'], ch['field_kind']), fld(ch['field']))
    if k == 'absent':
        return '%s: field %s no longer present' % (c, ch['field'])
    if k == 'objinraw':
        return '%s: field %s starts with an object reference (was always empty before)' % (c, ch['field'])
    if k == 'move':
        return '%s: field %s (%s) now stored before field %s' % (c, ch['field'], ch['field_kind'], ch['to'])
    return str(ch)
