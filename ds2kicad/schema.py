from .archive import ParseError

H = {}


def h(name):
    def deco(fn):
        H[name] = fn
        return fn
    return deco


def base(r, o):
    o['owner'] = r.obj()
    o['b0'] = r.raw(4)


def document(r):
    r.hdr = r.raw(0x1c)
    r.ver = int.from_bytes(r.hdr[4:8], 'little')
    tops = []
    r.tops = tops
    run = 0
    while r.p < len(r.d):
        tag = int.from_bytes(r.d[r.p:r.p+2], 'little')
        ok = tag == 0 or tag == 0xffff
        if tag & 0x8000 and tag != 0xffff:
            ok = (tag & 0x7fff) < len(r.load) and isinstance(r.load[tag & 0x7fff], tuple)
        elif 0 < tag < len(r.load):
            ok = isinstance(r.load[tag], dict)
        if ok:
            run = 0
            tops.append(r.obj())
        else:
            # document-level scalars between member arrays are single 16-bit words in every file
            # seen; a longer run of unreadable bytes means the previous object was misread
            run += 2
            if run > 2:
                raise ParseError('unreadable bytes at document level at %x' % (r.p - run + 2),
                                 r.p - run + 2, 'desync')
            r.p += 2
    return tops


def array(r, o):
    o['items'] = r.objlist()


for n in ['CAreaArray', 'CBoardArray', 'CFreeCopperArray', 'CFreePadArray', 'CCopperTerminalArray',
          'CLayerSpanArray', 'CNetClassArray', 'CSymbolArray', 'CNetArray', 'CPadStyleArray',
          'CTextStyleArray', 'CComponentArray', 'CComponentInstanceArray', 'CTrackStyleArray',
          'CLineStyleArray', 'CScmComponentArray', 'CSheetArray', 'CErrorArray', 'CLayerTypeList', 'CLayerArray']:
    H[n] = array


@h('CLineStyle')
def _(r, o):
    base(r, o)
    o['name'] = r.str()
    o['width'] = r.i32()
    o['t'] = r.raw(12)


@h('CBoard')
def _(r, o):
    base(r, o)
    o['style'] = r.obj()
    o['b'] = r.u8()
    o['shape'] = r.obj()
    o['t'] = r.raw(3)


@h('CFreeCopper')
def _(r, o):
    base(r, o)
    o['style'] = r.obj()
    o['b'] = r.u8()
    o['shape'] = r.obj()
    o['terms'] = r.obj()
    o['t'] = r.raw(11)


@h('CDesignShape')
def _(r, o):
    o['owner'] = r.obj()
    o['segs'] = r.nulllist()
    o['cutouts'] = r.nulllist()
    o['t'] = r.raw(18)
    o['layer'] = r.obj()        # layer the graphic sits on (serialised in full on first use)


@h('CShapeSegment')
def _(r, o):
    o['x'] = r.i32()
    o['y'] = r.i32()
    o['a'] = r.raw(4)
    o['k'] = r.u8()
    o['next'] = r.obj()
    o['parent'] = r.obj()


@h('CLayerType')
def _(r, o):
    base(r, o)
    o['name'] = r.str()
    o['t'] = r.raw(18 if r.ver < 21000 else 23)


@h('CLayer')
def _(r, o):
    base(r, o)
    o['name'] = r.str()
    o['a'] = r.u32()
    o['type'] = r.obj()
    o['b'] = r.u32()
    o['c'] = r.u8()
    n = r.u32()
    o['colors'] = r.counted(n, lambda: (r.u32(), r.u32()))
    o['d'] = r.u32()
    o['net'] = r.obj()
    o['t'] = r.raw(8)
    o['terms'] = r.obj()


@h('CLayerSpan')
def _(r, o):
    H['CLayer'](r, o)
    o['l1'] = r.obj()
    o['l2'] = r.obj()


@h('CNet')
def _(r, o):
    base(r, o)
    o['name'] = r.str()
    o['conns'] = r.obj()
    o['nodes'] = r.obj()
    o['netclass'] = r.obj()
    o['t'] = r.raw(14)


@h('CConnectionArray')
def _(r, o):
    o['owner'] = r.obj()
    o['items'] = r.nulllist()


@h('CConnection')
def _(r, o):
    o['net'] = r.obj()
    o['a'] = r.raw(4)
    o['n1'] = r.obj()
    o['n2'] = r.obj()
    o['track'] = r.obj()


@h('CNode')
def _(r, o):
    o['net'] = r.obj()
    o['a'] = r.raw(4)
    o['item'] = r.obj()
    o['label'] = r.obj()
    o['x'] = r.i32()
    o['y'] = r.i32()


@h('CFreePad')
def _(r, o):
    base(r, o)
    o['x'] = r.i32()
    o['y'] = r.i32()
    o['style'] = r.obj()
    o['o2'] = r.obj()
    o['rot'] = r.i32()
    o['a'] = r.raw(13)
    o['layer'] = r.obj()
    o['valpos'] = r.obj()
    o['t'] = r.raw(8)


