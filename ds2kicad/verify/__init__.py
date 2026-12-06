"""Checks a converted KiCad project against its DesignSpark source and, when available,
the original fab Gerbers.  Every function returns a dict of results; nothing prints.

  kicad_rules(project_dir)          DRC (with schematic parity) and ERC counts by type
  nets(netlist, pcb_design, erc)    two-way net partition vs the DesignSpark board, and
                                    whether each ERC pin/label error is explained by the source
  paste(kicad_pcb, paste_gbr)       every paste pad's position and size vs the original
  copper(kicad_pcb, top, bottom)    rasterized outer copper diff vs the original Gerbers
  planes(kicad_pcb, [plane gbrs])   per hole/via plane connection vs negative plane Gerbers

Needs kicad-cli and KiCad's pcbnew Python module; numpy, scipy and Pillow for the Gerber checks.
"""
import glob
import json
import os
import re
import statistics
import subprocess
import tempfile
from collections import Counter, defaultdict

from .gerber import parse as gparse, render

COSMETIC = {'silk_over_copper', 'silk_overlap', 'silk_edge_clearance', 'text_height', 'text_thickness',
            'lib_footprint_mismatch', 'endpoint_off_grid', 'power_pin_not_driven'}


def _pcbnew():
    import pcbnew
    return pcbnew


def _cli(*args):
    return subprocess.run(['kicad-cli', *args], capture_output=True, text=True)


# ---------------------------------------------------------------- DRC / ERC
def kicad_rules(pro_dir, workdir):
    pro = glob.glob(os.path.join(pro_dir, '*.kicad_pro'))[0]
    base = pro[:-len('.kicad_pro')]
    dj, ej = os.path.join(workdir, 'drc.json'), os.path.join(workdir, 'erc.json')
    _cli('pcb', 'drc', '--schematic-parity', '--severity-all', '--format', 'json', '-o', dj, base + '.kicad_pcb')
    _cli('sch', 'erc', '--severity-all', '--format', 'json', '-o', ej, base + '.kicad_sch')
    d, e = json.load(open(dj)), json.load(open(ej))
    drc = Counter()
    for k in ('violations', 'unconnected_items', 'schematic_parity'):
        for v in d.get(k, []):
            drc[(k if k != 'violations' else v['type'])] += 1
    erc = Counter(v['type'] for s in e['sheets'] for v in s['violations'])
    real = lambda c: {k: n for k, n in sorted(c.items()) if k not in COSMETIC}
    return {'drc': real(drc), 'erc': real(erc), 'drc_cosmetic': sum(n for k, n in drc.items() if k in COSMETIC),
            'erc_cosmetic': sum(n for k, n in erc.items() if k in COSMETIC), 'erc_json': ej}


# ---------------------------------------------------------------- nets
def _kicad_netlist(net_path):
    t = open(net_path).read()
    kpin, kn = {}, defaultdict(set)
    for m in re.finditer(r'\(net \(code "\d+"\) \(name "([^"]*)"\)(.*?)\)\)\s*(?=\(net |\)\s*\)|$)', t, re.S):
        for n in re.finditer(r'\(node \(ref "([^"]+)"\) \(pin "([^"]+)"', m.group(2)):
            k = (n.group(1), n.group(2)); kpin[k] = m.group(1); kn[m.group(1)].add(k)
    return kpin, kn


