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

# ----------------------------------------------------------------------------- evidence: which words changed
def _ocr_words(page, rect, dpi=300):
    """words + boxes by Tesseract, for sheets whose text is drawn as lines"""
    import subprocess, tempfile
    z = dpi / 72
    pm = page.get_pixmap(matrix=fz.Matrix(z, z), clip=rect, colorspace=fz.csGRAY, annots=False)
    f = tempfile.mktemp(suffix='.png'); pm.save(f)
    try:
        out = subprocess.run([TESS, f, '-', '--psm', '6', 'tsv'], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120).stdout or ''
    except Exception:
        return []
    finally:
        try: os.remove(f)
        except OSError: pass
    ws = []
    for line in out.splitlines()[1:]:
        c = line.split('	')
        if len(c) == 12 and c[11].strip() and float(c[10]) > 30:
            x, y, w, h = (int(v) / z for v in c[6:10])
            ws.append((rect.x0 + x, rect.y0 + y, rect.x0 + x + w, rect.y0 + y + h, c[11].strip()))
    return ws

def area_words(page, rect, ocr=False, dpi=300):
    if not ocr:
        return [w[:5] for w in words_in(page, rect)]
    return _ocr_words(page, rect, dpi)

def evidence(mk, cp, r, A):
    """what text left and what text arrived inside the marked area (text layer, else OCR)"""
    rc = A.rect(r) & cp.rect
    a, b = area_words(mk.page, r), area_words(cp, rc)
    a = [w for w in a if not is_comment_word(w, mk)] if not mk.from_annots else a
    src = 'text'
    if len(a) + len(b) < max(2, r.width * r.height / 3000):      # text drawn as lines: read it by OCR
        a, b, src = area_words(mk.page, r, True), area_words(cp, rc, True), 'ocr'
    key = lambda t: re.sub(r'[^A-Z0-9.%/-]', '', t.upper())
    ja, jb = ''.join(key(w[4]) for w in a), ''.join(key(w[4]) for w in b)
    A_, B_ = Counter(key(w[4]) for w in a), Counter(key(w[4]) for w in b)
    # a word only counts as gone/new if it is not inside the other side's text (OCR splits/merges words)
    gone = sorted(t for t in (A_ - B_).elements() if len(t) >= 3 and t not in jb)
    new = sorted(t for t in (B_ - A_).elements() if len(t) >= 3 and t not in ja)
    if src == 'ocr' and (gone or new):                          # OCR misreads: keep only what a 2nd read at another size agrees on
        a2, b2 = area_words(mk.page, r, True, 420), area_words(cp, rc, True, 420)
        ja2, jb2 = ''.join(key(w[4]) for w in a2), ''.join(key(w[4]) for w in b2)
        gone = [t for t in gone if t in ja2 and t not in jb2]
        new = [t for t in new if t in jb2 and t not in ja2]
    return dict(src=src, before=' '.join(w[4] for w in a)[:400], after=' '.join(w[4] for w in b)[:400],
                removed=gone[:40], added=new[:40])

# ----------------------------------------------------------------------------- linework: compare the drawing's own vectors
_seg_cache = {}
def _segments(page):
    """every drawn segment on the page as (x0, y0, x1, y1, kind): exact CAD linework, letters included.
    Red/magenta reviewer ink is skipped (flattened redlines are not drawing content)."""
    k = _key(page)
    if k not in _seg_cache:
        segs = []
        for d in page.get_drawings():
            col = d.get('color') or d.get('fill') or (0, 0, 0)
            if len(col) == 3 and col[0] > .6 and col[1] < .35 and col[2] < .45: continue   # red pen
            white = d.get('fill') is not None and min(d['fill']) > .95 and d.get('type') == 'f'
            sat = len(col) == 3 and max(col) - min(col) > .35          # coloured ink (flattened reviewer marks are coloured)
            for it in d['items']:
                if it[0] == 'l': pts = [it[1], it[2]]
                elif it[0] == 'c': pts = [it[1], it[4]]
                elif it[0] == 're': r_ = it[1]; pts = [r_.tl, r_.br]
                elif it[0] == 'qu': q = it[1]; pts = [q.ul, q.lr]
                else: continue
                segs.append((pts[0].x, pts[0].y, pts[1].x, pts[1].y, 'w' if white else ('S' if sat else '') + it[0]))
        try:                                                   # text glyphs: font + glyph id + position, exact even when the text layer is garbage
            for sp in page.get_texttrace():
                col = sp.get('color') or (0, 0, 0)
                if len(col) == 3 and col[0] > .6 and col[1] < .35 and col[2] < .45: continue
                f = f"g{sp.get('font', '')}{round(sp.get('size', 0), 1)}"
                for c in sp['chars']:
                    if c[0] == 32: continue
                    o = c[2]; segs.append((o[0], o[1], o[0] + 0.01, o[1] + c[1] * 1e-4, f + ':' + str(c[1])))
        except Exception:
            pass
        _seg_cache[k] = segs
    return _seg_cache[k]