@h('CVia')
def _(r, o):
    o['node'] = r.obj()
    o['a'] = r.u32()
    o['x'] = r.i32()
    o['y'] = r.i32()
    o['style'] = r.obj()
    o['o2'] = r.obj()
    o['a'] = r.raw(17)
    o['u'] = r.u8()
    o['span'] = r.obj()
    o['t'] = r.raw(1)


@h('CPadStyle')
def _(r, o):
    base(r, o)
    o['name'] = r.str()
    o['w'] = r.i32()
    o['shape'] = r.u32()
    o['drill'] = r.i32()
    o['h'] = r.i32()
    o['a'] = r.raw(24)


@h('CPadInstance')
def _(r, o):
    o['sym'] = r.obj()
    o['a'] = r.raw(4)
    o['node'] = r.obj()
    o['pad'] = r.obj()
    o['valpos'] = r.obj()
    o['style'] = r.obj()        # per-pad style override (null unless the pad was edited on the board)
    o['t'] = r.raw(16 if r.ver >= 23000 else 12)


@h('CCopperInstance')
def _(r, o):
    o['owner'] = r.obj()
    o['a'] = r.raw(4)
    o['copper'] = r.obj()


def ownedlist(r, o):
    o['owner'] = r.obj()
    o['items'] = r.nulllist()


for n in ['CCopperInstanceArray', 'CPadInstanceArray']:
    H[n] = ownedlist


@h('CSymbolInstance')
def _(r, o):
    o['comp'] = r.obj()
    o['sheet'] = r.obj()
    o['s6'] = r.raw(8 if r.ver >= 23000 else 6)
    o['x'] = r.i32()
    o['y'] = r.i32()
    o['symbol'] = r.obj()
    o['coppers'] = r.obj()
    o['pads'] = r.obj()
    o['texts'] = r.obj()
    o['valpos'] = r.obj()
    o['rot'] = r.i32()
    o['b'] = r.raw(7)
    o['scale'] = r.f64()


@h('CComponentInstance')
def _(r, o):
    o['o0'] = r.obj()
    o['attrs'] = r.obj()
    o['w'] = r.u16()
    o['component'] = r.obj()
    o['name'] = r.str()
    o['syms'] = r.obj()
    o['t'] = r.raw(12)


@h('CAttributeArray')
def _(r, o):
    o['owner'] = r.obj()
    o['items'] = r.nulllist()
    o['names'] = r.obj()


@h('CAttribute')
def _(r, o):
    o['owner'] = r.obj()
    o['a'] = r.raw(4)
    o['name'] = r.obj()
    o['value'] = r.str()
    o['t'] = r.u8()


@h('CAttributeName')
def _(r, o):
    base(r, o)
    o['name'] = r.str()
    o['t'] = r.raw(5)


H['CAttributeNameArray'] = array


@h('CComponent')
def _(r, o):
    base(r, o)
    o['pcb'] = r.obj()
    o['t'] = r.raw(6 if r.ver >= 23000 else 5)


@h('CPcbComponent')
def _(r, o):
    o['ver'] = r.u32()
    o['owner'] = r.obj()
    o['attrs'] = r.obj()
    o['w'] = r.u8()
    o['s0'] = r.str()
    o['name'] = r.str()
    o['pkg'] = r.str()
    o['gatemaps'] = r.obj()
    o['time'] = r.u32()
    o['lib'] = r.str()
    if r.ver >= 23000:
        o['x23'] = r.raw(2)
    o['scm'] = r.obj()


def carray(r, o):
    o['owner'] = r.obj()
    n = r.u16()
    o['items'] = r.counted(n, r.obj)


for n in ['CGateMapArray', 'CGatePinArray', 'CGateArray']:
    H[n] = carray


@h('CGateMap')
def _(r, o):
    o['owner'] = r.obj()
    o['a'] = r.raw(4)
    o['pins'] = r.obj()
    o['t'] = r.u8()


@h('CGatePin')
def _(r, o):
    o['owner'] = r.obj()
    o['a'] = r.raw(4)
    o['pin'] = r.str()
    o['pad'] = r.str()
    o['net'] = r.str()
    if r.ver >= 23000:
        o['x23'] = r.raw(4)


@h('CScmComponent')
def _(r, o):
    o['ver'] = r.u32()
    o['owner'] = r.obj()
    o['attrs'] = r.obj()
    o['w'] = r.u8()
    o['s0'] = r.str()
    o['s1'] = r.str()
    o['name'] = r.str()
    o['gates'] = r.obj()
    o['prefix'] = r.str()
    o['desc'] = r.str()
    o['time'] = r.u32()
    o['lib'] = r.str()


@h('CGate')
def _(r, o):
    o['owner'] = r.obj()
    o['a'] = r.raw(4)
    o['sym'] = r.str()
    n = r.u32()
    o['pins'] = r.counted(n, r.str)
    o['symlib'] = r.str()


@h('CSymbolInstanceArray')
def _(r, o):
    o['owner'] = r.obj()
    o['items'] = r.nulllist()


@h('CSheet')
def _(r, o):
    base(r, o)
    o['name'] = r.str()