def nets(net_path, pcb_design, erc_json=None):
    kpin, kn = _kicad_netlist(net_path)
    dpin, dn = {}, defaultdict(set)
    for si in pcb_design.of('CSymbolInstance'):
        for pi in si['pads']['items']:
            k = (si['comp']['name'], str(int.from_bytes(pi['pad']['t'][:4], 'little')))
            nn = pi['node']['net']['name'] if pi.get('node') and pi['node'].get('net') else None
            dpin[k] = nn
            if nn:
                dn[nn].add(k)
    real = lambda k: not k[0].startswith('#')
    common = {k for k in kpin if real(k)} & set(dpin)

    def part(pins, f):
        g = defaultdict(set)
        for k in pins:
            v = f(k)
            g[v if v else ('NC', k)].add(k)
        return {frozenset(s) for s in g.values()}

    def kf(k):
        n = kpin[k]
        if n.startswith('unconnected-'):
            return None
        if len([x for x in kn[n] if real(x)]) < 2 and not n.startswith('/'):
            return None
        return n
    pk = part(common, kf)
    pd = part(common, lambda k: dpin[k] if dpin[k] and len(dn[dpin[k]]) > 1 else None)
    diff = pk ^ pd
    res = {'pins': len(common), 'only_kicad': len({k for k in kpin if real(k)} - set(dpin)),
           'only_ds_netless': sum(1 for k in set(dpin) - set(kpin) if not dpin[k]),
           'only_ds_with_net': sum(1 for k in set(dpin) - set(kpin) if dpin[k]),
           'partition_mismatch': len(diff), 'mismatch_examples': [sorted(s)[:4] for s in list(diff)[:4]]}
    if erc_json:
        e = json.load(open(erc_json)); unexplained = []
        for sh in e['sheets']:
            for v in sh['violations']:
                it = v['items'][0]['description']
                if v['type'] == 'pin_not_connected':
                    m = re.match(r'Symbol (\S+) Pin (\S+)', it)
                    k = (m.group(1), m.group(2))
                    if dpin.get(k) and len(dn[dpin[k]]) > 1:
                        unexplained.append(('pin', k))
                elif v['type'] == 'label_dangling':
                    nm = re.match(r"Label '(.*)'", it).group(1)
                    if len(dn.get(nm, ())) > 1:
                        unexplained.append(('label', nm))
        res['erc_unexplained'] = len(unexplained)
        res['erc_unexplained_examples'] = unexplained[:5]
    return res


# ---------------------------------------------------------------- paste
def _flashes(path):
    scale, dec, aps, macros, cmds = gparse(path)
    out, ap, x, y = [], None, 0.0, 0.0
    for kind, w in cmds:
        if kind != 'W' or w.startswith('G04'):
            continue
        m = re.search(r'D(\d+)$', w)
        if m and int(m.group(1)) >= 10:
            ap = int(m.group(1)); continue
        co = dict(re.findall(r'([XY])([+-]?\d+)', w))
        if 'X' in co: x = int(co['X']) / 10 ** dec * scale
        if 'Y' in co: y = int(co['Y']) / 10 ** dec * scale
        if 'D03' in w or (m and int(m.group(1)) == 3):
            out.append((x, y, aps.get(ap), ap, macros))
    return out


def paste(kicad_pcb, paste_gbr, shrink=0.1524, tol=0.06):
    """DesignSpark paste apertures are the pad shrunk by `shrink` (6 mil) overall."""
    pcbnew = _pcbnew()
    b = pcbnew.LoadBoard(kicad_pcb)
    fl = _flashes(paste_gbr)
    layer = pcbnew.F_Paste if 'Top' in os.path.basename(paste_gbr) else pcbnew.B_Paste
    pads = []
    for fp in b.GetFootprints():
        for p in fp.Pads():
            if p.IsOnLayer(layer):
                pos, bb = p.GetPosition(), p.GetBoundingBox()
                pads.append((fp.GetReference() + '.' + p.GetNumber(), pos.x / 1e6, -pos.y / 1e6, bb.GetWidth() / 1e6, bb.GetHeight() / 1e6))
    if not pads or not fl:
        return {'pads': len(pads), 'flashes': len(fl), 'bad': None}
    dx = statistics.median(f[0] for f in fl) - statistics.median(p[1] for p in pads)
    dy = statistics.median(f[1] for f in fl) - statistics.median(p[2] for p in pads)
    bad = []
    for name, px, py, w, h in pads:
        f = min(fl, key=lambda f: (f[0] - px - dx) ** 2 + (f[1] - py - dy) ** 2)
        d = ((f[0] - px - dx) ** 2 + (f[1] - py - dy) ** 2) ** .5
        a = f[2]
        if a and a[0] in ('C', 'R', 'O'):
            gw = a[1][0] + shrink; gh = (a[1][1] if len(a[1]) > 1 else a[1][0]) + shrink
            size_ok = (abs(gw - w) <= tol and abs(gh - h) <= tol) or (abs(gw - h) <= tol and abs(gh - w) <= tol)
        else:
            size_ok = True  # macro/polygon aperture: position only
        if d > 0.05 or not size_ok:
            bad.append((name, round(d, 3), round(w, 2), round(h, 2)))
    return {'pads': len(pads), 'flashes': len(fl), 'bad': len(bad), 'bad_examples': bad[:5]}


