"""Redline completion checker v1.
Usage: python check.py MARKUP.pdf REVISED.pdf OUTDIR

For every marked-up change on the markup set, find the same sheet in the revised set and check
whether the change was made: DONE / PARTIAL / MISSED / REVIEW, with before/after crops.

Markups are read two ways:
  1. PDF comments (Bluebeam, Acrobat, Foxit): clouds, boxes, ink, strikeouts, text boxes.
  2. Markups drawn into the page (flattened): clouds found by their scalloped shape, any colour.
Sheets are matched by sheet number (title block, any common format) and aligned automatically,
so a revised sheet plotted at another scale or position still compares.
Safety rule: when unsure, never say DONE.
"""
import sys, os, re, difflib, json, html, math
from collections import Counter, defaultdict
import pymupdf as fz

TESS = next((p for p in ('C:/Program Files/Tesseract-OCR/tesseract.exe',) if os.path.exists(p)), 'tesseract')

# ----------------------------------------------------------------------------- caches
_wcache, _dcache = {}, {}
def _key(page): return (page.parent.name, page.number)

def page_words(page):
    k = _key(page)
    if k not in _wcache:
        ws = page.get_text('words')
        # Acrobat 'AutoCAD SHX Text' comments hold the drawing's own text: use them as words, never as markups
        for a in page.annots() or []:
            if is_shx(a):
                r = a.rect; parts = (a.info.get('content') or '').split()
                step = r.width / max(1, len(parts))
                ws += [(r.x0 + i * step, r.y0, r.x0 + (i + 1) * step, r.y1, p, 0, 0, i) for i, p in enumerate(parts)]
        _wcache[k] = ws
    return _wcache[k]

def is_shx(a):
    return 'SHX' in (a.info.get('title') or '') or 'SHX' in (a.info.get('subject') or '')

def page_drawings(page):
    k = _key(page)
    if k not in _dcache: _dcache[k] = page.get_drawings()
    return _dcache[k]

def norm(s):
    return re.sub(r'[^A-Z0-9/."\'-]', '', s.upper())

# ----------------------------------------------------------------------------- sheet numbers
SHEET_RE = re.compile(r'^[A-Z]{1,3}[-.]?\d{1,3}(?:[.-]\d{1,3})?[A-Z]?$')

def _ocr(page, clip):
    import subprocess, tempfile
    tmp = os.path.join(tempfile.gettempdir(), 'rc_title.png')
    page.get_pixmap(dpi=300, clip=clip).save(tmp)
    try:
        return subprocess.run([TESS, tmp, '-', '--psm', '6'], capture_output=True, text=True,
                              encoding='utf-8', errors='ignore').stdout or ''
    except FileNotFoundError:
        return ''

def sheet_no(page):
    W, H = page.rect.width, page.rect.height
    # a) "STANDARD PLAN NO 266" style header
    m = re.search(r'(?<!SEE )(?:STANDARD PLAN|SHEET|DRAWING) NO\.?\s*([0-9]{3}[a-z]?)',
                  page.get_text(clip=fz.Rect(0, 0, W, max(60, H * .09))))
    if m: return m.group(1)
    # b) title block: biggest sheet-number-looking word in the bottom-right corner (or right strip)
    best = None
    for zone in (fz.Rect(W * .6, H * .75, W, H), fz.Rect(W * .82, 0, W, H)):
        for w in page_words(page):
            if zone.contains(fz.Rect(w[:4])) and SHEET_RE.match(w[4]) and re.search(r'\d', w[4]):
                h = w[3] - w[1]
                if not best or h > best[0]: best = (h, w[4])
        if best: return best[1]
    if page.get_text().strip():
        return None
    # c) no text layer: OCR the header, then the title block
    t = _ocr(page, fz.Rect(W * .5, 15, W, 75))
    m = re.search(r'NO\.?\s*([0-9OIl]{3}[a-z]?)', t)
    if m: return m.group(1).replace('O', '0').replace('I', '1').replace('l', '1')
    for tok in _ocr(page, fz.Rect(W * .6, H * .8, W, H)).split():
        if SHEET_RE.match(tok) and re.search(r'\d', tok): return tok
    return None

# ----------------------------------------------------------------------------- markups
REGION_ANNOTS = {'Square', 'Circle', 'Polygon', 'PolyLine', 'Ink', 'Highlight', 'Underline', 'Squiggly'}
COMMENT_ANNOTS = {'FreeText', 'Text', 'Callout'}

class Markup:
    """everything the reviewer added to one sheet"""
    def __init__(self, page):
        self.page = page
        self.regions = []          # (rect, source)
        self.comments = []         # (rect, text)
        self.struck = []           # word tuples that must be deleted
        self.ink_colors = set()    # colours of flattened reviewer ink (for masking)
        self.from_annots = False
        self.text_rects = []      # PDF text-box comments
        self.ink_regions = []     # freehand pen marks (instructions on the old sheet)

