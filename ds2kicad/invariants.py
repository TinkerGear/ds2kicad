"""Consistency checks on a decoded design.

A misread field almost never produces plausible data: coordinates land kilometres away, rotations
exceed a turn, names fill with control characters, owner links point at the wrong object.  These
checks run on every decode, so a layout change the parser did not notice still gets reported
before it is written into a KiCad file.  Each check yields (name, 'N bad, e.g. ...').
"""
import math
import re

MM = 10000                      # file units per mm
CTRL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f]')


def _bbox(d):
    boards = d.of('CBoard')
    xs, ys = [], []
    for b in boards:
        for s in (b.get('shape') or {}).get('segs') or []:
            xs.append(s['x']); ys.append(s['y'])
    if xs:
        return min(xs), min(ys), max(xs), max(ys)
    pts = [(o['x'], o['y']) for o in d.of('CSymbolInstance') if isinstance(o.get('x'), int)]
    if not pts:
        return None
    xs = sorted(p[0] for p in pts); ys = sorted(p[1] for p in pts)
    return xs[len(xs) // 20], ys[len(ys) // 20], xs[-1 - len(xs) // 20], ys[-1 - len(ys) // 20]


def check(d):
    out = []

    def run(name, items, bad, show):
        n, ex = 0, None
        for o in items:
            try:
                b = bad(o)
            except Exception as e:            # a missing/mistyped field is itself a failure
                b = True
            if b:
                n += 1
                if ex is None:
                    try:
                        ex = show(o)
                    except Exception:
                        ex = repr(o)
        if n:
            out.append((name, '%d bad, e.g. %s' % (n, ex)))

    # Misread coordinates are wildly out of range; real designs (panels, drawing frames, parts
    # parked off the board) can legitimately sit hundreds of mm from the outline.
    lim = 2500 * MM
    inside = lambda o: abs(o['x']) <= lim and abs(o['y']) <= lim
    at = lambda o: '%s#%d at (%.1f, %.1f) mm' % (o['_cls'], o['_idx'], o['x'] / MM, o['y'] / MM)
    for cls in ('CSymbolInstance', 'CVia', 'CJunction', 'CTrackSegment', 'CNode', 'CShapeSegment'):
        run('coordinates_%s' % cls, d.of(cls), lambda o: not inside(o), at)
    for cls in ('CSymbolInstance', 'CFreePad', 'CValuePosition', 'CFreeText', 'CNetName'):
        run('rotation_%s' % cls, d.of(cls), lambda o: abs(o['rot']) > 360000 or o['rot'] % 1 != 0,
            lambda o: '%s#%d rot %r' % (o['_cls'], o['_idx'], o['rot']))
    run('symbol_scale', d.of('CSymbolInstance'), lambda o: not (math.isfinite(o['scale']) and 0 < o['scale'] < 100),
        lambda o: 'scale %r' % o['scale'])
    run('pad_style_size', d.of('CPadStyle'),
        lambda o: not ((0 < o['w'] or o['drill'] > 0) and 0 <= o['w'] < 100 * MM and 0 <= o['h'] < 100 * MM and 0 <= o['drill'] < 100 * MM and o['shape'] < 64),
        lambda o: '%s w=%d h=%d drill=%d shape=%d' % (o['name'], o['w'], o['h'], o['drill'], o['shape']))
    run('text_style_size', d.of('CTextStyle'), lambda o: not (0 < o['h'] < 100 * MM and 0 <= o['w'] < 20 * MM),
        lambda o: '%s h=%d w=%d' % (o['name'], o['h'], o['w']))
    for cls in ('CTrackStyle', 'CLineStyle'):
        run('width_%s' % cls, d.of(cls), lambda o: not (0 <= o['width'] < 50 * MM),
            lambda o: '%s width=%d' % (o['name'], o['width']))
    run('arc_sweep', d.of('CShapeSegment') + d.of('CTrackSegment'),
        lambda o: abs(int.from_bytes(o['a'], 'little', signed=True)) > 360000,
        lambda o: '%s#%d sweep %d' % (o['_cls'], o['_idx'], int.from_bytes(o['a'], 'little', signed=True)))
    names = [(o, 'name') for c in ('CNet', 'CLayer', 'CPadStyle', 'CTextStyle', 'CTrackStyle', 'CSymbol',
                                   'CComponentInstance', 'CAttributeName') for o in d.of(c)]
    run('printable_names', names, lambda t: not isinstance(t[0][t[1]], str) or len(t[0][t[1]]) > 255 or CTRL.search(t[0][t[1]]),
        lambda t: '%s#%d %r' % (t[0]['_cls'], t[0]['_idx'], t[0][t[1]][:40]))
    run('component_names', d.of('CComponentInstance'), lambda o: not o['name'], lambda o: '#%d empty' % o['_idx'])
    # ownership links: a pad instance belongs to the symbol instance that lists it
    pairs = [(si, pi) for si in d.of('CSymbolInstance') for pi in ((si.get('pads') or {}).get('items') or [])]
    run('pad_owner', pairs, lambda t: t[1]['sym'] is not t[0], lambda t: '%s pad of %s' % (t[1]['_idx'], t[0]['comp']['name']))
    run('pad_number', [pi for _, pi in pairs if pi.get('pad')],
        lambda pi: not (0 < int.from_bytes(pi['pad']['t'][:4], 'little') < 100000),
        lambda pi: 'pad t=%r' % pi['pad']['t'][:4])
    run('symbol_component', d.of('CSymbolInstance'), lambda o: o['comp'] is None or o['comp']['_cls'] != 'CComponentInstance',
        lambda o: '#%d comp %r' % (o['_idx'], o['comp']))
    nodes = [(n, nd) for n in d.of('CNet') for nd in ((n.get('nodes') or {}).get('items') or [])]
    run('node_net', nodes, lambda t: t[1]['net'] is not t[0], lambda t: 'node #%d in net %s' % (t[1]['_idx'], t[0]['name']))
    run('via_style', d.of('CVia'), lambda o: o['style'] is None or o['style']['_cls'] != 'CPadStyle',
        lambda o: 'via #%d style %r' % (o['_idx'], o['style']))
    run('track_layer', d.of('CTrack'), lambda o: o['layer'] is not None and o['layer']['_cls'] not in ('CLayer', 'CLayerSpan'),
        lambda o: 'track #%d layer %r' % (o['_idx'], o['layer']))
    return out
