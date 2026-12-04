"""Note-check test set (built from the real Bluebeam University markups).
markup: real Revu comments + 2 text instructions added by us.
good:   a drafter who did every instruction right.  bad: one who edited each area, but wrongly."""
import pymupdf as fz
B = 'data/bluebeam-uni/ExerciseFiles_RevuFoundations/'
mk = fz.open(B + 'Day2__Revu Essentials/05__MarkupsList/ChicagoOffice__MarkupsList.pdf')
p = mk[0]
for rect, note in ((fz.Rect(1172, 698, 1259, 724), 'change to "TRAINING"'), (fz.Rect(1020, 1096, 1065, 1121), 'remove "COPY"')):
    a = p.add_polygon_annot([rect.tl, rect.tr, rect.br, rect.bl, rect.tl])
    a.set_colors(stroke=(1, 0, 0)); a.set_info(content=note, title='Architect'); a.update()
mk.save('tests/notes-markup.pdf')

def build(good, name):
    d = fz.open(B + 'Day1__Revu Essentials/03__MarkupTools/ChicagoOffice.pdf'); q = d[0]
    q.add_redact_annot(fz.Rect(1180, 705, 1251, 717)); q.apply_redactions(images=0)
    q.insert_text((1182, 715), 'TRAINING' if good else 'TRAIN ROOM', fontsize=9)
    if good:
        q.add_redact_annot(fz.Rect(1028, 1103, 1057, 1114)); q.apply_redactions(images=0)   # COPY removed
        q.draw_rect(fz.Rect(640, 1290, 780, 1450), color=None, fill=(1, 1, 1))           # walls removed
        q.draw_circle((400, 985), 40, width=.8); q.draw_line((400, 985), (440, 985), width=2)  # door added
    else:
        q.draw_line((1030, 1100), (1060, 1100), width=1)                                  # touched, COPY left
        for k in range(5): q.draw_line((650, 1300 + 30 * k), (770, 1300 + 30 * k), width=1)  # walls ADDED
        q.draw_line((390, 960), (390, 1010), width=2)                                     # a line, no door
    d.save(f'tests/notes-{name}.pdf')
build(True, 'good'); build(False, 'bad')
print('built')