_img_cache = {}
def has_image(page, rect):
    k = _key(page)
    if k not in _img_cache:
        try: _img_cache[k] = [fz.Rect(i['bbox']) for i in page.get_image_info()]
        except Exception: _img_cache[k] = []
    return any(rect.intersects(b) and b.width * b.height < page.rect.width * page.rect.height * .9 for b in _img_cache[k])

def linework(mp, cp, r, A, tol=.6, drawn_marks=False):
    """unmatched linework inside the marked area, both ways. Returns dict(n_old, n_new, gone, new, shift)
    or None when the area has (almost) no vectors. shift = (dx, dy) if everything unmatched just moved."""
    def inside(segs, rect):
        return [s for s in segs if rect.contains(fz.Point((s[0] + s[2]) / 2, (s[1] + s[3]) / 2))]
    def key(s, dx=0, dy=0):
        a, b = (round((s[0] + dx) / tol), round((s[1] + dy) / tol)), (round((s[2] + dx) / tol), round((s[3] + dy) / tol))
        return (min(a, b), max(a, b), s[4])
    def to_old(s):                                             # revised coords -> markup coords
        return ((s[0] - A.tx) / A.s, (s[1] - A.ty) / A.s, (s[2] - A.tx) / A.s, (s[3] - A.ty) / A.s, s[4])
    keep = (lambda s: not s[4].startswith('S')) if drawn_marks else (lambda s: True)   # drawn-in markups: skip coloured ink
    old = [s for s in inside(_segments(mp), r) if keep(s)]
    new = [to_old(s) for s in inside(_segments(cp), A.rect(r + (-1, -1, 1, 1)) & cp.rect) if keep(s)]
    new = [s for s in new if r.contains(fz.Point((s[0] + s[2]) / 2, (s[1] + s[3]) / 2))]
    if len(old) + len(new) < 8: return None
    def unmatched(a, b, dx=0, dy=0):
        pool = Counter()
        for s in b:
            for ex in (0, -1, 1):
                for ey in (0, -1, 1):
                    pass
            pool[key(s)] += 1
        out = []
        for s in a:
            hit = None
            for ox in (0, -tol / 2, tol / 2):                  # tolerate rounding at cell borders
                for oy in (0, -tol / 2, tol / 2):
                    k_ = key(s, dx + ox, dy + oy)
                    if pool[k_] > 0: hit = k_; break
                if hit: break
            if hit: pool[hit] -= 1
            else: out.append(s)
        return out
    gone, added = unmatched(old, new), unmatched(new, old)
    shift = None
    if gone and added:                                         # did the unmatched part simply move?
        votes = Counter((round(b[0] - a[0]), round(b[1] - a[1])) for a in gone[:300] for b in added[:300]
                        if a[4] == b[4] and abs((a[2] - a[0]) - (b[2] - b[0])) < .3 and abs((a[3] - a[1]) - (b[3] - b[1])) < .3)
        if votes:
            (dx, dy), _ = votes.most_common(1)[0]
            if math.hypot(dx, dy) >= 4:
                left = unmatched(gone, [(s[0] - dx, s[1] - dy, s[2] - dx, s[3] - dy, s[4]) for s in added])
                if len(left) <= max(2, len(gone) // 20): shift = (dx, dy)
    if (gone or added) and not shift and _same_pixels(mp, cp, A, gone + added):
        gone, added = [], []                                   # stored differently (re-export / re-plot), drawn the same: no edit
    white = sum(1 for x in gone + added if x[4] == 'w')        # a white box drawn over the sheet = something covered up
    return dict(n_old=len(old), n_new=len(new), gone=len(gone), new=len(added), white=white, shift=shift)

def _same_pixels(mp, cp, A, segs, dpi=200):
    """do the unmatched vectors draw the same picture on both sheets? (pdf re-exports split/merge lines differently)"""
    try: import numpy as np
    except ImportError: return False
    x0 = min(min(s[0], s[2]) for s in segs) - 2; y0 = min(min(s[1], s[3]) for s in segs) - 2
    x1 = max(max(s[0], s[2]) for s in segs) + 2; y1 = max(max(s[1], s[3]) for s in segs) + 2
    box = fz.Rect(x0, y0, x1, y1) & mp.rect
    if box.is_empty: return False
    z = dpi / 72
    def ink(page, rect, scale=1):
        pm = page.get_pixmap(matrix=fz.Matrix(z / scale, z / scale), clip=rect, colorspace=fz.csGRAY, annots=False)
        return np.frombuffer(pm.samples, np.uint8).reshape(pm.h, pm.w) < 160
    a = ink(mp, box); b = ink(cp, A.rect(box) & cp.rect, A.s)
    h, w = min(a.shape[0], b.shape[0]), min(a.shape[1], b.shape[1]); a, b = a[:h, :w], b[:h, :w]
    def dil(m, n=2):
        o = m.copy()
        for _ in range(n):
            t = o.copy(); t[1:] |= o[:-1]; t[:-1] |= o[1:]; t[:, 1:] |= o[:, :-1]; t[:, :-1] |= o[:, 1:]; o = t
        return o
    diff = (a & ~dil(b)).sum() + (b & ~dil(a)).sum()
    return diff <= max(12, .002 * (a.sum() + b.sum()))


def moved_only(mp, cp, r, A, reach=120, dpi=72):
    """Is the marked content still there unchanged, just shifted (rows inserted/deleted above)?
    Returns the shift in pt or None. Needs numpy; without it the check is skipped."""
    try: import numpy as np
    except ImportError: return None
    z = dpi / 72
    def ink(page, rect, scale=1):
        pm = page.get_pixmap(matrix=fz.Matrix(z / scale, z / scale), clip=rect, colorspace=fz.csGRAY, annots=False)
        return (np.frombuffer(pm.samples, np.uint8).reshape(pm.h, pm.w) < 160).astype(float)
    def dil(m):
        o = m.copy(); o[1:] = np.maximum(o[1:], m[:-1]); o[:-1] = np.maximum(o[:-1], m[1:])
        t = o.copy(); o[:, 1:] = np.maximum(o[:, 1:], t[:, :-1]); o[:, :-1] = np.maximum(o[:, :-1], t[:, 1:]); return o
    def corr(big, k):                                          # sum of big*k for every placement of k inside big
        H, W_ = big.shape[0] + k.shape[0], big.shape[1] + k.shape[1]
        c = np.fft.irfft2(np.fft.rfft2(big, (H, W_)) * np.conj(np.fft.rfft2(k, (H, W_))), (H, W_))
        return c[:big.shape[0] - k.shape[0] + 1, :big.shape[1] - k.shape[1] + 1]
    def one(t):                                                # 'same' / 'moved' (+shift) / 'edited' / None (blank)
        a = ink(mp, t)
        if a.size == 0 or a.mean() < .01: return None
        W = A.rect(t + (-reach, -reach, reach, reach)) & cp.rect
        b = ink(cp, W, A.s)
        h, w = a.shape
        if b.shape[0] < h or b.shape[1] < w: return ('edited',)
        prec = corr(dil(b), a) / a.sum()                        # marked ink found in the revised spot
        rec = corr(b, dil(a)) / np.maximum(corr(b, np.ones_like(a)), 1)   # revised ink explained by the marked ink
        f = 2 * prec * rec / np.maximum(prec + rec, 1e-9)
        y, x = np.unravel_index(f.argmax(), f.shape)
        o = A.rect(t); oy, ox = (o.y0 - W.y0) * z / A.s, (o.x0 - W.x0) * z / A.s   # where "not moved" sits
        here = f[int(np.clip(round(oy), 0, f.shape[0] - 1)), int(np.clip(round(ox), 0, f.shape[1] - 1))]
        shift = math.hypot(y - oy, x - ox) / z
        if here >= .85: return ('same',)
        if f[y, x] >= .85 and shift >= 8 and here < .6: return ('moved', round(shift), (x - ox) / z * A.s, (y - oy) / z * A.s)
        return ('edited',)
    # big marks are checked in tiles: every tile must be unchanged or moved, none edited
    T = 160; nx, ny = max(1, math.ceil(r.width / T)), max(1, math.ceil(r.height / T))
    res = [one(fz.Rect(r.x0 + i * r.width / nx, r.y0 + j * r.height / ny, r.x0 + (i + 1) * r.width / nx, r.y0 + (j + 1) * r.height / ny))
           for i in range(nx) for j in range(ny)]
    res = [q for q in res if q]
    if not res or any(q[0] == 'edited' for q in res): return None
    mv = [q for q in res if q[0] == 'moved']
    return mv[0][1:] if mv else None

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
            note = match_comment(mk, r); why = ''; lw_done = False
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
                lw = linework(mp, cp, r, A, drawn_marks=not mk.from_annots) if not (struck_here and mk.from_annots) and '?' not in note else None
                if lw and has_image(mp, r): lw = None                    # pasted pictures are not vectors: fall back
                moving = re.search(r'\b(move|relocate|shift)', note, re.I)
                if lw and status in ('CHANGED', 'MISSED'):              # exact vector comparison decides when it can
                    lw_done = True
                    if lw['shift'] and not moving:
                        status, why = 'MISSED', f"The same linework is {round(math.hypot(*lw['shift']))} pt away: it moved (rows added or removed nearby), it was not edited."
                    elif lw['gone'] + lw['new'] == 0:
                        status, why = 'MISSED', 'The drawing in this area is identical, line for line.'
                    elif lw['white']:
                        status, why = 'CHANGED', 'A white box now covers part of this area (content blanked out).'
                    elif lw['gone'] + lw['new'] >= 2:
                        status, why = 'CHANGED', f"Linework changed: {lw['gone']} items removed, {lw['new']} added."
                    else:
                        lw_done = False
                if not lw_done and status == 'CHANGED' and not moving:
                    mv = moved_only(mp, cp, r, A); sh = mv[0] if mv else None
                    if sh: status, why = 'MISSED', f'The same content is {sh} pt away: it moved (rows added or removed nearby), it was not edited.'
            tag = f'p{i + 1}_{sn}_{k + 1}'.replace('/', '-')
            px, py = max(15, (220 - r.width) / 2), max(15, (150 - r.height) / 2)   # small marks: show some context
            clip = (r + (-px, -py, px, py)) & mp.rect                # crops must stay on the sheet
            if clip.is_empty: clip = fz.Rect(r)
            mp.get_pixmap(dpi=110, clip=clip).save(f'{out}/img/{tag}_markup.png')
            cp.get_pixmap(matrix=fz.Matrix(110 / 72 / A.s, 110 / 72 / A.s), clip=(A.rect(clip) & cp.rect) or cp.rect).save(f'{out}/img/{tag}_cand.png')
            ev = evidence(mk, cp, r, A) if status != 'REVIEW' else None
            if status == 'MISSED' and why.startswith('The same content') and ev and ev['removed'] and not lw_done:
                wide = (A.rect(r) + (mv[1], mv[2], mv[1], mv[2]) + (-4, -4, 4, 4)) & cp.rect   # are the words that left exactly where it moved to?
                near = ''.join(re.sub(r'[^A-Z0-9.%/-]', '', w[4].upper()) for w in area_words(cp, wide, ev['src'] == 'ocr'))
                if any(t not in near for t in ev['removed']): why = ''         # no: it was an edit, not a move
            if status == 'MISSED' and not why and not lw_done and ev and ev['removed'] and ev['added']:
                status = 'CHANGED'                                       # a value was swapped: tiny on the picture, real on the sheet
                why = f"text changed: {', '.join(ev['removed'][:4])} -> {', '.join(ev['added'][:4])}"
            nc, ncw = note_check(mk, cp, r, A, note) if status in ('CHANGED', 'PARTIAL', 'DONE') else ('', '')
            rows.append(dict(sheet=sn, n=k + 1, status=status, why=why, evidence=ev, text=txt, geom=geo, comment=note,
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
        w.writerow(['Sheet', 'Markup #', 'Reviewer comment', 'Tool result', 'Why', 'Note check (rules)', 'Note check why', 'Done as asked?', 'Verdict why', "Claude's view", 'Checked by', 'Date', 'Accepted (Y/N)', 'Notes'])
        for r in rows:
            w.writerow([r['sheet'], r['n'], r.get('comment', ''), r['status'], r.get('why', ''), r.get('note_check', ''), r.get('note_why', ''), r.get('verdict', ''), r.get('verdict_why', ''), r.get('claude_view', ''), '', '', '', ''])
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
            sheets[pg] = dict(img='data:image/png;base64,' + base64.b64encode(p.get_pixmap(matrix=fz.Matrix(z, z), annots=False).tobytes('png')).decode(),
                              w=p.rect.width, h=p.rect.height)
    except Exception:
        pass
    items = [dict(id=i, sheet=str(r['sheet']), n=r['n'], status=r['status'], comment=str(r.get('comment', '')),
                  why=r.get('why', ''), note=r.get('note_check', ''), note_why=r.get('note_why', ''),
                  claude=r.get('claude_view', ''), verdict=r.get('verdict', ''), verdict_why=r.get('verdict_why', ''), rect=r.get('rect'), page=r.get('page'),
                  text=r.get('text'), geom=r.get('geom'),
                  a=b64(f'{out}/img/{r["tag"]}_markup.png') if r.get('tag') else '',
                  b=b64(f'{out}/img/{r["tag"]}_cand.png') if r.get('tag') else '') for i, r in enumerate(rows)]
    data = json.dumps(dict(markup=os.path.basename(mk), revised=os.path.basename(cand), items=items,
                           sheets={str(k): v for k, v in sheets.items()})).replace('</', '<\\/')
    tpl = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'dashboard.html'), encoding='utf-8').read()
    open(out + '/dashboard.html', 'w', encoding='utf-8').write(tpl.replace('/*DATA*/null', data))

# ----------------------------------------------------------------------------- verdict: was it done EXACTLY as asked?
VERDICTS = ['DONE AS ASKED', 'NOT AS ASKED', 'PARTLY', "CAN'T TELL"]
VERIFY_PROMPT = """You are a drawing checker doing a redline back-check.
A reviewer marked an area of the OLD sheet with a comment. The drafter issued a REVISED sheet.
Image 1 = the marked-up OLD sheet (the reviewer's box is red). Image 2 = the same area on the REVISED sheet.
Reviewer comment: {comment}
Tool measurements: {status}. {why}
Words in the area before: {before}
Words in the area after: {after}
Words gone: {removed}
Words new: {added}
(Word lists come from the PDF text or OCR; OCR can misread characters - trust the images over the lists.)

Decide whether the revised sheet does EXACTLY what the comment asks, in that area:
- DONE AS ASKED: the requested change is visibly there and nothing contradicts it (right value, right text, right thing removed/added).
- NOT AS ASKED: the area was not changed, or was changed but differently from what was asked (wrong value, wrong text, wrong thing).
- PARTLY: some of the request is done, some is not.
- CAN'T TELL: the comment is too vague to check against the images (e.g. "updated grading" with no target), or the images cannot show it.
Content that only shifted position (rows added/removed nearby) is not an edit.
Judge ONLY the thing the comment names. Other red boxes in the picture are other markups: ignore them and any changes inside them.
First write read_before / read_after: the text and values you read yourself in the marked area of each image (you are the OCR; the word lists above are only a hint).
Reason: one plain sentence a drafter understands, naming the values/text you compared."""

def _judge_api(client, model, schema, imgs, text):
    import anthropic, base64
    img = lambda f: {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                  "data": base64.standard_b64encode(open(f, 'rb').read()).decode()}}
    try:
        resp = client.messages.create(
            model=model, max_tokens=2000, output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": [img(imgs[0]), img(imgs[1]), {"type": "text", "text": text}]}])
    except anthropic.APIError as e:
        print('  API error:', e); return None
    if resp.stop_reason != 'end_turn': return None
    return json.loads(next(b.text for b in resp.content if b.type == 'text'))

def _judge_cli(schema, imgs, text, model=None):
    """no API key: use the Claude Code CLI the user is already signed in to (stripped-down, Read tool only)"""
    import subprocess, shutil
    exe = shutil.which('claude')
    if not exe: return None
    if exe.lower().endswith(('.cmd', '.bat')):                   # npm wrapper goes through cmd.exe, which mangles quotes: call the real exe
        real = os.path.join(os.path.dirname(exe), 'node_modules', '@anthropic-ai', 'claude-code', 'bin', 'claude.exe')
        if os.path.exists(real): exe = real
    d = os.path.dirname(os.path.abspath(imgs[0]))
    prompt = (f'Read the two images {os.path.basename(imgs[0])} (image 1) and {os.path.basename(imgs[1])} (image 2) '
              f'in the current folder, then answer. ' + text)
    cmd = [exe, '-p', '--tools', 'Read', '--allowedTools', 'Read', '--setting-sources', '', '--strict-mcp-config',
           '--no-session-persistence', '--system-prompt', 'You check drawing redlines for a drafting office. Be exact about values and text.',
           '--output-format', 'json', '--json-schema', json.dumps(schema)] + (['--model', model] if model else [])
    try:
        out = subprocess.run(cmd, cwd=d, input=prompt, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=600).stdout
        return json.loads(out).get('structured_output')
    except Exception as e:
        print('  claude CLI failed:', e); return None

def verify(out, model=None):
    """a verdict for every checked markup: done EXACTLY as asked? writes verdict + verdict_why into result.json.
    Uses the Anthropic API when a key / `ant auth login` is set up, else the signed-in Claude Code CLI."""
    client = None
    try:
        import anthropic
        client = anthropic.Anthropic(); client.models.list(limit=1)          # are there credentials?
    except Exception:
        client = None
    print('verdicts via', 'Anthropic API' if client else 'Claude Code CLI')
    rows = json.load(open(out + '/result.json'))
    schema = {"type": "object", "additionalProperties": False, "required": ["read_before", "read_after", "verdict", "reason"],
              "properties": {"read_before": {"type": "string"}, "read_after": {"type": "string"},
                             "verdict": {"type": "string", "enum": VERDICTS}, "reason": {"type": "string"}}}
    for r in rows:
        if not r.get('tag') or r['status'] == 'REVIEW' or r.get('verdict'): continue      # already judged: keep
        if r['status'] == 'NO EDIT FOUND' and not r.get('why'):
            r['verdict'], r['verdict_why'] = 'NOT AS ASKED', 'Nothing changed in the marked area.'; continue
        ev = r.get('evidence') or {}
        text = VERIFY_PROMPT.format(comment=r.get('comment', ''), status=r['status'], why=r.get('why', ''),
                                    before=ev.get('before', '-'), after=ev.get('after', '-'),
                                    removed=', '.join(ev.get('removed', [])) or '-', added=', '.join(ev.get('added', [])) or '-')
        imgs = [f'{out}/img/{r["tag"]}_markup.png', f'{out}/img/{r["tag"]}_cand.png']
        v = _judge_api(client, model or 'claude-opus-5-5', schema, imgs, text) if client else _judge_cli(schema, imgs, text, model)
        if not v: print(r['tag'], 'no verdict'); continue
        r['verdict'], r['verdict_why'] = v['verdict'], v['reason']
        r['claude_read'] = dict(before=v.get('read_before', ''), after=v.get('read_after', ''))   # Claude's reading replaces OCR
        json.dump(rows, open(out + '/result.json', 'w'), indent=1, default=str)      # save as we go
        print(r['tag'], v['verdict'], '-', v['reason'].encode('ascii', 'replace').decode())
    json.dump(rows, open(out + '/result.json', 'w'), indent=1, default=str)

MODE = 'instructions'
if __name__ == '__main__':
    a = sys.argv[1:]
    if '--as-revised' in a:      # markups drawn on a copy that already shows the new design (e.g. Seattle)
        a.remove('--as-revised'); MODE = 'as-revised'
    if a and a[0] == '--verify':  # Claude judges each markup: done exactly as asked? (needs `pip install anthropic` + a key)
        verify(a[1]); a = ['--relog', a[1]]
    if a and a[0] == '--relog':  # rebuild report + log after Claude's views were written into result.json
        o = a[1]; rows = json.load(open(o + '/result.json')); m = json.load(open(o + '/run.json'))
        write_log(rows, o, m['markup'], m['revised']); write_html(rows, o, m['markup'], m['revised'])
        print('relogged', len(rows))
    else:
        main(*a[:3])