def read_annot_markup(page, mk):
    for a in page.annots() or []:
        if is_shx(a): continue
        t = a.type[1]
        info = (a.info.get('content') or '').strip()
        r = fz.Rect(a.rect)
        if t in COMMENT_ANNOTS:
            mk.comments.append((r, info or t)); mk.text_rects.append(r)
        elif t == 'StrikeOut':
            q = [fz.Quad(p) if not isinstance(p, fz.Quad) else p for p in _quads(a)]
            for w in page_words(page):
                wr = fz.Rect(w[:4])
                if any(wr.intersects(qq.rect) and wr.intersect(qq.rect).get_area() > .5 * wr.get_area() for qq in q):
                    mk.struck.append(w)
            mk.regions.append((r + (-3, -3, 3, 3), 'strikeout'))
            if info: mk.comments.append((r, info))
        elif t in REGION_ANNOTS or t in ('Line',):
            if t == 'Line' and r.width * r.height < 400:     # arrows / leaders are not regions
                continue
            mk.regions.append((r, t.lower()))
            if info: mk.comments.append((r, info))
    mk.from_annots = bool(mk.regions or mk.comments)

def _quads(a):
    v = a.vertices or []
    return [fz.Quad(v[i:i + 4]) for i in range(0, len(v) - 3, 4)]

def _bulge(it):
    p0, c1, c2, p3 = it[1], it[2], it[3], it[4]
    chord = abs(p3 - p0)
    if chord < 1e-3: return chord, 0
    def dist(p):
        return abs((p3.x - p0.x) * (p0.y - p.y) - (p0.x - p.x) * (p3.y - p0.y)) / chord
    return chord, max(dist(c1), dist(c2)) / chord

