"""DesignSpark PCB (.pcb) -> KiCad 7+ (.kicad_pcb)."""
import math, uuid, re
from collections import OrderedDict
from .report import R

U = 1e-4            # DesignSpark database unit = 0.1 um  ->  mm


def fpname(n):
    return re.sub(r'[\\/:*?"<>|]', '_', n)


def uid():
    return str(uuid.uuid4())


def q(s):
    """KiCad s-expression string: escape backslash and quote; line breaks become \\n (DesignSpark
    multi-line texts use CR LF), and other control characters are dropped."""
    s = str(s).replace('\\', '\\\\').replace('"', '\\"').replace('\r\n', '\n').replace('\r', '\n')
    s = s.replace('\n', '\\n').replace('\t', ' ')
    return '"' + ''.join(c for c in s if ord(c) >= 32) + '"'


def f(v):
    s = ('%.4f' % v).rstrip('0').rstrip('.')
    return '0' if s in ('-0', '') else s


def of(r, cls):
    return [o for o in r.objs if o['_cls'] == cls]


def i32(b):
    return int.from_bytes(b[:4], 'little', signed=True)


def arc_mid(x1, y1, x2, y2, sweep_deg):
    """Point halfway along an arc from p1 to p2 sweeping sweep_deg (CCW +) in a y-up frame."""
    a = math.radians(sweep_deg)
    dx, dy = x2 - x1, y2 - y1
    chord = math.hypot(dx, dy)
    if chord == 0 or abs(a) < 1e-9:
        return None
    rad = chord / (2 * math.sin(abs(a) / 2))
    mx, my = (x1 + x2) / 2, (y1 + y2) / 2
    # distance from chord midpoint to centre
    h = math.sqrt(max(rad * rad - (chord / 2) ** 2, 0))
    nx, ny = -dy / chord, dx / chord          # left normal (CCW side)
    s = 1 if a > 0 else -1
    if abs(a) > math.pi:
        cx, cy = mx - s * nx * h, my - s * ny * h
    else:
        cx, cy = mx + s * nx * h, my + s * ny * h
    a1 = math.atan2(y1 - cy, x1 - cx)
    am = a1 + a / 2
    return cx + rad * math.cos(am), cy + rad * math.sin(am)


def shape_items(shape, closed_hint=False):
    """Return list of ('line',p1,p2) / ('arc',p1,pm,p2) in DS coords."""
    segs = shape['segs']
    pts = [(s['x'], s['y'], i32(s['a']) / 1000.0) for s in segs]
    out = []
    n = len(pts)
    if n < 2:
        return out, False
    closed = closed_hint or segs[-1].get('next') is segs[0]
    rng = n if closed else n - 1
    for i in range(rng):
        x1, y1, sw = pts[i]
        x2, y2, _ = pts[(i + 1) % n]
        if (x1, y1) == (x2, y2) and sw == 0:
            continue
        if sw:
            if (x1, y1) == (x2, y2):          # full circle from a single point is not representable
                continue
            m = arc_mid(x1, y1, x2, y2, sw)
            out.append(('arc', (x1, y1), m, (x2, y2)))
        else:
            out.append(('line', (x1, y1), (x2, y2)))
    return out, closed


SILK_CODES = {0x24: 'F.SilkS', 0x25: 'F.Fab'}
PAD_LAYERS = {'[All]', '[Through Hole]', '[Top]', '[Bottom]', 'Top Copper', 'Bottom Copper'}


def shape_layer(shape, default='F.SilkS'):
    code = shape['t'][20] if len(shape['t']) > 20 else 0
    if code not in SILK_CODES:
        R.unknown_value('shape_layer_code', code, 'shape #%d' % shape['_idx'])
    return SILK_CODES.get(code, default)