@h('CSymbol')
def _(r, o):
    o['ver'] = r.u32()
    o['a'] = r.raw(6)
    if r.ver >= 23000:
        o['name0'] = r.str()
    o['coppers'] = r.obj()
    o['pads'] = r.obj()
    o['b'] = r.raw(6)
    o['texts'] = r.obj()
    o['name'] = o['name0'] if r.ver >= 23000 else r.str()
    o['valpos'] = r.obj()
    o['c'] = r.raw(98)
    o['lib'] = r.str()
    o['t'] = r.u8()


@h('CValuePositionArray')
def _(r, o):
    o['owner'] = r.obj()
    o['items'] = r.nulllist()


@h('CValuePosition')
def _(r, o):
    o['owner'] = r.obj()
    o['a'] = r.raw(4)
    o['style'] = r.obj()
    o['u'] = r.u8()
    o['x'] = r.i32()
    o['y'] = r.i32()
    o['rot'] = r.i32()
    o['flags'] = r.u32()
    o['b'] = r.raw(13)
    o['kind'] = r.u32()
    o['c'] = r.raw(4)
    o['u2'] = r.u8()
    o['text'] = r.str()


@h('CTextStyle')
def _(r, o):
    base(r, o)
    o['name'] = r.str()
    o['h'] = r.i32()
    o['w'] = r.i32()
    o['t'] = r.raw(14 if r.ver >= 23000 else 5)


@h('CTrack')
def _(r, o):
    o['owner'] = r.obj()
    o['segs'] = r.nulllist()
    o['style'] = r.obj()
    o['layer'] = r.obj()
    o['t'] = r.raw(2)


@h('CTrackSegment')
def _(r, o):
    o['x'] = r.i32()
    o['y'] = r.i32()
    o['a'] = r.raw(4)
    o['k'] = r.u8()
    o['next'] = r.obj()
    o['parent'] = r.obj()
    o['style'] = r.obj()
    o['u'] = r.u8()


@h('CTrackStyle')
def _(r, o):
    base(r, o)
    o['name'] = r.str()
    o['width'] = r.i32()


H['CNodeArray'] = ownedlist


@h('CNetClass')
def _(r, o):
    base(r, o)
    o['name'] = r.str()
    o['a'] = r.raw(4)
    o['ts1'] = r.obj()
    o['ts2'] = r.obj()
    o['via'] = r.obj()
    n = 0
    while r.d[r.p] == 0 and n < 40:
        r.p += 1; n += 1
    o['pre'] = n
    units = []
    r.quiet += 1
    while r.d[r.p] == 5:
        units.append(r.raw(24))
    r.quiet -= 1
    o['units'] = units
    o['b'] = r.raw(11)


@h('CJunction')
def _(r, o):
    o['node'] = r.obj()
    o['a'] = r.u32()
    o['x'] = r.i32()
    o['y'] = r.i32()
    o['style'] = r.obj()
    o['o2'] = r.obj()
    o['b'] = r.raw(17)


H['CFreeTextArray'] = array


@h('CFreeText')
def _(r, o):
    o['owner'] = r.obj()
    o['a'] = r.raw(4)
    o['style'] = r.obj()
    o['u'] = r.u8()
    o['x'] = r.i32()
    o['y'] = r.i32()
    o['rot'] = r.i32()
    o['flags'] = r.u32()
    o['b'] = r.raw(13)
    o['text'] = r.str()
    o['t'] = r.u8()


H['CTextInstanceArray'] = ownedlist


@h('CTextInstance')
def _(r, o):
    o['owner'] = r.obj()
    o['a'] = r.raw(4)
    o['text'] = r.obj()


@h('CDesignSpacings')
def _(r, o):
    base(r, o)
    o['u'] = r.u8()
    n = r.u16()
    o['rules'] = r.counted(n, lambda: r.raw(8))
    o['t'] = r.raw(4)


@h('CNetName')
def _(r, o):
    o['owner'] = r.obj()
    o['a'] = r.raw(4)
    o['style'] = r.obj()
    o['u'] = r.u8()
    o['x'] = r.i32()
    o['y'] = r.i32()
    o['rot'] = r.i32()
    o['flags'] = r.u32()
    o['b'] = r.raw(13)
    o['t'] = r.u8()


@h('CArea')
def _(r, o):
    base(r, o)
    o['style'] = r.obj()
    o['b'] = r.u8()
    o['shape'] = r.obj()
    o['c'] = r.raw(4)
    o['net'] = r.obj()
    o['fills'] = r.obj()


@h('CCopperTerminal')
def _(r, o):
    o['copper'] = r.obj()        # the poured copper polygon (a CFreeCopper)
    o['a'] = r.u32()
    o['x'] = r.i32()
    o['y'] = r.i32()
    o['style'] = r.obj()
    o['o2'] = r.obj()
    o['b'] = r.raw(17)


@h('CDesignCutout')
def _(r, o):
    o['owner'] = r.obj()
    o['segs'] = r.nulllist()
    o['t'] = r.raw(2)


H['CDesignList'] = ownedlist