def find_flat_clouds(page):
    """clouds drawn into the page: groups of small scallop arcs of one colour, lying on the
    outline of their group (hatching / rocks fill their area, clouds only trace the edge)."""
    arcs = defaultdict(list)
    for d in page_drawings(page):
        c = d.get('color')
        if not c or (d.get('width') or 0) > 2.5: continue
        for it in d['items']:
            if it[0] != 'c': continue
            chord, b = _bulge(it)
            if 1.5 < chord < 30 and b > .1:
                arcs[tuple(round(v, 2) for v in c)].append(fz.Rect(it[1], it[4]).normalize() | it[2] | it[3])
    clouds = []
    for col, rs in arcs.items():
        for box, members in _cluster(rs, gap=6):
            dark = all(v < .15 for v in col)
            if len(members) < (24 if dark else 10) or box.width < 30 or box.height < 10: continue
            if dark and (box.width < 60 or len(members) < box.width / 6): continue   # logos, bolt circles
            if abs(box.width - box.height) < .15 * max(box.width, box.height) and box.width < 45:
                continue                                                          # round tags / bubbles
            edge = sum(1 for m in members if min(m.x0 - box.x0, box.x1 - m.x1, m.y0 - box.y0, box.y1 - m.y1) < 7)
            if edge / len(members) < .75: continue
            sizes = sorted(max(m.width, m.height) for m in members)
            if sizes[len(sizes) // 2] > 25: continue
            clouds.append((box, col))
    return clouds

def _cluster(rects, gap):
    rects = [fz.Rect(r) for r in rects]
    par = list(range(len(rects)))
    def f(i):
        while par[i] != i: par[i] = par[par[i]]; i = par[i]
        return i
    cell = max(gap * 4, 40); grid = defaultdict(list)
    for i, r in enumerate(rects):
        g = r + (-gap, -gap, gap, gap)
        seen = set()
        for gx in range(int(g.x0 // cell), int(g.x1 // cell) + 1):
            for gy in range(int(g.y0 // cell), int(g.y1 // cell) + 1):
                for j in grid[(gx, gy)]:
                    if j in seen: continue
                    seen.add(j)
                    if g.intersects(rects[j]): par[f(i)] = f(j)
                grid[(gx, gy)].append(i)
    out = defaultdict(list)
    for i, r in enumerate(rects): out[f(i)].append(r)
    groups = []
    for mem in out.values():
        b = fz.Rect(mem[0])
        for m in mem[1:]: b |= m
        groups.append((b, mem))
    # boxes that now overlap (grown by merging) merge once more
    if len(groups) < len(rects) and any((a[0] + (-gap, -gap, gap, gap)).intersects(b[0]) for k, a in enumerate(groups) for b in groups[k+1:]):
        merged = _cluster([g[0] for g in groups], gap)
        res = []
        for b, _ in merged:
            res.append((b, [m for g in groups if b.contains(g[0]) for m in g[1]]))
        return res
    return groups

def _is_reviewer_color(c, mk):
    if not c or len(c) != 3: return False
    c = tuple(round(v, 2) for v in c)
    if c in mk.ink_colors: return True
    r, g, b = c
    return r > .55 and g < .35 and b < .35          # red-ish ink is never drawing content

def read_flat_markup(page, mk):
    clouds = find_flat_clouds(page)
    mk.ink_colors = {col for _, col in clouds if not all(v < .05 for v in col)}
    mk.cloud_boxes = [b for b, _ in clouds]
    for box, _ in clouds:
        mk.regions.append((box, 'cloud'))
    # freehand pen ink (red, no clouds): group red strokes and red hand lettering into marked areas
    pen = []
    for d in page_drawings(page):
        c = d.get('color') or d.get('fill')
        if not c or len(c) != 3 or not (c[0] > .55 and c[1] < .35 and c[2] < .35): continue
        r = fz.Rect(d['rect'])
        if any(b.contains(r) for b, _ in clouds): continue
        if r.width > page.rect.width * .5 or r.height > page.rect.height * .5: continue   # border / title stamp
        pen.append(r + (-.5, -.5, .5, .5))
    for box, mem in _cluster(pen, gap=12):
        if len(mem) < 3 and box.width * box.height < 300: continue                        # specks
        box = box + (-8, -8, 8, 8)                                                         # a tick needs context
        mk.ink_regions.append(box)
        mk.regions.append((box, 'pen'))
        mk.ink_colors.add((1.0, 0.0, 0.25))
    # comments: text in reviewer colour, or lower-case free text
    blocks = page.get_text('dict')['blocks']
    for b in blocks:
        for l in b.get('lines', []):
            spans = l['spans']
            txt = ' '.join(s['text'] for s in spans).strip()
            if not txt: continue
            col = fz.sRGB_to_pdf(spans[0]['color'])
            low = re.search(r'[a-z]{3}', txt) and not re.search(r'[A-Z]{4}', txt)                 and not re.search(r'\b(?:City|County|State|Department|Edition|Inc|LLC)\b', txt)
            if _is_reviewer_color(col, mk) or low:
                mk.comments.append((fz.Rect(l['bbox']), txt))
    mk.comment_rects = [r for r, _ in mk.comments]
    # struck words: a line in reviewer colour (or black) through the middle of a word
    lines = []
    for d in page_drawings(page):
        c = d.get('color') or (1, 1, 1)
        if not (c[0] < .2 or _is_reviewer_color(c, mk)): continue
        for it in d['items']:
            if it[0] == 'l' and abs(it[1].y - it[2].y) < 1.2:
                lines.append((min(it[1].x, it[2].x), max(it[1].x, it[2].x), it[1].y))
    byy = defaultdict(list)                                  # index lines by height: big sheets have 10k+ lines
    for ln in lines: byy[int(ln[2] // 4)].append(ln)
    for w in page_words(page):
        mid, h = (w[1] + w[3]) / 2, w[3] - w[1]
        cand = [ln for k in range(int((mid - h) // 4), int((mid + h) // 4) + 1) for ln in byy.get(k, ())]
        if any(abs(y - mid) < h * .25 and x0 <= w[0] + 1 and x1 >= w[2] - 1 for x0, x1, y in cand):
            mk.struck.append(w)

def read_markup(page):
    mk = Markup(page)
    read_annot_markup(page, mk)
    if not mk.from_annots:
        read_flat_markup(page, mk)
    # merge overlapping regions
    mk.regions = [(b, 'cloud') for b, _ in _cluster([r for r, _ in mk.regions], gap=4)] if mk.regions else []
    mk.regions = [(r, s) for r, s in mk.regions if r.width > 6 and r.height > 4]
    # comments with no region nearby become their own (text-only) markups
    for cr, txt in mk.comments:
        if not any((cr + (-150, -150, 150, 150)).intersects(r) for r, _ in mk.regions) and mk.from_annots:
            mk.regions.append((cr, 'comment-only'))
    return mk

def is_comment_word(w, mk):
    wr = fz.Rect(w[:4])
    if mk.from_annots:                               # text box comments can show up in the page text
        return any(wr.intersects(r) and wr.intersect(r).get_area() > .5 * wr.get_area() for r in mk.text_rects)
    if re.search(r'[a-z]', w[4]) and not re.search(r'[A-Z]{2}', w[4]): return True
    return any(wr.intersects(r) for r in getattr(mk, 'comment_rects', []))

# ----------------------------------------------------------------------------- alignment
class Align:
    """markup page coords -> revised page coords (uniform scale + shift)"""
    def __init__(self, s=1.0, tx=0.0, ty=0.0, n=0):
        self.s, self.tx, self.ty, self.n = s, tx, ty, n
    def pt(self, x, y): return (self.s * x + self.tx, self.s * y + self.ty)
    def rect(self, r):
        x0, y0 = self.pt(r.x0, r.y0); x1, y1 = self.pt(r.x1, r.y1)
        return fz.Rect(x0, y0, x1, y1)
    def inv_rect(self, r):
        return fz.Rect((r.x0 - self.tx) / self.s, (r.y0 - self.ty) / self.s,
                       (r.x1 - self.tx) / self.s, (r.y1 - self.ty) / self.s)

def align(mp, cp):
    def uniq(page):
        c = Counter(norm(w[4]) for w in page_words(page))
        return {norm(w[4]): ((w[0] + w[2]) / 2, (w[1] + w[3]) / 2) for w in page_words(page)
                if len(norm(w[4])) >= 4 and c[norm(w[4])] == 1}
    a, b = uniq(mp), uniq(cp)
    pairs = [(a[k], b[k]) for k in a.keys() & b.keys()]
    if len(pairs) < 6:
        return Align()
    best = None
    # robust: scale from many random-ish pair distances, then median shift; keep the best consensus
    scales = []
    for i in range(0, len(pairs), max(1, len(pairs) // 60)):
        for j in range(i + 1, len(pairs), max(1, len(pairs) // 15)):
            (p1, q1), (p2, q2) = pairs[i], pairs[j]
            d1 = math.dist(p1, p2)
            if d1 > 50: scales.append(math.dist(q1, q2) / d1)
    s = sorted(scales)[len(scales) // 2] if scales else 1.0
    if abs(s - 1) < .01: s = 1.0
    txs = sorted(q[0] - s * p[0] for p, q in pairs); tys = sorted(q[1] - s * p[1] for p, q in pairs)
    tx, ty = txs[len(txs) // 2], tys[len(tys) // 2]
    good = sum(1 for p, q in pairs if math.dist((s * p[0] + tx, s * p[1] + ty), q) < 3)
    if good / len(pairs) < .3:
        return Align()
    return Align(s, tx, ty, good)

# ----------------------------------------------------------------------------- comparison
def words_in(page, rect):
    ws = [w for w in page_words(page) if rect.contains(fz.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2))]
    return sorted(ws, key=lambda w: (round((w[1] + w[3]) / 2 / 4), w[0]))

def ink(page, rect, dpi, annots=True, size=None):
    from PIL import Image
    pm = page.get_pixmap(matrix=fz.Matrix(dpi / 72, dpi / 72), clip=rect, colorspace=fz.csGRAY, annots=annots)
    im = Image.frombytes('L', (pm.width, pm.height), pm.samples)
    if size and im.size != size: im = im.resize(size)
    return im.point(lambda v: 255 if v < 160 else 0)

_mask_cache = {}
def reviewer_mask(mk, rect, dpi, size):
    """flattened reviewer ink (clouds, leaders, comment text) to ignore when comparing"""
    from PIL import Image, ImageFilter
    if mk.from_annots:
        return Image.new('L', size, 0)
    page = mk.page; key = _key(page)
    if key not in _mask_cache:
        doc = fz.open(); np_ = doc.new_page(width=page.rect.width, height=page.rect.height)
        box, sh = np_.new_shape(), np_.new_shape()
        for w in page_words(page):
            if is_comment_word(w, mk): box.draw_rect(fz.Rect(w[:4]) + (-1, -1, 1, 1))
        for d in page_drawings(page):
            c = d.get('color') or d.get('fill')
            if not _is_reviewer_color(c, mk): continue
            if d.get('fill'): box.draw_rect(d['rect'])
            for it in d['items']:
                if it[0] == 'l': sh.draw_line(it[1], it[2])
                elif it[0] == 'c': sh.draw_bezier(it[1], it[2], it[3], it[4])
                elif it[0] == 're': sh.draw_rect(it[1])
        sh.finish(color=(0, 0, 0), width=1.5); sh.commit()
        box.finish(color=(0, 0, 0), fill=(0, 0, 0), width=1); box.commit()
        _mask_cache[key] = (doc, np_)
    im = ink(_mask_cache[key][1], rect, dpi, size=size)
    return im.filter(ImageFilter.MaxFilter(5))

def raster_score(mk, cp, rect, A, dpi=100):
    from PIL import ImageChops, ImageFilter
    inner = rect + (5, 5, -5, -5)
    if inner.width < 5 or inner.height < 5: inner = rect
    a = ink(mk.page, inner, dpi, annots=False)
    if min(a.size) < 8: return None                 # sliver: too thin to compare (PIL filters crash on it)
    b = ink(cp, A.rect(inner), dpi / A.s, size=a.size)
    m = reviewer_mask(mk, inner, dpi, a.size)
    a = ImageChops.subtract(a, m); b = ImageChops.subtract(b, m)
    da, db = a.filter(ImageFilter.MaxFilter(5)), b.filter(ImageFilter.MaxFilter(5))
    cnt = lambda im: im.convert('L').histogram()[255]
    na, nb = cnt(a), cnt(b)
    if na < 20: return None
    rec = cnt(ImageChops.logical_and(a.convert('1'), db.convert('1'))) / na
    pre = cnt(ImageChops.logical_and(b.convert('1'), da.convert('1'))) / nb if nb else 0
    return min(rec, pre)

def _has(page, word, box, pad=4):
    b = box + (-pad, -pad, pad, pad)
    return norm(word) in ''.join(norm(w[4]) for w in page_words(page) if b.intersects(fz.Rect(w[:4])))

def _same(w, x): return abs(w[0] - x[0]) < .5 and abs(w[1] - x[1]) < .5

def text_match(mk, cp, rect, A):
    """words that differ inside the region, checked by position both ways"""
    mp = mk.page
    inside = rect + (-2, -2, 2, 2); c_inside = A.rect(inside)
    mws = [w for w in page_words(mp) if inside.contains(fz.Rect(w[:4])) and not is_comment_word(w, mk) and norm(w[4])]
    cws = [w for w in page_words(cp) if c_inside.contains(fz.Rect(w[:4])) and norm(w[4])]
    if not mk.from_annots:
        cws = [w for w in cws if not (re.search(r'[a-z]', w[4]) and not re.search(r'[A-Z]{2}', w[4]))]
    wide = rect + (-30, -12, 30, 12)
    m_all = ''.join(norm(w[4]) for w in page_words(mp) if wide.contains(fz.Point(w[0], w[1])))
    c_all = ''.join(norm(w[4]) for w in page_words(cp) if A.rect(wide).contains(fz.Point(w[0], w[1])))
    bad = moved = 0
    for w in mws:
        struck_w = any(_same(w, d) for d in mk.struck)
        here = _has(cp, w[4], A.rect(fz.Rect(w[:4])))
        found = here or (len(norm(w[4])) >= 3 and norm(w[4]) in c_all)
        if found == struck_w: bad += 1               # struck words must be gone, the rest present
        elif found and not here and not struck_w: moved += 1
    for w in cws:                                    # nothing new may appear inside the region
        here = _has(mp, w[4], A.inv_rect(fz.Rect(w[:4])))
        if not (here or (len(norm(w[4])) >= 3 and norm(w[4]) in m_all)): bad += 1
        elif not here: moved += 1
    return bad, len(mws), moved

def seq_match(keep, cw, cw_wide, mw_wide, geo):
    ops = difflib.SequenceMatcher(None, keep, cw, autojunk=False).get_opcodes()
    for k, (op, i1, i2, j1, j2) in enumerate(ops):
        if op == 'equal': continue
        if op == 'insert' and (k == 0 or k == len(ops) - 1): continue
        if op == 'delete' and len(keep[i1:i2]) >= 6 and keep[i1:i2] in cw_wide: continue
        if op == 'insert' and len(cw[j1:j2]) >= 4 and cw[j1:j2] in mw_wide: continue
        if op in ('insert', 'delete') and geo is not None and geo >= .97: continue
        return False
    return True

def compare(mk, cp, rect, A):
    mp = mk.page
    mw = [w for w in words_in(mp, rect) if not is_comment_word(w, mk)]
    raw_all = ' '.join(w[4] for w in words_in(mp, rect))
    if not mk.from_annots and words_in(mp, rect) and not mw and re.search(r'[a-z]{3}', raw_all):
        return 'NOTE', None, raster_score(mk, cp, rect, A)     # cloud drawn around a comment only
    if mk.from_annots and not mw:
        has_note = any(rect.intersects(cr) for cr, _ in mk.comments)
        g = raster_score(mk, cp, rect, A)
        if has_note and (g is None or g == 0):
            return 'NOTE', None, g                               # cloud around a text box only
    keep = ''.join(norm(w[4]) for w in mw if not any(_same(w, d) for d in mk.struck))
    cw = ''.join(norm(w[4]) for w in words_in(cp, A.rect(rect)))
    mw_wide = ''.join(norm(w[4]) for w in words_in(mp, rect + (-60, -30, 60, 30)))
    cw_wide = ''.join(norm(w[4]) for w in words_in(cp, A.rect(rect + (-25, -8, 25, 8))))
    txt = difflib.SequenceMatcher(None, keep, cw).ratio() if keep else None
    geo = raster_score(mk, cp, rect, A)
    exact = None; nwords = 0
    if mw:
        bad, nwords, moved = text_match(mk, cp, rect, A)
        seq_ok = bool(keep) and not mk.struck and seq_match(keep, cw, cw_wide, mw_wide, geo)
        exact = (bad == 0 and moved <= nwords // 20) or seq_ok
        reflowed = bad == 0 and not exact            # same words, but re-arranged: let a person look
    s = geo if geo is not None else txt
    if exact is False and s is not None: s = min(s, .89)
    if exact is False and reflowed and s is not None: s = max(min(s, .89), .7)
    # text-heavy cloud: exact text is the stronger proof. A few words (a tag on a moved leader) prove nothing
    if exact and nwords >= 3 and s is not None and s >= .7: s = max(s, .9)
    if s is None: status = 'REVIEW'
    elif s >= .9: status = 'DONE'
    elif s < .7: status = 'MISSED'
    else: status = 'PARTIAL'
    return status, txt, geo

# ----------------------------------------------------------------------------- note check (rules)
# Reads the reviewer's note and checks the part that CAN be checked. Never changes the status;
# adds a "note check" opinion: likely right / likely wrong / (blank = nothing checkable).
_VERB_REMOVE = r'\b(remove|delete|omit|eliminate|take out|strike|demo(?:lish)?)\b'
_VERB_ADD = r'\b(add|provide|install|insert|show|include)\b'
_VERB_CHANGE = r'\b(?:change|revise|update|rename|correct|replace)\b[^"“]*?\bto\b|\bshould (?:be|read)\b|\bto read\b'

def _region_stats(page, rect, dpi=60, annots=False):
    im = ink(page, rect, dpi, annots=annots)
    arcs = 0
    for d in page_drawings(page):
        if not fz.Rect(d['rect']).intersects(rect): continue
        c = d.get('color') or d.get('fill')
        if c and len(c) == 3 and c[0] > .55 and c[1] < .35 and c[2] < .35: continue   # reviewer ink
        for it in d['items']:
            if it[0] == 'c' and rect.contains(it[1]) and abs(it[4] - it[1]) > 6: arcs += 1
    return im.histogram()[255], arcs

def _target_text(note):
    q = re.findall(r'["“]([^"”]{2,40})["”]', note)
    if q: return q[-1]
    m = re.search('(?:' + _VERB_CHANGE + r')\s*(.+)$', note, re.I)
    return m.group(1).strip(' .') if m else None

def note_check(mk, cp, r, A, note):
    if not note or '?' in note: return '', ''
    words = lambda page, rr: ' '.join(norm(w[4]) for w in words_in(page, rr))
    big = r + (-6, -6, 6, 6)
    before_txt = ' '.join(norm(w[4]) for w in words_in(mk.page, big) if not is_comment_word(w, mk))
    after_txt = words(cp, A.rect(big))
    tgt = _target_text(note)
    if tgt and re.search(_VERB_CHANGE, note, re.I) or (tgt and not re.search(_VERB_REMOVE, note, re.I)):
        t = norm(tgt.replace(' ', ''))
        if len(t) >= 2:
            if t in after_txt.replace(' ', ''): return 'likely right', f'"{tgt}" now shows in the area'
            return 'likely wrong', f'"{tgt}" not found in the area'
    if re.search(_VERB_REMOVE, note, re.I):
        if tgt:                                                   # remove a named text
            t = norm(tgt.replace(' ', ''))
            if t in after_txt.replace(' ', ''): return 'likely wrong', f'"{tgt}" is still there'
            if t in before_txt.replace(' ', ''): return 'likely right', f'"{tgt}" is gone'
        (na, _), (nb, _) = _region_stats(mk.page, r), _region_stats(cp, A.rect(r))
        if na and nb < .85 * na: return 'likely right', f'linework reduced {100 - round(100 * nb / na)}%'
        if na and nb > 1.1 * na: return 'likely wrong', 'linework increased, but the note says remove'
        return '', ''
    if re.search(_VERB_ADD, note, re.I):
        (na, aa), (nb, ab) = _region_stats(mk.page, r), _region_stats(cp, A.rect(r))
        if re.search(r'\bdoors?\b', note, re.I):
            # door-size arcs (chord >= 20pt) in the revised area that were not on the marked sheet
            def swings(page, rr, s=1.0, tx=0.0, ty=0.0):
                return {(round((s * it[1].x + tx) / 3), round((s * it[1].y + ty) / 3),
                         round((s * it[4].x + tx) / 3), round((s * it[4].y + ty) / 3))
                        for d in page_drawings(page) if fz.Rect(d['rect']).intersects(rr)
                        for it in d['items'] if it[0] == 'c' and abs(it[4] - it[1]) >= 20
                        and (rr + (-10, -10, 10, 10)).contains((it[1] + it[4]) * .5)}
            new_sw = swings(cp, A.rect(r)) - swings(mk.page, r, A.s, A.tx, A.ty)
            if new_sw: return 'likely right', f'{len(new_sw)} new door-size arc(s) appear'
            return 'likely wrong', 'no new door swing found'
        if na and nb > 1.1 * na: return 'likely right', f'linework increased {round(100 * nb / na) - 100}%'
        if na and nb < .9 * na: return 'likely wrong', 'linework reduced, but the note says add'
    return '', ''

def match_comment(mk, r):
    """the reviewer's note for a marked area: comments on/inside the area first (joined), else the
    closest one within reach (edge to edge, not corner to corner), else none. A wrong note is worse than none."""
    on = [(cr, t) for cr, t in mk.comments if cr.intersects(r)]
    if on:
        seen = []
        for _, t in sorted(on, key=lambda n: -(n[0] & r).get_area()):
            if t not in seen: seen.append(t)
        return '; '.join(seen)
    def gap(cr):
        dx = max(cr.x0 - r.x1, r.x0 - cr.x1, 0); dy = max(cr.y0 - r.y1, r.y0 - cr.y1, 0)
        return math.hypot(dx, dy)
    reach = 40 if mk.from_annots else 150      # PDF comments carry their own note; drawn notes sit beside the cloud
    near = min(mk.comments, key=lambda n: gap(n[0]), default=None)
    return near[1] if near and gap(near[0]) <= reach else ''

# ----------------------------------------------------------------------------- run
def main(mk_path, cand_path, out):
    os.makedirs(out + '/img', exist_ok=True)
    M, C = fz.open(mk_path), fz.open(cand_path)
    for D in (M, C):                       # rotated sheets: drawing and page coordinates must agree (in memory only)
        for p in D:
            if p.rotation: p.remove_rotation()
    cidx = {}
    for i, p in enumerate(C):
        cidx.setdefault(sheet_no(p), i)
    if len(M) == len(C) and list(cidx) == [None]:          # no sheet numbers anywhere: pair by page
        cidx = {i: i for i in range(len(C))}
    rows = []
    for i, mp in enumerate(M):
        sn = sheet_no(mp)
        if sn is None and None not in cidx and i in cidx: sn = i
        mk = read_markup(mp)
        if not mk.regions:
            continue
        if (sn is None or sn not in cidx) and len(M) == len(C):           # sheet numbers unreadable / mismatched: pair by page
            cp = C[i]
        elif sn not in cidx:
            rows.append(dict(sheet=sn, n=0, status='MISSED', why='sheet not found in revised set',
                             comment='; '.join(t for _, t in mk.comments)[:300]))
            continue
        else:
            cp = C[cidx[sn]]
        A = align(mp, cp)
        for k, (r, src) in enumerate(sorted(mk.regions, key=lambda x: (x[0].y0, x[0].x0))):
            note = match_comment(mk, r)
            if src == 'comment-only':
                status, txt, geo = 'REVIEW', None, None
            else:
                status, txt, geo = compare(mk, cp, r, A)
            if status == 'NOTE':
                status = 'DONE' if re.search(r'\bnew\b', note, re.I) else 'REVIEW'
            pen = not mk.from_annots and any(r.intersects(b) for b in mk.ink_regions)                 and not any(r.intersects(b) for b in getattr(mk, "cloud_boxes", []))
            if MODE == 'instructions' and (mk.from_annots or pen) and src != 'comment-only':
                # markup sits on the OLD sheet: unchanged area = not done; changed area = a person confirms
                struck_here = any(r.intersects(fz.Rect(w[:4])) for w in mk.struck)
                if '?' in note: status = 'REVIEW'                        # a question, not an instruction
                elif struck_here and mk.from_annots: pass                                   # struck text gone/present already checked
                elif geo is None and txt is None: status = 'REVIEW'
                elif txt is not None and txt < .5 and geo is not None and geo < .995:
                    status = 'CHANGED'                                   # words changed even if the picture barely did
                elif status == 'DONE' or (geo is not None and geo >= .98): status = 'MISSED'   # identical drawing
                else: status = 'CHANGED'                                 # edited: confirm it matches the note
            tag = f'{sn}_{k + 1}'.replace('/', '-')
            clip = (r + (-15, -15, 15, 15)) & mp.rect                # crops must stay on the sheet
            if clip.is_empty: clip = fz.Rect(r)
            mp.get_pixmap(dpi=110, clip=clip).save(f'{out}/img/{tag}_markup.png')
            cp.get_pixmap(matrix=fz.Matrix(110 / 72 / A.s, 110 / 72 / A.s), clip=(A.rect(clip) & cp.rect) or cp.rect).save(f'{out}/img/{tag}_cand.png')
            nc, ncw = note_check(mk, cp, r, A, note) if status in ('CHANGED', 'PARTIAL', 'DONE') else ('', '')
            rows.append(dict(sheet=sn, n=k + 1, status=status, text=txt, geom=geo, comment=note,
                             note_check=nc, note_why=ncw,
                             source='pdf comments' if mk.from_annots else 'drawn markup',
                             rect=[round(v) for v in r], tag=tag, page=i,
                             align=dict(scale=round(A.s, 4), dx=round(A.tx, 1), dy=round(A.ty, 1))))
    for row in rows: finalise(row)
    json.dump(rows, open(out + '/result.json', 'w'), indent=1, default=str)
    json.dump(dict(markup=mk_path, revised=cand_path, mode=MODE), open(out + '/run.json', 'w'))
    write_log(rows, out, mk_path, cand_path)
    write_html(rows, out, mk_path, cand_path)
    print(Counter(r['status'] for r in rows), len(rows))

# ----------------------------------------------------------------------------- statuses + back-check log
# names say what the tool SAW, never that the work is approved. A person signs off every line.
LABEL = dict(DONE='EDIT MATCHES', CHANGED='EDIT FOUND - CHECK', PARTIAL='EDIT FOUND - CHECK',
             MISSED='NO EDIT FOUND', REVIEW='REVIEW')
LARGE = 200 * 200          # pt^2 (~2.8 x 2.8 in): a small edit can hide inside a mark this big

def finalise(row):
    raw = row['status']; row['raw_status'] = raw; row['why'] = row.get('why', '')
    big = row.get('rect') and (row['rect'][2] - row['rect'][0]) * (row['rect'][3] - row['rect'][1]) > LARGE
    if big and raw in ('DONE', 'MISSED'):
        row['status'] = 'EDIT FOUND - CHECK' if raw == 'DONE' else 'NO EDIT FOUND - CHECK'
        row['why'] = (row['why'] + '; ' if row['why'] else '') + 'large marked area: a small edit can hide inside, look at it'
    else:
        row['status'] = LABEL[raw]
    if raw == 'PARTIAL': row['why'] = row['why'] or 'some of the marked area changed, not all'

def write_log(rows, out, mk, cand):
    import csv
    with open(out + '/backcheck-log.csv', 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['Sheet', 'Markup #', 'Reviewer comment', 'Tool result', 'Why', 'Note check (rules)', 'Note check why', "Claude's view", 'Checked by', 'Date', 'Accepted (Y/N)', 'Notes'])
        for r in rows:
            w.writerow([r['sheet'], r['n'], r.get('comment', ''), r['status'], r.get('why', ''), r.get('note_check', ''), r.get('note_why', ''), r.get('claude_view', ''), '', '', '', ''])
    # printable PDF log: one block per markup with both crops and a sign-off line
    doc = fz.open(); W, H = 612, 792; y = H
    def page():
        p = doc.new_page(width=W, height=H)
        p.insert_text((36, 30), f'Redline back-check log   markup: {os.path.basename(mk)}   revised: {os.path.basename(cand)}', fontsize=7)
        return p, 44
    p = None
    for r in rows:
        if p is None or y > H - 190: p, y = page()
        p.insert_text((36, y + 10), f'Sheet {r["sheet"]}  #{r["n"]}   {r["status"]}', fontsize=10)
        p.insert_textbox(fz.Rect(36, y + 14, W - 36, y + 40), f'Comment: {r.get("comment", "")}   {r.get("why", "")}' + (f'   Note check: {r["note_check"]} ({r.get("note_why", "")})' if r.get('note_check') else '') + (f'   Claude: {r["claude_view"]}' if r.get('claude_view') else ''), fontsize=7)
        for k, x in (('markup', 36), ('cand', 316)):
            f = f'{out}/img/{r.get("tag")}_{k}.png'
            if r.get('tag') and os.path.exists(f):
                try: p.insert_image(fz.Rect(x, y + 42, x + 260, y + 148), filename=f, keep_proportion=True)
                except Exception: pass
        p.insert_text((36, y + 165), 'Checked by: ________________   Date: __________   Accepted:  Y / N', fontsize=8)
        p.draw_line((36, y + 172), (W - 36, y + 172), color=(.7, .7, .7))
        y += 180
    doc.save(out + '/backcheck-log.pdf')

def write_html(rows, out, mk, cand):
    col = {'EDIT MATCHES': '#2e7d32', 'EDIT FOUND - CHECK': '#1565c0', 'NO EDIT FOUND - CHECK': '#ad1457',
           'NO EDIT FOUND': '#c62828', 'REVIEW': '#555'}
    cnt = Counter(r['status'] for r in rows)
    h = [f'<html><head><meta charset=utf-8><title>Redline check</title><style>body{{font-family:sans-serif;margin:16px}}'
         'td{border-bottom:1px solid #ddd;padding:6px;vertical-align:top}img{max-width:330px;border:1px solid #ccc}</style></head><body>',
         f'<h2>Redline check</h2><p>Markup: {html.escape(os.path.basename(mk))}<br>Checked against: {html.escape(os.path.basename(cand))}</p>',
         '<p><i>The tool reports what it saw. A person checks every line and signs the back-check log (backcheck-log.csv / .pdf).</i></p><p>' + ' &nbsp; '.join(f'<b style="color:{col[k]}">{k}</b> {cnt.get(k, 0)}' for k in col) + '</p><table>',
         '<tr><th>Sheet</th><th>#</th><th>Status</th><th>Comment</th><th>Markup</th><th>Revised drawing</th></tr>']
    for r in rows:
        im = (f'<td><img src="img/{r["tag"]}_markup.png"></td><td><img src="img/{r["tag"]}_cand.png"></td>'
              if r.get('tag') else '<td colspan=2></td>')
        sc = f'<br><small>text {r["text"]:.2f}</small>' if r.get('text') is not None else ''
        sc += f'<br><small>pixels {r["geom"]:.2f}</small>' if r.get('geom') is not None else ''
        h.append(f'<tr><td>{r["sheet"]}</td><td>{r["n"]}</td><td style="color:{col[r["status"]]};font-weight:bold">{r["status"]}{sc}</td>'
                 f'<td>{html.escape(str(r.get("comment", "")))}<br><small>{html.escape(r.get("why", ""))}</small>' + (f'<br><b style="color:{"#2e7d32" if r.get("note_check") == "likely right" else "#c62828"}">note check: {r["note_check"]}</b> <small>{html.escape(r.get("note_why", ""))}</small>' if r.get('note_check') else '') + (f'<br><i>Claude: {html.escape(r["claude_view"])}</i>' if r.get('claude_view') else '') + f'</td>{im}</tr>')
    open(out + '/report.html', 'w', encoding='utf-8').write('\n'.join(h) + '</table></body></html>')
    write_dashboard(rows, out, mk, cand)

def write_dashboard(rows, out, mk, cand):
    """One self-contained HTML file (images inlined) - email it, open offline, sign off in the browser."""
    import base64
    def b64(f):
        return 'data:image/png;base64,' + base64.b64encode(open(f, 'rb').read()).decode() if os.path.exists(f) else ''
    sheets = {}
    try:
        M = fz.open(mk)
        for r in rows:
            pg = r.get('page')
            if pg is None or pg in sheets: continue
            p = M[pg]
            if p.rotation: p.remove_rotation()
            z = 900 / max(p.rect.width, p.rect.height)
            sheets[pg] = dict(img='data:image/png;base64,' + base64.b64encode(p.get_pixmap(matrix=fz.Matrix(z, z)).tobytes('png')).decode(),
                              w=p.rect.width, h=p.rect.height)
    except Exception:
        pass
    items = [dict(id=i, sheet=str(r['sheet']), n=r['n'], status=r['status'], comment=str(r.get('comment', '')),
                  why=r.get('why', ''), note=r.get('note_check', ''), note_why=r.get('note_why', ''),
                  claude=r.get('claude_view', ''), rect=r.get('rect'), page=r.get('page'),
                  text=r.get('text'), geom=r.get('geom'),
                  a=b64(f'{out}/img/{r["tag"]}_markup.png') if r.get('tag') else '',
                  b=b64(f'{out}/img/{r["tag"]}_cand.png') if r.get('tag') else '') for i, r in enumerate(rows)]
    data = json.dumps(dict(markup=os.path.basename(mk), revised=os.path.basename(cand), items=items,
                           sheets={str(k): v for k, v in sheets.items()})).replace('</', '<\\/')
    tpl = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'dashboard.html'), encoding='utf-8').read()
    open(out + '/dashboard.html', 'w', encoding='utf-8').write(tpl.replace('/*DATA*/null', data))

MODE = 'instructions'
if __name__ == '__main__':
    a = sys.argv[1:]
    if '--as-revised' in a:      # markups drawn on a copy that already shows the new design (e.g. Seattle)
        a.remove('--as-revised'); MODE = 'as-revised'
    if a and a[0] == '--relog':  # rebuild report + log after Claude's views were written into result.json
        o = a[1]; rows = json.load(open(o + '/result.json')); m = json.load(open(o + '/run.json'))
        write_log(rows, o, m['markup'], m['revised']); write_html(rows, o, m['markup'], m['revised'])
        print('relogged', len(rows))
    else:
        main(*a[:3])
