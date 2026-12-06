"""Minimal RS-274X rasterizer, enough for DesignSpark and KiCad (aperture macros disabled) copper.

render(path, res_px_per_mm) -> (bool ndarray image, origin_mm(x0,y0)), y-up flipped to image rows.
Supports: %FS, %MO, %AD C/R/O/P and macros with primitives 1,4,7,20,21 (literal values),
D01/D02/D03 modal, G01/G02/G03, G74/G75, G36/G37 regions, %LPD/%LPC.
"""
import re, math
import numpy as np
from PIL import Image, ImageDraw


def _num(s, dec, scale):
    return int(s) / (10 ** dec) * scale


def parse(path):
    txt = open(path, errors='replace').read()
    scale, dec = 1.0, 5
    aps, macros, cmds = {}, {}, []
    # split into extended blocks and normal words
    for m in re.finditer(r'%([^%]*)%|([^%*]*)\*', txt):
        if m.group(1) is not None:
            blk = m.group(1)
            for part in [p for p in blk.split('*') if p.strip()]:
                part = part.strip()
                if part.startswith('FS'):
                    dec = int(re.search(r'X(\d)(\d)', part).group(2))
                elif part.startswith('MO'):
                    scale = 25.4 if 'IN' in part else 1.0
                elif part.startswith('LP'):
                    cmds.append(('LP', part[2]))
            if blk.startswith('AM'):
                name = blk[2:blk.index('*')]
                macros[name] = [p.strip() for p in blk.split('*')[1:] if p.strip() and not p.strip().startswith('0 ')]
            elif blk.startswith('AD'):
                mm = re.match(r'ADD(\d+)([A-Za-z_.$0-9]+?)(?:,(.*))?\*?$', blk.strip().rstrip('*'))
                code, kind, args = int(mm.group(1)), mm.group(2), mm.group(3)
                vals = [float(v) * scale for v in args.split('X')] if args else []
                if kind in ('C', 'R', 'O', 'P'):
                    aps[code] = (kind, vals)
                else:
                    aps[code] = ('M', kind)
        else:
            w = m.group(2).strip()
            if w:
                cmds.append(('W', w))
    return scale, dec, aps, macros, cmds