class PcbWriter:
    def __init__(self, r, title='converted'):
        self.r = r
        self.title = title
        b = of(r, 'CBoard')[0]
        xs = [s['x'] for s in b['shape']['segs']]
        ys = [s['y'] for s in b['shape']['segs']]
        self.ox = min(xs)
        self.oy = max(ys)
        self.origin = 20.0          # mm margin from KiCad page corner
        self.nets = OrderedDict()
        self.nets[''] = 0
        self.lines = []
        self.libfps = {}

    # -- coordinate helpers -------------------------------------------------
    def X(self, x):
        return (x - self.ox) * U + self.origin

    def Y(self, y):
        return (self.oy - y) * U + self.origin

    sox = soy = 0

    def rel(self, x, y):
        return (x - self.sox) * U, -(y - self.soy) * U

    netmap = {}
    ncnets = {}

    def net(self, name):
        if name is None:
            return 0
        name = self.netmap.get(name, name)
        if name not in self.nets:
            self.nets[name] = len(self.nets)
        return self.nets[name]

    def netref(self, name):
        if not name:
            return ''
        return ' (net %d %s)' % (self.net(name), q(self.netmap.get(name, name)))

    # -- layers ---------------------------------------------------------------
    def copper_layers(self):
        """Ordered DesignSpark electrical layers -> KiCad copper names."""
        elec = []
        for L in of(self.r, 'CLayer'):
            t = L.get('type')
            if t is not None and t.get('name') == 'Electrical':
                elec.append(L)
        # keep file order but ensure Top first / Bottom last
        top = [L for L in elec if 'Top' in L['name']]
        bot = [L for L in elec if 'Bottom' in L['name']]
        mid = [L for L in elec if L not in top and L not in bot]
        order = top + mid + bot
        names = {}
        for i, L in enumerate(order):
            if i == 0:
                names[L['_idx']] = 'F.Cu'
            elif i == len(order) - 1:
                names[L['_idx']] = 'B.Cu'
            else:
                names[L['_idx']] = 'In%d.Cu' % i
        self.layer_by_idx = names
        self.ordered = order
        return order

    NAMED = {'top silkscreen': 'F.SilkS', 'bottom silkscreen': 'B.SilkS', 'documentation': 'F.Fab',
             'top documentation': 'F.Fab', 'bottom documentation': 'B.Fab',
             'top solder mask': 'F.Mask', 'bottom solder mask': 'B.Mask', 'top paste mask': 'F.Paste',
             'bottom paste mask': 'B.Paste', 'board outline': 'Edge.Cuts', 'top assembly': 'F.Fab',
             'bottom assembly': 'B.Fab', 'top courtyard': 'F.CrtYd', 'bottom courtyard': 'B.CrtYd'}

    def layer_code(self, code, default='F.SilkS'):
        """DesignSpark graphics refer to their layer by its archive object index."""
        load = self.r.reader.load if hasattr(self.r, 'reader') else self.r.load
        L = load[code] if 0 < code < len(load) else None
        if not isinstance(L, dict) or L.get('_cls') not in ('CLayer', 'CLayerSpan'):
            R.unknown_value('layer_reference', 'not a layer' if code else 'none', 'object #%d -> %s' % (code, default))
            return default
        if L['_idx'] in self.layer_by_idx:
            return self.layer_by_idx[L['_idx']]
        n = L['name'].lower()
        if n in self.NAMED:
            return self.NAMED[n]
        if 'silk' in n:
            return 'B.SilkS' if 'bottom' in n else 'F.SilkS'
        R.unknown_value('layer_name', L['name'], 'mapped to Dwgs.User')
        return 'Dwgs.User'

    def kl(self, layer, default='F.Cu'):
        if layer is None:
            return default
        return self.layer_by_idx.get(layer['_idx'], default)

    # -- pads -------------------------------------------------------------------
    def pad_sexpr(self, fp_pad, number, abs_rot, netname, fp_rot, style=None):
        st = style or fp_pad['style']
        w = st['w'] * U
        h = (st['h'] or st['w']) * U
        drill = st['drill'] * U
        lname = fp_pad['layer']['name'] if fp_pad['layer'] else '[Top]'
        if lname not in PAD_LAYERS:
            R.unknown_value('pad_layer', lname, 'pad style %r' % st['name'])
        smd = drill == 0 and lname not in ('[All]', '[Through Hole]')
        shape = st['shape']
        if shape == 0:
            h = w
            kshape = 'circle'
        elif shape == 1:                  # square: DesignSpark ignores the height field
            h = w
            kshape = 'rect'
        elif shape == 2:
            kshape = 'rect'
        elif shape == 9:
            kshape = 'octagon'
        else:
            R.unknown_value('pad_shape', shape, 'pad style %r -> roundrect' % st['name'])
            kshape = 'roundrect'
        npth = False
        if drill and drill >= min(w, h) - 1e-6:
            npth = True
            w = h = drill
            kshape = 'circle'
        px, py = self.rel(fp_pad['x'], fp_pad['y'])
        ang = (fp_rot + fp_pad['rot'] / 1000.0) % 360
        s = '    (pad %s %s %s (at %s %s %s) (size %s %s)' % (
            q(number), 'smd' if smd else ('np_thru_hole' if npth else 'thru_hole'),
            'roundrect' if kshape == 'octagon' else kshape,
            f(px), f(py), f(ang), f(w), f(h))
        if drill:
            if kshape == 'oval' and abs(w - h) > 1e-6 and drill < min(w, h) - 1e-6:
                s += ' (drill %s)' % f(drill)
            else:
                s += ' (drill %s)' % f(drill)
        if smd:
            if lname in ('[Bottom]', 'Bottom Copper'):
                s += ' (layers "B.Cu" "B.Paste" "B.Mask")'
            else:
                s += ' (layers "F.Cu" "F.Paste" "F.Mask")'
        else:
            s += ' (layers "*.Cu" "*.Mask")'
        if kshape == 'octagon':
            s += ' (roundrect_rratio 0) (chamfer_ratio 0.2929) (chamfer top_left top_right bottom_left bottom_right)'
        elif kshape == 'roundrect':
            s += ' (roundrect_rratio 0.25)'
        if not npth:
            s += self.netref(netname)
        s += ' (uuid %s))' % q(uid())
        return s

    # -- footprints -----------------------------------------------------------
    def graphic(self, kind, pts, layer, width, indent='    ', fp=True, fill=False):
        pre = 'fp_' if fp else 'gr_'
        if kind == 'line':
            (a, b) = pts
            return '%s(%sline (start %s %s) (end %s %s) (stroke (width %s) (type solid)) (layer %s) (uuid %s))' % (
                indent, pre, f(a[0]), f(a[1]), f(b[0]), f(b[1]), f(width), q(layer), q(uid()))
        if kind == 'arc':
            (a, m, b) = pts
            return '%s(%sarc (start %s %s) (mid %s %s) (end %s %s) (stroke (width %s) (type solid)) (layer %s) (uuid %s))' % (
                indent, pre, f(a[0]), f(a[1]), f(m[0]), f(m[1]), f(b[0]), f(b[1]), f(width), q(layer), q(uid()))
        if kind == 'poly':
            p = ' '.join('(xy %s %s)' % (f(x), f(y)) for x, y in pts)
            return '%s(%spoly (pts %s) (stroke (width %s) (type solid)) (fill %s) (layer %s) (uuid %s))' % (
                indent, pre, p, f(width), 'solid' if fill else 'none', q(layer), q(uid()))

    def copper_graphics(self, fc, tf, fp=True):
        """tf: function (x,y) DS -> kicad coords."""
        shape = fc['shape']
        if shape is None:
            return []
        width = (fc['style']['width'] if fc['style'] else 0) * U
        layer = self.layer_code(shape['layer']['_idx'] if shape.get('layer') else 0)
        filled = fc.get('b') == 1
        items, closed = shape_items(shape, closed_hint=filled)
        out = []
        if filled and all(k[0] == 'line' for k in items) and items:
            pts = [tf(*it[1]) for it in items]
            out.append(self.graphic('poly', pts, layer, width, fp=fp, fill=True))
            return out
        for it in items:
            if it[0] == 'line':
                out.append(self.graphic('line', (tf(*it[1]), tf(*it[2])), layer, width, fp=fp))
            else:
                out.append(self.graphic('arc', (tf(*it[1]), tf(*it[2]), tf(*it[3])), layer, width, fp=fp))
        return out

    @staticmethod
    def hjust(flags):
        j = (flags >> 16) & 3
        if j == 3:
            R.unknown_value('text_justify', j, 'flags 0x%x' % flags)
        return {0: 'left', 1: 'right', 2: ''}.get(j, 'left')

    def text_sexpr(self, kind, text, x, y, rot, style, layer, indent='    ', hide=False, fp=True, flags=0):
        hgt = (style['h'] if style else 12700) * U
        sw = (style['w'] if style else 1270) * U
        tag = ('fp_text %s %s' % (kind, q(text))) if fp else ('gr_text %s' % q(text))
        mir = ' mirror' if layer.startswith('B.') else ''
        hj = self.hjust(flags)
        return '%s(%s (at %s %s %s) (layer %s)%s (uuid %s) (effects (font (size %s %s) (thickness %s)) (justify %s%s)))' % (
            indent, tag, f(x), f(y), f(rot), q(layer), ' hide' if hide else '', q(uid()),
            f(hgt), f(hgt), f(max(sw, 0.05)), (hj + ' bottom').strip(), mir)

    def footprint(self, si, as_lib=False):
        ci = si['comp']
        ref = ci['name']
        sym = si['symbol']
        rot = (si.get('rot') or 0) / 1000.0
        x, y = self.X(si['x']), self.Y(si['y'])
        value = ''
        attrs = {}
        for src in (ci.get('attrs'), ci['component']['pcb'].get('attrs') if ci.get('component') and ci['component'].get('pcb') else None):
            if src:
                for a in src['items']:
                    if a['name'] and a['value'] and a['name']['name'] not in attrs:
                        attrs[a['name']['name']] = a['value']
        value = attrs.get('Value', '')
        pcbc = ci['component']['pcb'] if ci.get('component') else None
        if not value and pcbc and pcbc.get('scm'):
            value = pcbc['scm'].get('name', '')
        lib = sym['name']
        self.sox = i32(sym['c'][0:4]); self.soy = i32(sym['c'][4:8])
        L = []
        if as_lib:
            L.append('(footprint %s (version 20221018) (generator ds2kicad) (layer "F.Cu")' % q(fpname(lib)))
            L.append('  (descr %s)' % q('Converted from DesignSpark footprint ' + lib))
        else:
            L.append('  (footprint %s (layer "F.Cu") (uuid %s) (at %s %s %s)' % (
                q('DesignSpark:' + fpname(lib)), q(uid()), f(x), f(y), f(rot)))
        islib = as_lib
        # reference position: value-position of kind 1 (absolute)
        refpos = None
        for vp in (si['valpos']['items'] if si.get('valpos') else []):
            if vp['kind'] == 1:
                refpos = vp
        ca, sa = math.cos(math.radians(rot)), math.sin(math.radians(rot))

        def to_local(ax, ay):
            # absolute kicad -> footprint-local (kicad rotates CCW visually; in y-down that is
            # local = R(-rot) applied with y-down convention)
            dx, dy = ax - x, ay - y
            return dx * ca - dy * sa, dx * sa + dy * ca
        if refpos:
            lx, ly = to_local(self.X(refpos['x']), self.Y(refpos['y']))
            L.append(self.text_sexpr('reference', 'REF**' if islib else ref, lx, ly, ((refpos['rot'] / 1000.0) - (rot if islib else 0)) % 360,
                                     refpos['style'], 'F.SilkS',
                                     hide=not refpos.get('u2'), flags=refpos.get('flags', 0)))
        else:
            L.append(self.text_sexpr('reference', 'REF**' if islib else ref, 0, 0, 0 if islib else rot, None, 'F.SilkS'))
        L.append(self.text_sexpr('value', lib if islib else (value or lib), 0, 0, 0 if islib else rot, None, 'F.Fab', hide=True))
        if not islib:
            for k, v in attrs.items():
                if k != 'Value' and v:
                    L.append('    (property %s %s)' % (q(k), q(v)))

        def tf(px, py):
            return self.rel(px, py)
        for fc in (sym['coppers']['items'] if sym.get('coppers') else []):
            L.extend(self.copper_graphics(fc, tf))
        for ft in (sym['texts']['items'] if sym.get('texts') else []):
            if ft['text']:
                lx, ly = self.rel(ft['x'], ft['y'])
                L.append('    (fp_text user %s (at %s %s %s) (layer "F.SilkS") (uuid %s) (effects (font (size %s %s) (thickness %s)) (justify left bottom)))' % (
                    q(ft['text']), f(lx), f(ly), f(((0 if islib else rot) + ft['rot'] / 1000.0) % 360), q(uid()),
                    f(ft['style']['h'] * U), f(ft['style']['h'] * U), f(max(ft['style']['w'] * U, 0.05))))
        # pads
        padnet, padstyle = {}, {}
        for pi in (si['pads']['items'] if si.get('pads') else []):
            if pi.get('pad') is not None:
                nn = pi['node']['net']['name'] if pi.get('node') and pi['node'].get('net') else None
                padnet[pi['pad']['_idx']] = nn
                if pi.get('style') is not None:          # pad edited on the board
                    padstyle[pi['pad']['_idx']] = pi['style']
                    R.fallback('pad with a board-level style override (footprint differs from library)')
        for fp_pad in sym['pads']['items']:
            num = int.from_bytes(fp_pad['t'][:4], 'little')
            if islib:
                L.append(self.pad_sexpr(fp_pad, str(num), 0, None, 0))
            else:
                L.append(self.pad_sexpr(fp_pad, str(num), rot,
                                        padnet.get(fp_pad['_idx']) or self.ncnets.get((ref, str(num))), rot,
                                        style=padstyle.get(fp_pad['_idx'])))
        L.append(')' if islib else '  )')
        return L

    def write_library(self, dirpath):
        import os
        os.makedirs(dirpath, exist_ok=True)
        done = set()
        for si in of(self.r, 'CSymbolInstance'):
            sym = si.get('symbol')
            if sym is None or not sym.get('pads') or sym['name'] in done:
                continue
            done.add(sym['name'])
            lines = self.footprint(si, as_lib=True)
            lines = [l[2:] if l.startswith('  ') and i else l for i, l in enumerate(lines)]
            open(os.path.join(dirpath, fpname(sym['name']) + '.kicad_mod'), 'w').write('\n'.join(lines) + '\n')
        for fp_pad in of(self.r, 'CFreePad'):
            if fp_pad['owner'] is not None:
                continue
            nm = self.boardpad_name(fp_pad['style'])
            if nm in done:
                continue
            done.add(nm)
            self.sox, self.soy = fp_pad['x'], fp_pad['y']
            lines = ['(footprint %s (version 20221018) (generator ds2kicad) (layer "F.Cu")' % q(nm),
                     '  (attr board_only exclude_from_pos_files exclude_from_bom)',
                     self.text_sexpr('reference', 'REF**', 0, -2, 0, None, 'F.Fab', indent='  ', hide=True),
                     self.text_sexpr('value', nm, 0, 2, 0, None, 'F.Fab', indent='  ', hide=True),
                     self.pad_sexpr(fp_pad, '1', 0, None, 0)[2:], ')']
            self.sox = self.soy = 0
            open(os.path.join(dirpath, nm + '.kicad_mod'), 'w').write('\n'.join(lines) + '\n')
        return sorted(done)

    # -- board level ----------------------------------------------------------
    @staticmethod
    def boardpad_name(st):
        base = fpname(st['name']) if st['name'] else 'pad'
        return 'BoardPad_%s_%gx%g_d%g' % (base, round(st['w'] * U, 3), round((st['h'] or st['w']) * U, 3), round(st['drill'] * U, 3))

    def build(self):
        r = self.r
        self.copper_layers()
        # pre-register nets in name order for stable numbering
        for n in sorted({self.netmap.get(n['name'], n['name']) for n in of(r, 'CNet')}):
            self.net(n)
        body = []
        # outline
        b = of(r, 'CBoard')[0]
        items, _ = shape_items(b['shape'], closed_hint=True)
        tf = lambda x, y: (self.X(x), self.Y(y))
        w = b['style']['width'] * U if b.get('style') else 0.1
        for it in items:
            if it[0] == 'line':
                body.append(self.graphic('line', (tf(*it[1]), tf(*it[2])), 'Edge.Cuts', w, indent='  ', fp=False))
            else:
                body.append(self.graphic('arc', (tf(*it[1]), tf(*it[2]), tf(*it[3])), 'Edge.Cuts', w, indent='  ', fp=False))
        # footprints
        for si in of(r, 'CSymbolInstance'):
            if si.get('symbol') is None or not si['symbol'].get('pads'):
                continue
            body.extend(self.footprint(si))
        # board-level pads (mounting holes, test points): KiCad keeps pads inside footprints
        padnode = {}
        for n in of(r, 'CNode'):
            if n.get('item') is not None and n['item']['_cls'] == 'CFreePad' and n.get('net'):
                padnode[n['item']['_idx']] = n['net']['name']
        k = 0
        for fp_pad in of(r, 'CFreePad'):
            if fp_pad['owner'] is not None:
                continue
            k += 1
            st = fp_pad['style']
            ref = ('H%d' if st['drill'] else 'TP%d') % k
            self.sox, self.soy = fp_pad['x'], fp_pad['y']
            body.append('  (footprint %s (layer "F.Cu") (uuid %s) (at %s %s 0)' % (
                q('DesignSpark:' + self.boardpad_name(st)), q(uid()),
                f(self.X(fp_pad['x'])), f(self.Y(fp_pad['y']))))
            body.append('    (attr board_only exclude_from_pos_files exclude_from_bom)')
            body.append(self.text_sexpr('reference', ref, 0, -2, 0, None, 'F.Fab', hide=True))
            body.append(self.text_sexpr('value', 'BoardPad', 0, 2, 0, None, 'F.Fab', hide=True))
            body.append(self.pad_sexpr(fp_pad, '1', 0, padnode.get(fp_pad['_idx']), 0))
            body.append('  )')
        self.sox = self.soy = 0
        # board-level free text and copper
        for ft in of(r, 'CFreeText'):
            if ft['owner'] is None and ft['text']:
                layer = self.layer_code(ft['flags'] & 0xffff)
                body.append(self.text_sexpr(None, ft['text'], self.X(ft['x']), self.Y(ft['y']), ft['rot'] / 1000.0,
                                            ft['style'], layer, indent='  ', fp=False, flags=ft['flags']))
        poured = {t['copper']['_idx'] for t in of(r, 'CCopperTerminal') if t.get('copper')}
        for fc in of(r, 'CFreeCopper'):
            if fc['owner'] is None and fc['_idx'] not in poured:
                body.extend(self.copper_graphics(fc, tf, fp=False))
        # copper pour areas -> KiCad zones (KiCad recomputes the fill)
        for a in of(r, 'CArea'):
            sh = a.get('shape')
            if not sh or not sh.get('layer'):
                continue
            kl = self.layer_code(sh['layer']['_idx'], default=None)
            if not kl or not kl.endswith('.Cu'):
                continue
            nn = a['net']['name'] if a.get('net') else None
            items, _ = shape_items(sh, closed_hint=True)
            pts = []
            for it in items:
                pts.append(tf(*it[1]))
                if it[0] == 'arc':
                    pts.append(tf(*it[2]))
            if len(pts) < 3:
                continue
            body.append('  (zone (net %d) (net_name %s) (layer %s) (uuid %s) (hatch edge 0.5)' % (
                self.net(nn) if nn else 0, q(self.netmap.get(nn, nn) if nn else ''), q(kl), q(uid())))
            body.append('    (connect_pads (clearance %s))' % f(max(self.rules()['clearance'], 0.2)))
            body.append('    (min_thickness %s) (filled_areas_thickness no)' % f(min(max(a['style']['width'] * U if a.get('style') else 0.25, 0.1), 0.25)))
            body.append('    (fill yes (thermal_gap 0.3) (thermal_bridge_width 0.3))')
            body.append('    (polygon (pts %s))' % ' '.join('(xy %s %s)' % (f(x), f(y)) for x, y in pts))
            body.append('  )')
        # tracks
        for t in of(r, 'CTrack'):
            conn = t['owner']
            netname = conn['net']['name'] if conn and conn.get('net') else None
            layer = self.kl(t.get('layer'))
            segs = t['segs']
            for a, bb in zip(segs, segs[1:]):
                width = (a['style']['width'] if a.get('style') else t['style']['width']) * U
                if (a['x'], a['y']) == (bb['x'], bb['y']):
                    continue
                sw = i32(a['a']) / 1000.0
                if sw:
                    m = arc_mid(a['x'], a['y'], bb['x'], bb['y'], sw)
                    body.append('  (arc (start %s %s) (mid %s %s) (end %s %s) (width %s) (layer %s)%s (uuid %s))' % (
                        f(self.X(a['x'])), f(self.Y(a['y'])), f(self.X(m[0])), f(self.Y(m[1])),
                        f(self.X(bb['x'])), f(self.Y(bb['y'])), f(width), q(layer),
                        ' (net %d)' % self.net(netname) if netname else '', q(uid())))
                else:
                    body.append('  (segment (start %s %s) (end %s %s) (width %s) (layer %s)%s (uuid %s))' % (
                        f(self.X(a['x'])), f(self.Y(a['y'])), f(self.X(bb['x'])), f(self.Y(bb['y'])),
                        f(width), q(layer), ' (net %d)' % self.net(netname) if netname else '', q(uid())))
        # vias
        for v in of(r, 'CVia'):
            st = v['style']
            netname = v['node']['net']['name'] if v.get('node') and v['node'].get('net') else None
            body.append('  (via (at %s %s) (size %s) (drill %s) (layers "F.Cu" "B.Cu")%s (uuid %s))' % (
                f(self.X(v['x'])), f(self.Y(v['y'])), f(st['w'] * U), f(st['drill'] * U),
                ' (net %d)' % self.net(netname) if netname else '', q(uid())))
        # power planes -> full-board zones
        outline = [(self.X(s['x']), self.Y(s['y'])) for s in b['shape']['segs']]
        for L in self.ordered:
            if L.get('a') == 2 and L.get('net'):
                nn = L['net']['name']
                kl = self.kl(L)
                body.append('  (zone (net %d) (net_name %s) (layer %s) (uuid %s) (name %s) (hatch edge 0.5)' % (
                    self.net(nn), q(self.netmap.get(nn, nn)), q(kl), q(uid()), q(L['name'])))
                body.append('    (connect_pads (clearance 0.254))')
                body.append('    (min_thickness 0.2) (filled_areas_thickness no)')
                body.append('    (fill yes (thermal_gap 0.254) (thermal_bridge_width 0.254))')
                body.append('    (polygon (pts %s))' % ' '.join('(xy %s %s)' % (f(x), f(y)) for x, y in outline))
                body.append('  )')
        return body

    def rules(self):
        """Design-rule minimums actually used by the DesignSpark design (mm)."""
        r = self.r
        sp = [int.from_bytes(x[4:8], 'little') for o in of(r, 'CDesignSpacings') for x in o['rules']]
        sp = [v for v in sp if v > 0]
        widths = [s['style']['width'] for s in of(r, 'CTrackSegment') if s.get('style')]
        vias = [(v['style']['w'], v['style']['drill']) for v in of(r, 'CVia')]
        holes = [p['drill'] for p in of(r, 'CPadStyle') if p['drill']]
        out = {'clearance': min(sp) * U if sp else 0.2,
               'track': min(widths) * U if widths else 0.2,
               'via': min(v[0] for v in vias) * U if vias else 0.6,
               'via_drill': min(v[1] for v in vias) * U if vias else 0.3,
               'hole': min(holes + [v[1] for v in vias]) * U if holes or vias else 0.3}
        out['annular'] = max(min((a - b) / 2 * U for a, b in vias), 0) if vias else 0.1
        return out

    def header(self):
        L = ['(kicad_pcb (version 20221018) (generator ds2kicad)',
             '  (general (thickness 1.6))',
             '  (paper "A3")',
             '  (title_block (title %s) (comment 1 "Converted from DesignSpark PCB by ds2kicad"))' % q(self.title),
             '  (layers']
        n = len(self.ordered)
        L.append('    (0 "F.Cu" signal)')
        for i in range(1, n - 1):
            nm = self.ordered[i]['name']
            typ = 'power' if self.ordered[i].get('a') == 2 else 'signal'
            L.append('    (%d "In%d.Cu" %s %s)' % (i, i, typ, q(nm.replace(' ', '_'))))
        L.append('    (31 "B.Cu" signal)')
        L += ['    (32 "B.Adhes" user "B.Adhesive")', '    (33 "F.Adhes" user "F.Adhesive")',
              '    (34 "B.Paste" user)', '    (35 "F.Paste" user)', '    (36 "B.SilkS" user "B.Silkscreen")',
              '    (37 "F.SilkS" user "F.Silkscreen")', '    (38 "B.Mask" user)', '    (39 "F.Mask" user)',
              '    (40 "Dwgs.User" user "User.Drawings")', '    (41 "Cmts.User" user "User.Comments")',
              '    (44 "Edge.Cuts" user)', '    (45 "Margin" user)', '    (46 "B.CrtYd" user "B.Courtyard")',
              '    (47 "F.CrtYd" user "F.Courtyard")', '    (48 "B.Fab" user)', '    (49 "F.Fab" user)', '  )',
              '  (setup (pad_to_mask_clearance 0) (pcbplotparams (outputdirectory "gerbers/")))']
        for name, idx in self.nets.items():
            L.append('  (net %d %s)' % (idx, q(name)))
        return L

    def write(self, path):
        body = self.build()
        txt = '\n'.join(self.header() + body + [')']) + '\n'
        open(path, 'w').write(txt)
        return txt