# ---------------------------------------------------------------- outer copper
def copper(kicad_pcb, top_gbr, bot_gbr, workdir, signal_only=False, res=40.0, tol=0.05):
    import numpy as np
    from scipy import ndimage, signal
    pcbnew = _pcbnew()
    kd = os.path.join(workdir, 'kgbr'); os.makedirs(kd, exist_ok=True)
    src = kicad_pcb
    if signal_only:
        b = pcbnew.LoadBoard(kicad_pcb)
        for z in list(b.Zones()):
            b.Remove(z)
        src = os.path.join(workdir, 'nozones.kicad_pcb'); b.Save(src)
    _cli('pcb', 'export', 'gerbers', '--layers', 'F.Cu,B.Cu,Edge.Cuts', '--disable-aperture-macros', '--no-x2', '-o', kd + '/', src)
    ktop = glob.glob(kd + '/*F_Cu*')[0]; kbot = glob.glob(kd + '/*B_Cu*')[0]; kedge = glob.glob(kd + '/*Edge_Cuts*')[0]
    a, ab = render(top_gbr, 4.0); c_, cb = render(ktop, 4.0)
    cc = signal.fftconvolve(a.astype(np.float32), c_[::-1, ::-1].astype(np.float32), mode='full')
    iy, ix = np.unravel_index(np.argmax(cc), cc.shape)
    sx = ab[0] + (ix - (c_.shape[1] - 1)) / 4.0 - cb[0]
    sy = (ab[3] - (iy - (c_.shape[0] - 1)) / 4.0) - cb[3]
    out = {}
    st = ndimage.generate_binary_structure(2, 1)
    for name, op, kp in (('top', top_gbr, ktop), ('bottom', bot_gbr, kbot)):
        o, bb = render(op, res, drop_pour=signal_only)
        kb = (bb[0] - sx, bb[1] - sy, bb[2] - sx, bb[3] - sy)
        k, _ = render(kp, res, kb)
        e, _ = render(kedge, res, kb)
        h, w = min(o.shape[0], k.shape[0], e.shape[0]), min(o.shape[1], k.shape[1], e.shape[1])
        o, k, e = o[:h, :w], k[:h, :w], e[:h, :w]
        sub = signal.fftconvolve(o.astype(np.float32), k[::-1, ::-1].astype(np.float32), mode='same')
        cy, cx = h // 2, w // 2
        win = sub[cy - 20:cy + 21, cx - 20:cx + 21]
        py, px = np.unravel_index(np.argmax(win), win.shape)
        k = np.roll(np.roll(k, py - 20, 0), px - 20, 1); e = np.roll(np.roll(e, py - 20, 0), px - 20, 1)
        band = ndimage.binary_dilation(e, st, int(0.6 * res))   # DS plots the board outline on copper
        o, k = o & ~band, k & ~band
        t = int(round(tol * res))
        oo = ndimage.binary_opening(o & ~ndimage.binary_dilation(k, st, t), st, 1)
        ok = ndimage.binary_opening(k & ~ndimage.binary_dilation(o, st, t), st, 1)
        px2 = 1 / res ** 2

        def biggest(m):
            lab, n = ndimage.label(m)
            if not n:
                return 0.0
            return float(max(ndimage.sum(m, lab, range(1, n + 1)))) * px2
        out[name] = {'only_original_mm2': round(float(oo.sum()) * px2, 3), 'only_kicad_mm2': round(float(ok.sum()) * px2, 3),
                     'largest_blob_mm2': round(max(biggest(oo), biggest(ok)), 3)}
    return out


