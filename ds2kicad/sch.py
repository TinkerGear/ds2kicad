"""DesignSpark PCB schematic (.sch) -> KiCad 7+ (.kicad_sch)."""
import math, uuid, re
from .report import R
from .pcb import shape_items, arc_mid, q, f, of, i32, uid, fpname

U = 1e-4


def overline(t):
    return re.sub(r'__(.+?)__', r'~{\1}', t or '')


def hj(flags, flipped):
    """DesignSpark justification bits (16-17: 0 left, 1 right, 2 centre) -> KiCad keyword."""
    j = (flags >> 16) & 3
    if j == 3:
        R.unknown_value('text_justify', j, 'flags 0x%x' % flags)
    if j == 2:
        return ''
    return 'right' if (j == 1) != flipped else 'left'


def tnum(fp):
    return int.from_bytes(fp['t'][:4], 'little')


class SchWriter:
    def __init__(self, r, pcb=None, title='converted', project='converted'):
        self.r = r
        self.pcb = pcb
        self.title = title
        self.project = project
        self.root = uid()
        self.libsyms = {}          # key -> sexpr lines
        self.margin = 20.0

    # ---------------------------------------------------------------- coords
    def bounds(self):
        xs, ys = [], []
        for o in self.r.objs:
            c = o['_cls']
            if c in ('CSymbolInstance', 'CJunction', 'CFreeText', 'CNetName'):
                xs.append(o['x']); ys.append(o['y'])
            elif c == 'CTrackSegment':
                xs.append(o['x']); ys.append(o['y'])
            elif c == 'CFreeCopper' and o['owner'] is None:
                for s in o['shape']['segs']:
                    xs.append(s['x']); ys.append(s['y'])
        pad = 150000
        self.x0, self.x1 = min(xs) - pad, max(xs) + pad
        self.y0, self.y1 = min(ys) - pad, max(ys) + pad

    def X(self, x):
        return round((x - self.x0) * U, 4)

    def Y(self, y):
        return round((self.y1 - y) * U, 4)

    # ---------------------------------------------------------------- pads
    def pad_map(self, si):
        """symbol pin t -> footprint pad number (string), consistent with the PCB converter.

        The gate map lists one entry per symbol pin, in symbol-pin order; its `pin` field is the
        footprint pad number DesignSpark uses on the board (the `pad` field is the pad's name)."""
        ci = si['comp']
        pc = ci['component']['pcb'] if ci.get('component') else None
        gm = []
        if pc and pc.get('gatemaps') and pc['gatemaps']['items']:
            gm = pc['gatemaps']['items'][0]['pins']['items']
        names, used = {}, set()
        ts = sorted(tnum(pi['pad']) for pi in si['pads']['items'])
        for t in ts:
            cand = None
            if t - 1 < len(gm):
                for fld in ('pin', 'pad'):
                    v = gm[t - 1][fld]
                    if v and re.fullmatch(r'\d+', v):
                        cand = v
                        break
                if cand is None:
                    cand = gm[t - 1]['pad'] or str(t)
            else:
                R.fallback('symbol pin without a gate-map entry (pad number = pin number)')
                cand = str(t)
            if cand in used:                 # broken library gate map: keep pins distinct
                R.fallback('duplicate pad number in library gate map (spare pad used)')
                spare = [n for n in sorted(self.pcb_pads.get(ci['name'], {}), key=lambda v: (len(v), v))
                         if n not in used and n not in [g['pin'] for g in gm]]
                cand = spare[0] if spare else (str(t) if str(t) not in used else '%s_%d' % (cand, t))
            used.add(cand)
            names[t] = cand
        if any(not re.fullmatch(r'\d+', v) for v in names.values()) and self.pcb_pads:
            pp = self.pcb_pads.get(ci['name'], {})
            netpad = {}
            for num, nn in pp.items():
                netpad.setdefault(nn, []).append(num)
            for pi in si['pads']['items']:
                t = tnum(pi['pad'])
                if re.fullmatch(r'\d+', names[t]):
                    continue
                nn = pi['node']['net']['name'] if pi.get('node') and pi['node'].get('net') else None
                cand = [c for c in netpad.get(nn, []) if c not in used]
                if len(cand) == 1:
                    used.add(cand[0])
                    names[t] = cand[0]
        return names

    # ---------------------------------------------------------------- library symbol
    def is_power(self, si):
        pc = si['comp']['component']['pcb'] if si['comp'].get('component') else None
        scm = pc.get('scm') if pc else None
        if not scm:
            return False
        if len(si['pads']['items']) != 1:
            return False
        d = (scm.get('desc') or '').lower()
        return 'supply' in d or 'power' in d or scm.get('prefix') in ('REF', 'SUPPLY', 'GND', 'PWR') \
            or si['comp']['name'].startswith(('GND', 'SUPPLY', '+', 'VCC'))

    def lib_symbol(self, si, key, pinnames, padmap, power):
        sym = si['symbol']
        ox, oy = i32(sym['c'][0:4]), i32(sym['c'][4:8])
        L = ['    (symbol %s%s (in_bom %s) (on_board %s)' % (
            q(key), ' (power)' if power else '', 'no' if power else 'yes', 'no' if power else 'yes'),
             '      (pin_names (offset 0) hide) (pin_numbers hide)',
             '      (property "Reference" %s (at 0 0 0) (effects (font (size 1.27 1.27)) hide))' % q('#PWR' if power else 'U'),
             '      (property "Value" %s (at 0 0 0) (effects (font (size 1.27 1.27)) hide))' % q(key.split(':')[-1]),
             '      (property "Footprint" "" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))',
             '      (property "Datasheet" "" (at 0 0 0) (effects (font (size 1.27 1.27)) hide))']
        unitname = key.split(':')[-1]
        L.append('      (symbol %s' % q(unitname + '_0_1'))

        def lc(x, y):
            return (x - ox) * U, (y - oy) * U          # lib symbols are y-up, same as DesignSpark
        for fc in (sym['coppers']['items'] if sym.get('coppers') else []):
            w = (fc['style']['width'] if fc.get('style') else 0) * U
            filled = fc.get('b') == 1
            items, closed = shape_items(fc['shape'], closed_hint=filled)
            if not items:
                continue
            if all(it[0] == 'line' for it in items):
                pts = [lc(*items[0][1])] + [lc(*it[2]) for it in items]
                L.append('        (polyline (pts %s) (stroke (width %s) (type default)) (fill (type %s)))' % (
                    ' '.join('(xy %s %s)' % (f(x), f(y)) for x, y in pts), f(w), 'outline' if filled else 'none'))
            else:
                for it in items:
                    if it[0] == 'line':
                        a, b = lc(*it[1]), lc(*it[2])
                        L.append('        (polyline (pts (xy %s %s) (xy %s %s)) (stroke (width %s) (type default)) (fill (type none)))' % (
                            f(a[0]), f(a[1]), f(b[0]), f(b[1]), f(w)))
                    else:
                        a, m, b = lc(*it[1]), lc(*it[2]), lc(*it[3])
                        L.append('        (arc (start %s %s) (mid %s %s) (end %s %s) (stroke (width %s) (type default)) (fill (type %s)))' % (
                            f(a[0]), f(a[1]), f(m[0]), f(m[1]), f(b[0]), f(b[1]), f(w), 'outline' if filled else 'none'))
        for ft in (sym['texts']['items'] if sym.get('texts') else []):
            if ft['text']:
                x, y = lc(ft['x'], ft['y'])
                h = ft['style']['h'] * U if ft.get('style') else 1.27
                L.append('        (text %s (at %s %s %s) (effects (font (size %s %s)) (justify left bottom)))' % (
                    q(ft['text']), f(x), f(y), '90' if (ft['rot'] // 1000) % 180 else '0', f(h), f(h)))
        # pin name / number texts at their DesignSpark positions
        for fp in sym['pads']['items']:
            t = tnum(fp)
            for vp in (fp['valpos']['items'] if fp.get('valpos') else []):
                if not vp.get('u2') or power:
                    continue
                if vp['kind'] == 32:
                    txt = pinnames.get(t, '')
                elif vp['kind'] == 64:
                    txt = padmap.get(t, str(t)) if not power else ''
                else:
                    continue
                if not txt or (vp['kind'] == 32 and txt == padmap.get(t)):
                    continue
                x, y = lc(vp['x'], vp['y'])
                h = vp['style']['h'] * U if vp.get('style') else 1.27
                L.append('        (text %s (at %s %s %s) (effects (font (size %s %s)) (justify %s %s)))' % (
                    q(txt), f(x), f(y), '90' if (vp['rot'] // 1000) % 180 else '0', f(h), f(h),
                    hj(vp['flags'], (vp['rot'] // 1000) % 360 >= 180),
                    'top' if (vp['rot'] // 1000) % 360 >= 180 else 'bottom'))
        L.append('      )')
        L.append('      (symbol %s' % q(unitname + '_1_1'))
        for fp in sym['pads']['items']:
            t = tnum(fp)
            x, y = lc(fp['x'], fp['y'])
            etype = 'power_in' if power else 'passive'
            L.append('        (pin %s line (at %s %s 0) (length 0)%s (name %s (effects (font (size 1.27 1.27)))) (number %s (effects (font (size 1.27 1.27)))))' % (
                etype, f(x), f(y), ' hide' if power else '', q(pinnames.get(t, '~') or '~'), q(padmap.get(t, str(t)))))
        L.append('      )')
        L.append('    )')
        return L

    # ---------------------------------------------------------------- instances
    def attrs(self, ci):
        out = {}
        pc = ci['component']['pcb'] if ci.get('component') else None
        for src in (ci.get('attrs'), pc.get('attrs') if pc else None):
            if src:
                for a in src['items']:
                    if a.get('name') and a['value'] and a['name']['name'] not in out:
                        out[a['name']['name']] = a['value']
        return out

    def field_pos(self, si, mask):
        for vp in (si['valpos']['items'] if si.get('valpos') else []):
            if vp['kind'] & mask:
                return vp
        return None

    def instance(self, si):
        ci = si['comp']
        ref = ci['name']
        pc = ci['component']['pcb'] if ci.get('component') else None
        scm = pc.get('scm') if pc else None
        power = self.is_power(si)
        padmap = self.pad_map(si)
        gate = scm['gates']['items'][0] if scm and scm.get('gates') and scm['gates']['items'] else None
        pinnames = {}
        for fp in si['symbol']['pads']['items']:
            t = tnum(fp)
            if gate and t - 1 < len(gate['pins']):
                pinnames[t] = overline(gate['pins'][t - 1])
        at = self.attrs(ci)
        if power:
            pi = si['pads']['items'][0]
            netname = pi['node']['net']['name'] if pi.get('node') and pi['node'].get('net') else (scm['name'] if scm else ref)
            value = netname
            key = 'DesignSpark:PWR_' + re.sub(r'[^A-Za-z0-9_+.-]', '_', si['symbol']['name']) + '_' + re.sub(r'[^A-Za-z0-9_+.-]', '_', netname)
            ref_out = '#PWR' + re.sub(r'\D', '', ref).zfill(3) if re.search(r'\d', ref) else '#PWR' + ref
        else:
            value = at.get('Value') or (scm['name'] if scm else '') or si['symbol']['name']
            key = 'DesignSpark:' + re.sub(r'[^A-Za-z0-9_+.-]', '_', si['symbol']['name'])
            if scm:
                key += '__' + re.sub(r'[^A-Za-z0-9_+.-]', '_', scm['name'])
            ref_out = ref
            if any(padmap[t] != str(t) for t in padmap):
                key += '__' + '_'.join(re.sub(r'[^A-Za-z0-9]', '', padmap[t]) for t in sorted(padmap))[:40]
        if power:
            pinnames = {t: value for t in pinnames} or {1: value}
        if key not in self.libsyms:
            self.libsyms[key] = self.lib_symbol(si, key, pinnames, padmap, power)
        rot = (si.get('rot') or 0) / 1000.0
        mirror = si['b'][4] == 1 if si.get('b') else False
        x, y = self.X(si['x']), self.Y(si['y'])
        fp = ('DesignSpark:' + pc['name'].replace('/', '_')) if pc and pc.get('name') else ''
        if ref in self.pcb_fp:
            fp = 'DesignSpark:' + self.pcb_fp[ref]
        L = ['  (symbol (lib_id %s) (at %s %s %s)%s (unit 1) (in_bom %s) (on_board %s) (dnp no)' % (
            q(key), f(x), f(y), f((-rot if mirror else rot) % 360), ' (mirror y)' if mirror else '',
            'no' if power else 'yes', 'no' if power else 'yes'),
             '    (uuid %s)' % q(uid())]

        def prop(name, val, vp, hide=False, idx=0):
            if vp is not None:
                px, py = self.X(vp['x']), self.Y(vp['y'])
                arot = (vp['rot'] // 1000) % 360
                ang = ((arot - rot) % 180)
                h = vp['style']['h'] * U if vp.get('style') else 1.27
                hidden = hide or not vp.get('u2')
                right = hj(vp.get('flags', 0), arot >= 180)
            else:
                px, py, ang, h, hidden, right = x, y, 0, 1.27, True, 'left'
            top = vp is not None and arot >= 180
            if vp is not None and name == 'Value' and vp['kind'] & 1:
                # DesignSpark stacks name and value in one block: put value on the next line
                d = h * 1.6
                rr = math.radians(arot)
                px += d * math.sin(rr)
                py += d * math.cos(rr)
            return '    (property %s %s (at %s %s %s) (effects (font (size %s %s)) (justify %s %s)%s))' % (
                q(name), q(val), f(px), f(py), f(ang), f(h), f(h), right,
                'top' if top else 'bottom', ' hide' if hidden else '')
        L.append(prop('Reference', ref_out, self.field_pos(si, 1), hide=power))
        L.append(prop('Value', value, self.field_pos(si, 16)))
        L.append(prop('Footprint', fp, None, hide=True))
        L.append(prop('Datasheet', at.get('Datasheet Link', ''), None, hide=True))
        for k, v in at.items():
            if k not in ('Value', 'Datasheet Link'):
                L.append(prop(k, v, None, hide=True))
        if scm and scm.get('desc') and len(scm['desc']) < 200:
            L.append(prop('Description', scm['desc'], None, hide=True))
        for t in sorted(padmap):
            L.append('    (pin %s (uuid %s))' % (q(padmap[t]), q(uid())))
        L.append('    (instances (project %s (path %s (reference %s) (unit 1))))' % (
            q(self.project), q('/' + self.root), q(ref_out)))
        L.append('  )')
        return L

    def connection_points(self):
        """Points where something connects, keyed by net name."""
        r = self.r
        pts = {}
        for t in of(r, 'CTrack'):
            c = t.get('owner')
            nn = c['net']['name'] if c and c.get('net') else None
            for g in t['segs']:
                pts.setdefault(nn, set()).add((g['x'], g['y']))
        for n in of(r, 'CNode'):
            if n.get('net'):
                pts.setdefault(n['net']['name'], set()).add((n['x'], n['y']))
        return pts

    def planar_wires(self):
        from fractions import Fraction
        segs = []
        segnet = {}
        for t in of(self.r, 'CTrack'):
            c = t.get('owner')
            nn = c['net']['name'] if c and c.get('net') else None
            sg = t['segs']
            for a, b in zip(sg, sg[1:]):
                p, q2 = (a['x'], a['y']), (b['x'], b['y'])
                if p != q2:
                    segs.append((p, q2))
                    segnet[(p, q2)] = nn
        # group by supporting line: direction reduced to lowest terms, offset = cross product
        from math import gcd
        groups = {}
        for p, q2 in segs:
            dx, dy = q2[0] - p[0], q2[1] - p[1]
            g = gcd(abs(dx), abs(dy))
            dx, dy = dx // g, dy // g
            if dx < 0 or (dx == 0 and dy < 0):
                dx, dy = -dx, -dy
            off = dx * p[1] - dy * p[0]
            groups.setdefault((dx, dy, off), []).append((p, q2))
        self._segnet = segnet
        cps = self.connection_points()
        out = []
        for (dx, dy, off), lst in groups.items():
            # parametrise along the line by t = x*dx + y*dy
            def tp(pt):
                return pt[0] * dx + pt[1] * dy
            iv = sorted(tuple(sorted((tp(p), tp(q2)))) for p, q2 in lst)
            merged = []
            for lo, hi in iv:
                if merged and lo <= merged[-1][1]:
                    merged[-1][1] = max(merged[-1][1], hi)
                else:
                    merged.append([lo, hi])
            # a reference point on the line to convert t back to xy
            p0 = lst[0][0]
            n2 = dx * dx + dy * dy
            nets = {self._segnet[sg] for sg in lst}
            cand = set()
            for nn in nets:
                cand |= cps.get(nn, set())
            on_line = [pt for pt in cand if dx * pt[1] - dy * pt[0] == off]
            for lo, hi in merged:
                cuts = sorted({tp(pt) for pt in on_line if lo < tp(pt) < hi})
                bounds = [lo] + cuts + [hi]
                for t0, t1 in zip(bounds, bounds[1:]):
                    def xy(tv):
                        k = Fraction(tv - tp(p0), n2)
                        return (p0[0] + k * dx, p0[1] + k * dy)
                    a, b = xy(t0), xy(t1)
                    out.append('  (wire (pts (xy %s %s) (xy %s %s)) (stroke (width 0) (type default)) (uuid %s))' % (
                        f(self.X(float(a[0]))), f(self.Y(float(a[1]))), f(self.X(float(b[0]))), f(self.Y(float(b[1]))), q(uid())))
        return out

    # ---------------------------------------------------------------- build
    def build(self):
        r = self.r
        self.bounds()
        self.pcb_pads = {}
        self.pcb_fp = {}
        if self.pcb is not None:
            for si in of(self.pcb, 'CSymbolInstance'):
                self.pcb_fp[si['comp']['name']] = fpname(si['symbol']['name'])
                d = self.pcb_pads.setdefault(si['comp']['name'], {})
                for pi in si['pads']['items']:
                    d[str(tnum(pi['pad']))] = pi['node']['net']['name'] if pi.get('node') and pi['node'].get('net') else None
        body = []
        # wires.  DesignSpark tolerates overlapping and doubled-back segments, which KiCad's
        # loader merges (and can lose connection points doing so).  Re-planarise: merge
        # collinear overlaps, then split at every point something connects to.
        body.extend(self.planar_wires())
        for j in of(r, 'CJunction'):
            body.append('  (junction (at %s %s) (diameter 0) (color 0 0 0 0) (uuid %s))' % (
                f(self.X(j['x'])), f(self.Y(j['y'])), q(uid())))
        # islands (node groups joined by drawn wires)
        parent = {}

        def find(a):
            while parent.setdefault(a, a) != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a
        for c in of(r, 'CConnection'):
            if c.get('n1') is not None and c.get('n2') is not None:
                parent[find(c['n2']['_idx'])] = find(c['n1']['_idx'])
        powered = set()
        for si in of(r, 'CSymbolInstance'):
            if self.is_power(si):
                for pi in si['pads']['items']:
                    if pi.get('node') is not None:
                        powered.add(find(pi['node']['_idx']))
        self.powered = powered
        self.power_nets = set()
        self.label_nets = set()
        for si in of(r, 'CSymbolInstance'):
            if self.is_power(si):
                for pi in si['pads']['items']:
                    if pi.get('node') is not None and pi['node'].get('net'):
                        self.power_nets.add(pi['node']['net']['name'])
        # net labels: anchor on the node they name
        for nn in of(r, 'CNetName'):
            node = nn['owner']
            if not node or not node.get('net'):
                continue
            if find(node['_idx']) in powered:
                continue
            name = node['net']['name']
            ang = (nn['rot'] / 1000.0) % 360
            h = nn['style']['h'] * U if nn.get('style') else 1.27
            self.label_nets.add(name)
            body.append('  (label %s (at %s %s %s) (fields_autoplaced) (effects (font (size %s %s)) (justify left bottom)) (uuid %s))' % (
                q(name), f(self.X(node['x'])), f(self.Y(node['y'])), f(ang % 180), f(h), f(h), q(uid())))
        # nets whose parts are joined only logically (no drawn wire): give every
        # unlabeled island a label so KiCad merges them like DesignSpark does
        labelled = set(powered)
        for nn in of(r, 'CNetName'):
            if nn['owner'] is not None:
                labelled.add(find(nn['owner']['_idx']))
        islands = {}
        for n in of(r, 'CNode'):
            if n.get('net') is None:
                continue
            islands.setdefault((n['net']['_idx'], find(n['_idx'])), []).append(n)
        nets_multi = {}
        for (net, root), nodes in islands.items():
            nets_multi.setdefault(net, []).append((root, nodes))
        for net, isl in nets_multi.items():
            if len(isl) < 2:
                continue
            for root, nodes in isl:
                if root in labelled:
                    continue
                pins = [n for n in nodes if n.get('item') is not None and n['item']['_cls'] == 'CPadInstance']
                if not pins:
                    continue
                n = pins[0]
                self.label_nets.add(n['net']['name'])
                body.append('  (label %s (at %s %s 0) (fields_autoplaced) (effects (font (size 1.27 1.27)) (justify left bottom)) (uuid %s))' % (
                    q(n['net']['name']), f(self.X(n['x'])), f(self.Y(n['y'])), q(uid())))
        # explicit no-connect flags on pins that DesignSpark left without a net
        for si in of(r, 'CSymbolInstance'):
            sym = si['symbol']
            ox, oy = i32(sym['c'][0:4]), i32(sym['c'][4:8])
            a = math.radians((si.get('rot') or 0) / 1000.0)
            m = si['b'][4] == 1 if si.get('b') else False
            for pi in si['pads']['items']:
                if pi.get('node') is not None or self.is_power(si):
                    continue
                lx, ly = pi['pad']['x'] - ox, pi['pad']['y'] - oy
                if m:
                    lx = -lx
                x = si['x'] + lx * math.cos(a) - ly * math.sin(a)
                y = si['y'] + lx * math.sin(a) + ly * math.cos(a)
                body.append('  (no_connect (at %s %s) (uuid %s))' % (f(self.X(round(x))), f(self.Y(round(y))), q(uid())))
        # free text
        for ft in of(r, 'CFreeText'):
            if ft['owner'] is None and ft['text']:
                h = ft['style']['h'] * U if ft.get('style') else 2.54
                for k, line in enumerate(ft['text'].split('\r\n')):
                    body.append('  (text %s (at %s %s %s) (effects (font (size %s %s)) (justify left bottom)) (uuid %s))' % (
                        q(line), f(self.X(ft['x'])), f(self.Y(ft['y']) + k * h * 1.6), f((ft['rot'] / 1000.0) % 360), f(h), f(h), q(uid())))
        # graphics (frames, boxes)
        for fc in of(r, 'CFreeCopper'):
            if fc['owner'] is not None:
                continue
            items, closed = shape_items(fc['shape'])
            w = (fc['style']['width'] if fc.get('style') else 0) * U
            for it in items:
                if it[0] == 'line':
                    a, b = it[1], it[2]
                    body.append('  (polyline (pts (xy %s %s) (xy %s %s)) (stroke (width %s) (type default)) (uuid %s))' % (
                        f(self.X(a[0])), f(self.Y(a[1])), f(self.X(b[0])), f(self.Y(b[1])), f(w), q(uid())))
                else:
                    a, m, b = it[1], it[2], it[3]
                    body.append('  (arc (start %s %s) (mid %s %s) (end %s %s) (stroke (width %s) (type default)) (fill (type none)) (uuid %s))' % (
                        f(self.X(a[0])), f(self.Y(a[1])), f(self.X(m[0])), f(self.Y(m[1])), f(self.X(b[0])), f(self.Y(b[1])), f(w), q(uid())))
        # symbols
        syms = []
        for si in of(r, 'CSymbolInstance'):
            if si.get('symbol') is None:
                continue
            syms.extend(self.instance(si))
        w = (self.x1 - self.x0) * U
        h = (self.y1 - self.y0) * U
        head = ['(kicad_sch (version 20230121) (generator ds2kicad)',
                '  (uuid %s)' % q(self.root),
                '  (paper "User" %s %s)' % (f(math.ceil(w)), f(math.ceil(h))),
                '  (title_block (title %s) (comment 1 "Converted from DesignSpark PCB by ds2kicad"))' % q(self.title),
                '  (lib_symbols']
        for k in sorted(self.libsyms):
            head.extend(self.libsyms[k])
        head.append('  )')
        tail = ['  (sheet_instances (path "/" (page "1")))', ')']
        return head + body + syms + tail

    def write(self, path):
        txt = '\n'.join(self.build()) + '\n'
        open(path, 'w').write(txt)
        return txt

    def write_library(self, path):
        out = ['(kicad_symbol_lib (version 20220914) (generator ds2kicad)']
        for k in sorted(self.libsyms):
            lines = list(self.libsyms[k])
            lines[0] = lines[0].replace(q(k), q(k.split(':', 1)[1]), 1)
            out.extend(l[2:] for l in lines)
        out.append(')')
        open(path, 'w').write('\n'.join(out) + '\n')

    def kicad_net_names(self):
        """DesignSpark net name -> the name KiCad will give it from this schematic."""
        m = {}
        for n in self.label_nets:
            m[n] = '/' + n
        for n in self.power_nets:
            m[n] = n
        return m
