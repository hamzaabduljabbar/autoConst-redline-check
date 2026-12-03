"""Build SYNTHETIC test files from Seattle's real redlines (for testing code paths, not accuracy claims).
1. annot-markup.pdf : the clean revised sheets + Seattle's real changes written as PDF comments
                      (red cloud polygon, FreeText comment, StrikeOut on struck words) - like Bluebeam output.
2. revised-shifted.pdf : the revised sheets re-plotted on 11x17 at 1.3x scale with an offset (tests auto-align).
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pymupdf as fz
import check as K

D = 'data/seattle/'
mk_src = fz.open(D + '2023-Redline-Markups-of-Revised-Standard-Plans.pdf')
out = fz.open(D + '2023-Revised-Standard-Plans.pdf')          # clean drawings, annotate on top
idx = {K.sheet_no(p): i for i, p in enumerate(out)}
n = 0
for mp in mk_src:
    sn = K.sheet_no(mp)
    if sn not in idx: continue
    page = out[idx[sn]]
    mk = K.read_markup(mp)
    for r, _ in mk.regions:
        r = r + (-3, -3, 3, 3)
        pts = [r.tl, r.tr, r.br, r.bl, r.tl]
        a = page.add_polygon_annot(pts)
        a.set_colors(stroke=(1, 0, 0)); a.set_border(width=1)
        near = min(mk.comments, key=lambda c: abs(c[0].y0 - r.y0) + abs(c[0].x0 - r.x0), default=None)
        a.set_info(content=near[1] if near else 'revise'); a.update(); n += 1
    mk.comments = [(cr, t) for cr, t in mk.comments if t[:1].islower() or t[:1] in '"(']
    for cr, txt in mk.comments:
        f = page.add_freetext_annot(cr + (0, 0, 40, 4), txt, fontsize=6, text_color=(1, 0, 0))
        f.update()
    for w in mk.struck:
        s = page.add_strikeout_annot(fz.Rect(w[:4])); s.set_colors(stroke=(1, 0, 0)); s.update()
out.save('tests/annot-markup.pdf')
print('regions written as PDF comments:', n)

src = fz.open(D + '2023-Revised-Standard-Plans.pdf')
big = fz.open()
for i in range(len(src)):
    p = big.new_page(width=792, height=1224)                    # 11x17 portrait
    w, h = src[i].rect.width * 1.3, src[i].rect.height * 1.3
    p.show_pdf_page(fz.Rect(17, 31, 17 + w, 31 + h), src, i)
big.save('tests/revised-shifted.pdf')
print('re-plotted sheets:', len(big))