# ---------------------------------------------------------------- inner planes
def _match_offset(ds, kpos, tol=0.08):
    best = (0, None)
    probe = ds[:: max(1, len(ds) // 7)][:7]
    for (dx0, dy0) in probe:
        for (kx, ky) in kpos:
            ox, oy = kx - dx0, ky + dy0
            hits = sum(1 for (x, y) in ds[:200] if any(abs(x + ox - a) < tol and abs(-y + oy - b) < tol for a, b in kpos[:2000]))
            if hits > best[0]:
                best = (hits, (ox, oy))
    return best[1]


def planes(kicad_pcb, plane_gbrs, workdir, res=20.0):
    import numpy as np
    from scipy import ndimage
    pcbnew = _pcbnew()
    b = pcbnew.LoadBoard(kicad_pcb)
    inner = [l for l in range(pcbnew.In1_Cu, pcbnew.In30_Cu + 1) if b.IsLayerEnabled(l)]
    if not inner or not plane_gbrs:
        return {}
    items, parea = [], {}
    for f in b.GetFootprints():
        for p in f.Pads():
            if p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH:
                bx = p.GetBoundingBox(); ref = '%s.%s' % (f.GetReference(), p.GetNumber())
                parea[ref] = bx.GetWidth() * bx.GetHeight() / 1e12
                items.append((p.GetPosition().x / 1e6, p.GetPosition().y / 1e6, ref))
    for v in b.GetTracks():
        if v.GetClass() == 'PCB_VIA':
            items.append((v.GetPosition().x / 1e6, v.GetPosition().y / 1e6, 'via'))
    kd = os.path.join(workdir, 'pgbr'); os.makedirs(kd, exist_ok=True)
    _cli('pcb', 'export', 'gerbers', '--layers', ','.join(b.GetLayerName(l) for l in inner) + ',Edge.Cuts',
         '--disable-aperture-macros', '--no-x2', '-o', kd + '/', kicad_pcb)
    bb = b.GetBoardEdgesBoundingBox()
    kb = (bb.GetX() / 1e6 - 3, -bb.GetBottom() / 1e6 - 3, bb.GetRight() / 1e6 + 3, -bb.GetY() / 1e6 + 3)
    edge, _ = render(glob.glob(kd + '/*Edge_Cuts*')[0], res, kb)
    inside = ndimage.binary_erosion(ndimage.binary_fill_holes(ndimage.binary_dilation(edge, iterations=2)), iterations=3)

    def conn(img):
        lab, n = ndimage.label(img)
        sizes = ndimage.sum(img, lab, range(1, n + 1)) / res ** 2 if n else []
        out = {}
        for x, y, ref in items:
            px, py = int((x - kb[0]) * res), int((kb[3] + y) * res)
            own = parea.get(ref, 1.5)
            out[(x, y, ref)] = any(v and sizes[v - 1] > max(20, 4 * own) for v in lab[py - 1:py + 2, px - 1:px + 2].flat)
        return out
    klayer = {}
    for l in inner:
        kg = glob.glob(kd + '/*%s*' % b.GetLayerName(l).replace('.', '_').replace('+', '_'))
        kg = kg or [g for g in glob.glob(kd + '/*') if b.GetLayerName(l).split('.')[0] in g]
        k, _ = render(kg[0], res, kb)
        klayer[l] = conn(k & inside)
    kpos = [(x, y) for x, y, _ in items]
    out = {}
    for path in plane_gbrs:
        ds = [(f[0], f[1]) for f in _flashes(path)]
        off = _match_offset(ds, kpos)
        if off is None:
            out[os.path.basename(path)] = {'error': 'could not align'}; continue
        d, _ = render(path, res, (kb[0] - off[0], kb[1] + off[1], kb[2] - off[0], kb[3] + off[1]))
        dmap = conn(~d & inside)
        best = None
        for l, km in klayer.items():
            dis = [(r, round(x, 2), round(y, 2), dmap[(x, y, r)]) for (x, y, r), c in km.items() if c != dmap[(x, y, r)]]
            if best is None or len(dis) < len(best[1]):
                best = (l, dis)
        out[os.path.basename(path)] = {'layer': b.GetLayerName(best[0]), 'items': len(dmap),
                                       'connected': sum(dmap.values()), 'disagree': len(best[1]), 'examples': best[1][:5]}
    return out