def render(path, res=25.0, bbox=None, drop_pour=False):
    scale, dec, aps, macros, cmds = parse(path)
    # first pass: collect coordinates for bbox
    ops = []  # (kind, data, polarity)
    x = y = 0.0
    interp, quad, ap, dmode = 'G01', 'G75', None, 'D02'
    region, contour, contours = False, [], []
    pol = 'D'

    def arcpts(x0, y0, x1, y1, i, j, cw):
        cx, cy = x0 + i, y0 + j
        r0 = math.hypot(x0 - cx, y0 - cy)
        a0 = math.atan2(y0 - cy, x0 - cx)
        a1 = math.atan2(y1 - cy, x1 - cx)
        if cw:
            if a1 >= a0 - 1e-12: a1 -= 2 * math.pi
        else:
            if a1 <= a0 + 1e-12: a1 += 2 * math.pi
        n = max(4, int(abs(a1 - a0) * r0 * 4) + 4)
        return [(cx + r0 * math.cos(a0 + (a1 - a0) * k / n), cy + r0 * math.sin(a0 + (a1 - a0) * k / n)) for k in range(1, n + 1)]

    for kind, w in cmds:
        if kind == 'LP':
            pol = w; continue
        if w.startswith('G04'):
            continue
        for g in re.findall(r'G0?(\d+)', w.split('X')[0].split('Y')[0].split('D')[0] if not w.startswith('D') else ''):
            g = int(g)
            if g in (1, 2, 3): interp = 'G0%d' % g
            elif g == 74: quad = 'G74'
            elif g == 75: quad = 'G75'
            elif g == 36: region, contour, contours = True, [], []
            elif g == 37:
                if len(contour) > 2: contours.append(contour)
                ops.append(('region', contours, pol)); region = False; contour = []
        mD = re.search(r'D0?(\d+)$', w)
        if mD:
            dn = int(mD.group(1))
            if dn >= 10: ap = dn; continue
            dmode = 'D0%d' % dn
        coords = dict((k, v) for k, v in re.findall(r'([XYIJ])([+-]?\d+)', w))
        if not coords and not mD:
            continue
        nx = _num(coords['X'], dec, scale) if 'X' in coords else x
        ny = _num(coords['Y'], dec, scale) if 'Y' in coords else y
        if not coords:
            if dmode != 'D03': continue
        if dmode == 'D02':
            if region:
                if len(contour) > 2: contours.append(contour)
                contour = [(nx, ny)]
        elif dmode == 'D01':
            if interp == 'G01':
                pts = [(nx, ny)]
            else:
                i = _num(coords.get('I', '0'), dec, scale); j = _num(coords.get('J', '0'), dec, scale)
                pts = arcpts(x, y, nx, ny, i, j, interp == 'G02')
            if region:
                if not contour: contour = [(x, y)]
                contour.extend(pts)
            else:
                ops.append(('stroke', [(x, y)] + pts, ap, pol))
        elif dmode == 'D03':
            ops.append(('flash', (nx, ny), ap, pol))
        x, y = nx, ny
    if drop_pour:
        last = max([i for i, o in enumerate(ops) if o[0] == 'region'], default=-1)
        ops = [o for i, o in enumerate(ops) if i > last or o[0] == 'flash']
    xs, ys = [], []
    for o in ops:
        if o[0] == 'region':
            for c in o[1]:
                for p in c: xs.append(p[0]); ys.append(p[1])
        elif o[0] == 'stroke':
            for p in o[1]: xs.append(p[0]); ys.append(p[1])
        else:
            xs.append(o[1][0]); ys.append(o[1][1])
    if bbox is None:
        bbox = (min(xs) - 5, min(ys) - 5, max(xs) + 5, max(ys) + 5)
    x0, y0, x1, y1 = bbox
    W, H = int((x1 - x0) * res) + 1, int((y1 - y0) * res) + 1
    img = Image.new('1', (W, H), 0)
    d = ImageDraw.Draw(img)
    P = lambda p: ((p[0] - x0) * res, (y1 - p[1]) * res)

    def flash(c, a, val):
        if a not in aps: return
        k, v = aps[a]
        cx, cy = P(c)
        if k == 'C':
            r = v[0] / 2 * res; d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=val)
        elif k in ('R', 'O'):
            hw, hh = v[0] / 2 * res, (v[1] if len(v) > 1 else v[0]) / 2 * res
            if k == 'R':
                d.rectangle([cx - hw, cy - hh, cx + hw, cy + hh], fill=val)
            else:
                rr = min(hw, hh); d.rounded_rectangle([cx - hw, cy - hh, cx + hw, cy + hh], radius=rr, fill=val)
        elif k == 'P':
            n = int(v[1] / scale); r = v[0] / 2 * res; rot = math.radians(v[2] / scale) if len(v) > 2 else 0
            d.polygon([(cx + r * math.cos(rot + 2 * math.pi * t / n), cy - r * math.sin(rot + 2 * math.pi * t / n)) for t in range(n)], fill=val)
        elif k == 'M':
            for prim in macros.get(v, []):
                f = [float(t) for t in prim.split(',')]
                code = int(f[0])
                if code == 4:
                    n = int(f[2]); pts = [(c[0] + f[3 + 2 * t] * scale, c[1] + f[4 + 2 * t] * scale) for t in range(n + 1)]
                    d.polygon([P(p) for p in pts], fill=val if f[1] else 1 - val)
                elif code == 1:
                    r = f[2] * scale / 2 * res; mx, my = P((c[0] + f[3] * scale, c[1] + f[4] * scale))
                    d.ellipse([mx - r, my - r, mx + r, my + r], fill=val if f[1] else 1 - val)
                elif code == 7:
                    od, idd, gap = f[3] * scale * res, f[4] * scale * res, f[5] * scale * res
                    d.ellipse([cx - od / 2, cy - od / 2, cx + od / 2, cy + od / 2], fill=val)
                    d.ellipse([cx - idd / 2, cy - idd / 2, cx + idd / 2, cy + idd / 2], fill=1 - val)
                    d.rectangle([cx - gap / 2, cy - od / 2, cx + gap / 2, cy + od / 2], fill=1 - val)
                    d.rectangle([cx - od / 2, cy - gap / 2, cx + od / 2, cy + gap / 2], fill=1 - val)
                elif code in (20, 21):
                    if code == 20:
                        w_, xa, ya, xb, yb = f[2:7]
                        ang = math.atan2(yb - ya, xb - xa); hw = w_ / 2
                        corners = [(xa - hw * math.sin(ang), ya + hw * math.cos(ang)), (xb - hw * math.sin(ang), yb + hw * math.cos(ang)),
                                   (xb + hw * math.sin(ang), yb - hw * math.cos(ang)), (xa + hw * math.sin(ang), ya - hw * math.cos(ang))]
                    else:
                        w_, h_, mx, my = f[2:6]
                        corners = [(mx - w_ / 2, my - h_ / 2), (mx + w_ / 2, my - h_ / 2), (mx + w_ / 2, my + h_ / 2), (mx - w_ / 2, my + h_ / 2)]
                    rot = math.radians(f[-1]) if code == 21 else math.radians(f[7])
                    cs = [(px * math.cos(rot) - py * math.sin(rot), px * math.sin(rot) + py * math.cos(rot)) for px, py in corners]
                    d.polygon([P((c[0] + px * scale, c[1] + py * scale)) for px, py in cs], fill=val if f[1] else 1 - val)

    for o in ops:
        val = 1 if o[-1] == 'D' else 0
        if o[0] == 'region':
            for c in o[1]:
                if len(c) > 2: d.polygon([P(p) for p in c], fill=val)
        elif o[0] == 'flash':
            flash(o[1], o[2], val)
        else:
            pts, a = o[1], o[2]
            if a not in aps: continue
            k, v = aps[a]
            wpx = max(1, int(round(v[0] * res)))
            pp = [P(p) for p in pts]
            if len(pp) > 1:
                d.line(pp, fill=val, width=wpx)
            for p in (pts if k == 'C' else []):
                flash(p, a, val)
            if k == 'R' and len(pp) > 1:
                for p in pts: flash(p, a, val)
    return np.array(img, dtype=bool), bbox
