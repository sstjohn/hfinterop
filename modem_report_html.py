# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Draw a modem report as one self-contained HTML page with inline SVG charts.

Charts arrive as plain data from modem_report.py; every chart gets a table view."""
from html import escape
import math

# Categorical slots, light and dark, in an order that passes the colour-vision
# separation checks in both modes. Text never wears these.
SERIES = (('#257de0', '#338ced'), ('#d9561a', '#e76624'), ('#009a7b', '#00a888'),
          ('#f2a600', '#d28e05'), ('#ee7fac', '#e24d8b'), ('#008a17', '#0aac23'),
          ('#6a4ce2', '#9887ef'), ('#ec4647', '#eb6263'))
SEQUENTIAL = ('#cce3fd', '#9dc8f7', '#6aabf1', '#338ced', '#2370cd', '#1757ac')

W = WIDE = 880
H = 320
LEFT, RIGHT, TOP, BOTTOM = 76, 150, 16, 44
GUTTER = 240

CSS = """
:root{color-scheme:light;--page:#f9f9f9;--surface:#fff;--ink:#191919;--ink2:#666;--grid:#e7e7e7;--axis:#c2c2c2;
--ring:rgba(11,11,11,.10);--good:#0aac23;--warning:#fbb315;--serious:#f18a59;--critical:#dc3c3d;--none:#efefef;SERIES_LIGHT}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--page:#0b0b0b;--surface:#191919;--ink:#efefef;--ink2:#9c9c9c;
--grid:#303030;--axis:#474747;--ring:rgba(255,255,255,.10);--none:#383838;SERIES_DARK}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:980px;margin:0 auto;padding:32px 24px 64px}
h1{font-size:26px;font-weight:600;margin:0 0 4px}h2{font-size:19px;font-weight:600;margin:40px 0 4px}
h3{font-size:15px;font-weight:600;margin:24px 0 4px}
p,li{max-width:72ch}.muted{color:var(--ink2)}
code{font:12px ui-monospace,SFMono-Regular,Menlo,monospace;overflow-wrap:anywhere}
figure,.card{background:var(--surface);border:1px solid var(--ring);border-radius:8px;padding:16px 20px;margin:12px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(380px,1fr));gap:0 12px}
figure figcaption{font-weight:600}figure .sub{color:var(--ink2);font-size:13px}
.tiles{display:flex;flex-wrap:wrap;gap:12px;margin:20px 0}
.tile{background:var(--surface);border:1px solid var(--ring);border-radius:8px;padding:12px 16px;min-width:132px}
.tile .v{font-size:28px;font-weight:600}.tile .l{color:var(--ink2);font-size:13px}
table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}
th,td{text-align:left;padding:4px 8px;border-bottom:1px solid var(--grid);vertical-align:top}
th{color:var(--ink2);font-weight:600}td.n{text-align:right;font-variant-numeric:tabular-nums}
.st{white-space:nowrap}.st::before{content:"";display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;background:var(--axis)}
.st-passed::before{background:var(--good)}.st-did-not-pass::before{background:var(--critical)}
.st-inconclusive::before{background:var(--warning)}.st-complete::before{background:var(--good)}
.st-failed::before,.st-incomplete::before,.st-unreadable::before{background:var(--serious)}
details{margin-top:8px}summary{cursor:pointer;color:var(--ink2);font-size:13px}
svg{display:block;width:100%;height:auto;overflow:visible}
svg text{fill:var(--ink2);font:11px system-ui,-apple-system,"Segoe UI",sans-serif;font-variant-numeric:tabular-nums}
svg .grid{stroke:var(--grid);stroke-width:1}svg .axis{stroke:var(--axis);stroke-width:1}
svg .line{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
svg .band{stroke:none;opacity:.12}svg .dot{stroke:var(--surface);stroke-width:2}
svg .limit{fill:none;stroke:var(--ink2);stroke-width:1.5;stroke-dasharray:6 4}
svg .xh{stroke:var(--axis);visibility:hidden}svg .hit{fill:transparent}svg [tabindex]{outline:none}
svg g.col:hover .xh,svg g.col:focus .xh{visibility:visible}
svg .cell:hover,svg .cell:focus,svg .bar:hover,svg .bar:focus{opacity:.8}
svg .cell-text{fill:var(--ink);font-size:12px}svg .cell-text.inv{fill:#fff}svg .cell-text.dark{fill:#0b0b0b}
.legend{display:flex;flex-wrap:wrap;gap:4px 16px;font-size:13px;color:var(--ink2);margin:6px 0}
.legend i{display:inline-block;width:14px;height:2px;vertical-align:middle;margin-right:6px}
.legend i.dash{border-top:1.5px dashed var(--ink2);height:0}
.legend i.region{height:10px;background:var(--ink);opacity:.12}
svg .region{fill:var(--ink);opacity:.07}svg .tick{stroke:var(--ink);stroke-width:2}
#tip{position:fixed;pointer-events:none;background:var(--surface);color:var(--ink);border:1px solid var(--ring);
border-radius:6px;padding:6px 10px;font-size:12px;box-shadow:0 2px 8px rgba(0,0,0,.12);max-width:340px;z-index:9}
#tip b{display:block;font-size:13px}
@media print{:root{color-scheme:light;--page:#fff;--surface:#fff;--ink:#191919;--ink2:#666;--grid:#e7e7e7;--axis:#c2c2c2;--none:#efefef;SERIES_LIGHT}
main{max-width:none;padding:0}figure,.card{break-inside:avoid;border-color:#ccc}#tip{display:none}
details::details-content{content-visibility:visible;display:block}}
"""

JS = """
const tip=document.getElementById('tip');
function show(el,x,y){tip.replaceChildren();el.dataset.tip.split('\\n').forEach((t,i)=>{const n=document.createElement(i?'div':'b');n.textContent=t;tip.append(n)});
tip.hidden=false;const r=tip.getBoundingClientRect();tip.style.left=Math.max(8,Math.min(x+14,innerWidth-r.width-8))+'px';tip.style.top=Math.max(8,y-r.height-10)+'px'}
document.addEventListener('pointermove',e=>{const el=e.target.closest('[data-tip]');el?show(el,e.clientX,e.clientY):tip.hidden=true});
document.addEventListener('focusin',e=>{const el=e.target.closest('[data-tip]');if(el){const r=el.getBoundingClientRect();show(el,r.left+r.width/2,r.top)}});
document.addEventListener('focusout',()=>tip.hidden=true);
addEventListener('beforeprint',()=>document.querySelectorAll('details').forEach(d=>d.open=true));
"""


def page(title, body):
    light = ''.join(f'--s{i}:{a};' for i, (a, _) in enumerate(SERIES))
    dark = ''.join(f'--s{i}:{b};' for i, (_, b) in enumerate(SERIES))
    css = CSS.replace('SERIES_LIGHT', light).replace('SERIES_DARK', dark)
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{escape(title)}</title><style>{css}</style></head>'
            f'<body><main>{body}</main><div id="tip" hidden></div><script>{JS}</script></body></html>\n')


def fmt(value, digits=3):
    if value is None:
        return '-'
    if isinstance(value, bool):
        return 'yes' if value else 'no'
    if isinstance(value, int):
        return f'{value:,}'
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        if value == int(value) and abs(value) < 1e6:
            return f'{int(value):,}'
        return f'{value:,.{digits}g}' if abs(value) < 10 ** digits else f'{value:,.0f}'
    return str(value)


def status(text):
    return {'status': text}


def table(head, rows):
    """Rows hold plain values or status(text) cells."""
    cells = ''.join(f'<th>{escape(h)}</th>' for h in head)
    body = []
    for row in rows:
        out = []
        for value in row:
            if isinstance(value, dict):
                state = value['status']
                out.append(f'<td><span class="st st-{escape(state.replace(" ", "-"))}">{escape(state)}</span></td>')
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                out.append(f'<td class="n">{escape(fmt(value))}</td>')
            else:
                out.append(f'<td>{escape(fmt(value))}</td>')
        body.append('<tr>' + ''.join(out) + '</tr>')
    return f'<table><thead><tr>{cells}</tr></thead><tbody>{"".join(body)}</tbody></table>'


def ticks(lo, hi, count=5):
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / count
    step = 10 ** math.floor(math.log10(raw))
    step *= next(m for m in (1, 2, 2.5, 5, 10) if m * step >= raw)
    value = math.floor(lo / step) * step
    values = []
    while value < hi + step * 1e-9:
        values.append(round(value, 10))
        value += step
    if values[-1] < hi - step * 1e-9:
        values.append(round(values[-1] + step, 10))
    return values


def chart(spec):
    """A <figure> with the chart's SVG, legend and table view."""
    draw = {'lines': lines, 'bars': bars, 'matrix': matrix, 'spread': spread, 'timeline': timeline}[spec['kind']]
    picture, key, view = draw(spec)
    sub = f'<div class="sub">{escape(spec["caption"])}</div>' if spec.get('caption') else ''
    return (f'<figure><figcaption>{escape(spec["title"])}</figcaption>{sub}{key}{picture}'
            f'<details><summary>Table</summary>{view}</details></figure>')


def svg(parts, height, label, width=W):
    return (f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{escape(label)}">'
            + ''.join(parts) + '</svg>')


def legend(entries):
    if len(entries) < 2:
        return ''
    items = ''.join(f'<span><i class="{slot}"></i>{escape(name)}</span>' if slot in ('dash', 'region')
                    else f'<span><i style="background:var(--s{slot})"></i>{escape(name)}</span>' for name, slot in entries)
    return f'<div class="legend">{items}</div>'


def path(points, sx, sy):
    return ' '.join(f'{"M" if i == 0 else "L"}{sx(x):.1f},{sy(y):.1f}' for i, (x, y) in enumerate(points))


def lines(spec):
    """Series of (x, y) with optional interval band; dashed limits share the one y axis.

    A log y axis spans whole decades and gives zero its own labelled floor a decade below the lowest positive value,
    drawn with a hollow marker. Categorical x ticks carry a short label and a full text for the readout and table."""
    series, limits = spec['series'], spec.get('limits', ())
    regions, marks = spec.get('regions', ()), spec.get('marks', ())
    W, RIGHT = (440, 24) if spec.get('small') else (WIDE, 150)
    points = [p for s in series for p in s['points']] + [p for l in limits for p in l['points']]
    xs = [p['x'] for p in points] + [m['x'] for m in marks] + [x for r in regions for x in (r['lo'], r['hi'])]
    ys = [v for p in points for v in (p['y'], p.get('lo'), p.get('hi')) if v is not None]
    if spec['y'].get('log'):
        positive = [math.log10(v) for v in ys if v > 0] or [0]
        low = math.floor(min(positive))
        yticks = list(range(low - 1, max(math.ceil(max(positive)), low + 1) + 1))
        ty, label = (lambda y: math.log10(y) if y > 0 else low - 1), (lambda v: '0' if v == low - 1 else f'1e{v}')
    else:
        yticks = ticks(spec['y'].get('min', min(ys, default=0)), spec['y'].get('max', max(ys, default=1)))
        ty, label = (lambda y: y), fmt
    y0, y1 = yticks[0], yticks[-1]
    x0, x1 = min(xs, default=0), max(xs, default=1)
    categories = {t['x']: t for t in spec['x'].get('ticks', ())}
    if categories:
        x0, x1 = x0 - .5, x1 + .5
    elif x1 <= x0:
        x0, x1 = x0 - 1, x1 + 1
    xtext = (lambda x: categories[x]['text']) if categories else (lambda x: x)
    sx = lambda x: LEFT + (x - x0) / (x1 - x0) * (W - LEFT - RIGHT)
    sy = lambda y: H - BOTTOM - (min(max(ty(y), y0), y1) - y0) / (y1 - y0) * (H - TOP - BOTTOM)
    grid = lambda v: H - BOTTOM - (v - y0) / (y1 - y0) * (H - TOP - BOTTOM)
    parts = [f'<line class="grid" x1="{LEFT}" x2="{W - RIGHT}" y1="{grid(v):.1f}" y2="{grid(v):.1f}"/>'
             f'<text x="{LEFT - 6}" y="{grid(v) + 4:.1f}" text-anchor="end">{label(v)}</text>' for v in yticks]
    if categories:
        parts += [f'<text x="{sx(x):.1f}" y="{H - BOTTOM + 12}" text-anchor="middle">'
                  + ''.join(f'<tspan x="{sx(x):.1f}" dy="{10 * (i > 0)}">{escape(line)}</tspan>'
                            for i, line in enumerate(t['label'].split('\n'))) + '</text>' for x, t in categories.items()]
    else:
        parts += [f'<text x="{sx(v):.1f}" y="{H - BOTTOM + 16}" text-anchor="middle">{fmt(v)}</text>'
                  for v in ticks(x0, x1, 6) if x0 <= v <= x1]
    parts += [f'<line class="axis" x1="{LEFT}" x2="{W - RIGHT}" y1="{H - BOTTOM}" y2="{H - BOTTOM}"/>',
              f'<text x="{(LEFT + W - RIGHT) / 2}" y="{H - 6}" text-anchor="middle">{escape(spec["x"]["label"])}</text>',
              f'<text transform="translate(14 {(TOP + H - BOTTOM) / 2}) rotate(-90)" text-anchor="middle">{escape(spec["y"]["label"])}</text>']
    clamp = lambda x: min(max(x, x0), x1)
    parts += [f'<rect class="region" x="{sx(clamp(r["lo"])):.1f}" y="{TOP}" '
              f'width="{sx(clamp(r["hi"])) - sx(clamp(r["lo"])):.1f}" height="{H - TOP - BOTTOM}"/>' for r in regions]
    parts += [f'<line class="limit" x1="{sx(m["x"]):.1f}" x2="{sx(m["x"]):.1f}" y1="{TOP}" y2="{H - BOTTOM}"/>' for m in marks]
    for limit in limits:
        pts = [(p['x'], p['y']) for p in limit['points']]
        # A lone limit point, or any where points are not joined, is a short level mark at its x.
        marked = len(pts) == 1 or not spec.get('join', True)
        parts += ([f'<line class="limit" x1="{sx(x) - 16:.1f}" x2="{sx(x) + 16:.1f}" y1="{sy(y):.1f}" y2="{sy(y):.1f}"/>'
                   for x, y in pts] if marked else [f'<path class="limit" d="{path(pts, sx, sy)}"/>'])
        parts.append(f'<text x="{sx(pts[-1][0]) + (20 if marked else 6):.1f}" y="{sy(pts[-1][1]) + 4:.1f}">'
                     f'{escape(limit["name"])}</text>')
    for s in series:
        slot = s['slot']
        pts = [p for p in s['points'] if p['y'] is not None]
        banded = [p for p in pts if p.get('lo') is not None and p.get('hi') is not None]
        # Unjoined points are separate conditions, so each carries its own interval.
        joined = spec.get('join', True)
        dx = 0 if joined else (slot - (len(series) - 1) / 2) * 6
        if joined and len(banded) > 1:
            upper = ' '.join(f'{sx(p["x"]):.1f},{sy(p["hi"]):.1f}' for p in banded)
            lower = ' '.join(f'{sx(p["x"]):.1f},{sy(p["lo"]):.1f}' for p in reversed(banded))
            parts.append(f'<polygon class="band" fill="var(--s{slot})" points="{upper} {lower}"/>')
        else:
            parts += [f'<line stroke="var(--s{slot})" stroke-width="1.5" x1="{sx(p["x"]) + dx:.1f}" x2="{sx(p["x"]) + dx:.1f}" '
                      f'y1="{sy(p["lo"]):.1f}" y2="{sy(p["hi"]):.1f}"/>' for p in banded]
        if joined and len(pts) > 1:
            parts.append(f'<path class="line" stroke="var(--s{slot})" d="{path([(p["x"], p["y"]) for p in pts], sx, sy)}"/>')
        if len(pts) <= 12:
            parts += [f'<circle class="dot" r="4" fill="var(--s{slot})" cx="{sx(p["x"]) + dx:.1f}" cy="{sy(p["y"]):.1f}"/>'
                      if p['y'] or not spec['y'].get('log') else
                      f'<circle class="zero" r="3.5" fill="var(--surface)" stroke="var(--s{slot})" stroke-width="2" '
                      f'cx="{sx(p["x"]) + dx:.1f}" cy="{sy(p["y"]):.1f}"/>' for p in pts]
    # Name each line at its end only where every end stands clear; otherwise the legend carries identity.
    ends = [(sx(p[-1]['x']), sy(p[-1]['y']), s['name']) for s in series
            if (p := [q for q in s['points'] if q['y'] is not None])]
    if not spec.get('small') and spec.get('join', True) and len(ends) <= 4 and all(abs(a[1] - b[1]) >= 14 or abs(a[0] - b[0]) >= 80
                              for i, a in enumerate(ends) for b in ends[i + 1:]):
        parts += [f'<text x="{x + 8:.1f}" y="{y + 4:.1f}">{escape(name)}</text>' for x, y, name in ends]
    unit = spec['y'].get('unit', '')
    columns = sorted({p['x'] for s in series for p in s['points']})
    if len(columns) <= 120:
        for i, x in enumerate(columns):
            left = (x + columns[i - 1]) / 2 if i else x0
            right = (x + columns[i + 1]) / 2 if i + 1 < len(columns) else x1
            readout = [f'{spec["x"]["label"]} {fmt(xtext(x))}']
            for s in series:
                for p in s['points']:
                    if p['x'] == x:
                        band = f' [{fmt(p["lo"])}, {fmt(p["hi"])}]' if p.get('lo') is not None else ''
                        readout.append(f'{fmt(p["y"])}{unit}{band}  {s["name"]}')
            readout += [f'{fmt(p["y"])}{unit}  {l["name"]}' for l in limits for p in l['points'] if p['x'] == x]
            parts.append(f'<g class="col" tabindex="0" data-tip="{escape(chr(10).join(readout))}">'
                         f'<line class="xh" x1="{sx(x):.1f}" x2="{sx(x):.1f}" y1="{TOP}" y2="{H - BOTTOM}"/>'
                         f'<rect class="hit" x="{sx(left):.1f}" y="{TOP}" width="{max(sx(right) - sx(left), 4):.1f}" '
                         f'height="{H - TOP - BOTTOM}"/></g>')
    entries = ([(s['name'], s['slot']) for s in series] + [(l['name'], 'dash') for l in [*limits, *marks]]
               + [(r['name'], 'region') for r in regions])
    head = ['series', spec['x']['label'], spec['y']['label'], *spec.get('band', ('interval low', 'interval high'))]
    rows = [[s['name'], xtext(p['x']), p['y'], p.get('lo'), p.get('hi')] for s in series for p in s['points']]
    rows += [[l['name'], xtext(p['x']), p['y'], None, None] for l in limits for p in l['points']]
    rows += [[f'{r["name"]} {end}', r[key], None, None, None] for r in regions for end, key in (('from', 'lo'), ('to', 'hi'))]
    rows += [[m['name'], m['x'], None, None, None] for m in marks]
    if len(rows) > 400:
        rows = rows[:400] + [['first 400 rows; report.json has every row', None, None, None, None]]
    return svg(parts, H, spec['title'], W), legend(entries), table(head, rows)


def horizontal(count, top, xlabel):
    """Frame for rows of horizontal marks over a shared x scale."""
    height = TOP + 30 * max(count, 1) + BOTTOM
    span = ticks(*top)
    sx = lambda x: GUTTER + (x - span[0]) / (span[-1] - span[0]) * (W - GUTTER - 40)
    parts = [f'<line class="grid" x1="{sx(v):.1f}" x2="{sx(v):.1f}" y1="{TOP}" y2="{height - BOTTOM}"/>'
             f'<text x="{sx(v):.1f}" y="{height - BOTTOM + 16}" text-anchor="middle">{fmt(v)}</text>' for v in span]
    parts.append(f'<text x="{(sx(span[0]) + sx(span[-1])) / 2:.1f}" y="{height - 6}" text-anchor="middle">{escape(xlabel)}</text>')
    return sx, height, parts


def bars(spec):
    """Horizontal bars on one baseline in one hue; each count at its tip."""
    items = spec['bars']
    sx, height, parts = horizontal(len(items), (0, max(5, *(b['value'] for b in items))), spec['x']['label'])
    base = sx(0)
    for i, b in enumerate(items):
        y = TOP + 30 * i + 7
        width = sx(b['value']) - base
        parts.append(f'<text x="{base - 8:.1f}" y="{y + 12}" text-anchor="end">{escape(b["label"])}</text>')
        tip = f'{fmt(b["value"])}\n{b["label"]}' + (f'\n{b["note"]}' if b.get('note') else '')
        if width > 0:
            r = min(4, width)
            parts.append(f'<path class="bar" tabindex="0" fill="var(--s0)" data-tip="{escape(tip)}" '
                         f'd="M{base:.1f},{y} h{width - r:.1f} q{r},0 {r},{r} v{16 - 2 * r} q0,{r} -{r},{r} h-{width - r:.1f} z"/>')
        parts.append(f'<text x="{base + width + 6:.1f}" y="{y + 12}" style="fill:var(--ink)">{fmt(b["value"])}</text>')
    rows = [[b['label'], b['value'], b.get('note')] for b in items]
    return svg(parts, height, spec['title']), '', table([spec.get('category', ''), spec['x']['label'], 'note'], rows)


def quantile(values, q):
    ordered = sorted(values)
    position = (len(ordered) - 1) * q
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def spread(spec):
    """One row per group: 10-90% hairline, 25-75% bar, median notch."""
    groups = [g for g in spec['groups'] if g['values']]
    values = [v for g in groups for v in g['values']]
    sx, height, parts = horizontal(len(groups), (min(values, default=0), max(values, default=1)), spec['x']['label'])
    rows = []
    for i, g in enumerate(groups):
        q = [quantile(g['values'], p) for p in (0.1, 0.25, 0.5, 0.75, 0.9)]
        y = TOP + 30 * i + 15
        tip = f'median {fmt(q[2])}\n{g["label"]}\nn {len(g["values"])}, 25-75% {fmt(q[1])} to {fmt(q[3])}'
        parts.append(f'<text x="{GUTTER - 8}" y="{y + 4}" text-anchor="end">{escape(g["label"])}</text>'
                     f'<g class="bar" tabindex="0" data-tip="{escape(tip)}">'
                     f'<rect class="hit" x="{GUTTER}" y="{y - 12}" width="{W - GUTTER - 40}" height="24"/>'
                     f'<line stroke="var(--s0)" stroke-width="1.5" x1="{sx(q[0]):.1f}" x2="{sx(q[4]):.1f}" y1="{y}" y2="{y}"/>'
                     f'<rect fill="var(--s0)" rx="4" x="{sx(q[1]):.1f}" y="{y - 6}" width="{max(sx(q[3]) - sx(q[1]), 2):.1f}" height="12"/>'
                     f'<line stroke="var(--surface)" stroke-width="2" x1="{sx(q[2]):.1f}" x2="{sx(q[2]):.1f}" y1="{y - 7}" y2="{y + 7}"/></g>')
        rows.append([g['label'], len(g['values']), *q])
    return svg(parts, height, spec['title']), '', table(['group', 'n', '10%', '25%', 'median', '75%', '90%'], rows)


def timeline(spec):
    """One row per lane of intervals on a time axis that always holds its origin, point events as ticks on their lane,
    and dashed marks across every lane."""
    lanes, marks = spec['lanes'], spec.get('marks', ())
    xs = ([0] + [x for lane in lanes for span in lane['spans'] for x in span] + [e['x'] for lane in lanes for e in lane.get('events', ())]
          + [m['x'] for m in marks])
    sx, height, parts = horizontal(len(lanes), (min(xs, default=0), max(xs, default=1)), spec['x']['label'])
    rows = []
    for i, lane in enumerate(lanes):
        y = TOP + 30 * i + 15
        parts.append(f'<text x="{GUTTER - 8}" y="{y + 4}" text-anchor="end">{escape(lane["name"])}</text>')
        for a, b in lane['spans']:
            tip = f'{fmt(a)} to {fmt(b)}\n{lane["name"]}\n{fmt(b - a)} long'
            parts.append(f'<rect class="bar" tabindex="0" fill="var(--s{lane["slot"]})" rx="2" x="{sx(a):.1f}" y="{y - 6}" '
                         f'width="{max(sx(b) - sx(a), 1.5):.1f}" height="12" data-tip="{escape(tip)}"/>')
            rows.append([lane['name'], a, b, None])
        for e in lane.get('events', ()):
            tip = f'{fmt(e["x"])}\n{e["name"]}'
            parts.append(f'<g class="bar" tabindex="0" data-tip="{escape(tip)}">'
                         f'<rect class="hit" x="{sx(e["x"]) - 4:.1f}" y="{y - 10}" width="8" height="20"/>'
                         f'<line class="tick" x1="{sx(e["x"]):.1f}" x2="{sx(e["x"]):.1f}" y1="{y - 10}" y2="{y + 10}"/></g>')
            rows.append([lane['name'], e['x'], None, e['name']])
    for m in marks:
        parts.append(f'<line class="limit" x1="{sx(m["x"]):.1f}" x2="{sx(m["x"]):.1f}" y1="{TOP - 4}" y2="{height - BOTTOM}"/>'
                     f'<text x="{sx(m["x"]) + 4:.1f}" y="{TOP - 6}">{escape(m["name"])}</text>')
        rows.append([m['name'], m['x'], None, None])
    head = ['lane', f'from ({spec["x"]["label"]})', f'to ({spec["x"]["label"]})', 'event']
    return svg(parts, height, spec['title']), '', table(head, rows)


def matrix(spec):
    """Rows by columns; one sequential hue for the count; an absent cell says why."""
    rows, cols = spec['rows'], spec['cols']
    cell_w, cell_h, pad, left = 150, 32, 2, 190
    height = 30 + cell_h * len(rows) + 8
    width = left + cell_w * len(cols)
    cells = {(c['row'], c['col']): c for c in spec['cells']}
    top = max((c['value'] for c in spec['cells'] if c.get('value') is not None), default=0) or 1
    parts = [f'<text x="{left + cell_w * j + cell_w / 2}" y="18" text-anchor="middle">{escape(col)}</text>'
             for j, col in enumerate(cols)]
    body = []
    for i, row in enumerate(rows):
        y = 30 + cell_h * i
        parts.append(f'<text x="{left - 10}" y="{y + cell_h / 2 + 4}" text-anchor="end">{escape(row)}</text>')
        line = [row]
        for j, col in enumerate(cols):
            cell = cells.get((row, col), {})
            value = cell.get('value')
            x = left + cell_w * j
            if not value:
                fill, label, ink = 'var(--none)', fmt(value) if value == 0 else cell.get('text', 'not run'), ''
            else:
                step = 1 + min(len(SEQUENTIAL) - 2, round((len(SEQUENTIAL) - 2) * value / top))
                fill, label, ink = SEQUENTIAL[step], fmt(value), ' inv' if step >= 3 else ' dark'
            tip = f'{label}\n{row}, {col}' + (f'\n{cell["note"]}' if cell.get('note') else '')
            parts.append(f'<rect class="cell" tabindex="0" rx="4" x="{x + pad}" y="{y + pad}" width="{cell_w - 2 * pad}" '
                         f'height="{cell_h - 2 * pad}" fill="{fill}" data-tip="{escape(tip)}"/>'
                         f'<text class="cell-text{ink}" x="{x + cell_w / 2}" y="{y + cell_h / 2 + 4}" text-anchor="middle" '
                         f'pointer-events="none">{escape(label)}</text>')
            line.append(label if value is None else value)
        body.append(line)
    picture = (f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{escape(spec["title"])}" '
               f'style="max-width:{width}px">' + ''.join(parts) + '</svg>')
    return picture, '', table([spec.get('row_label', ''), *cols], body)


def facts(rows):
    return '<table>' + ''.join(f'<tr><th>{escape(str(k))}</th><td>{escape(fmt(v))}</td></tr>' for k, v in rows) + '</table>'


def tile(value, label):
    return f'<div class="tile"><div class="v">{escape(fmt(value))}</div><div class="l">{escape(label)}</div></div>'


def short(value, n=16):
    return value[:n] if isinstance(value, str) else value


def write(report):
    """The whole page for a hfinterop.modem-report/1 record."""
    imp = report['implementation']
    name = imp['name']
    counts = report['counts']
    out = [f'<h1>Modem report: {escape(name)}</h1>',
           f'<p class="muted">Protocols {escape(", ".join(imp["protocols"]) or "none declared")}; host interface '
           f'{escape(imp["host_interface"] or "none")}; plan <code>{escape(report["plan_sha256"][:16])}</code></p>']
    c = counts['conformance']
    out.append('<div class="tiles">' + ''.join(tile(c[s], f'verdicts {s}') for s in ('passed', 'did not pass', 'not testable', 'inconclusive'))
               + tile(counts['differences'], 'differences found') + tile(counts['peers'], 'peers')
               + tile(counts['sections']['complete'], 'sections complete') + '</div>')
    sections = report['sections']
    out.append('<h2>Sections</h2>')
    out.append(table(['section', 'tool', 'state', 'planned hours', 'note'],
                     [[s['title'], s['tool'], {'status': s['status']}, round(s['estimate_s'] / 3600, 1) if s['estimate_s'] else '-', s['reason']]
                      for s in sections]))
    rows = [r for s in sections for r in s['conformance']]
    out.append('<h2>Conformance</h2>')
    if rows:
        for standard in dict.fromkeys(r['standard'] for r in rows):
            mine = [r for r in rows if r['standard'] == standard]
            out.append(f'<h3>{escape(standard)}</h3>')
            out.append(table(['clause', 'requirement', 'state', 'detail'],
                             [[r['clause'], r['requirement'], {'status': r['state']}, r['detail']] for r in mine]))
    else:
        out.append('<p class="muted">No section produced a verdict.</p>')
    out.append('<h2>Interoperability</h2>')
    if report['interop']:
        for g in report['interop']:
            if g['differences']:
                peers = sorted(dict.fromkeys(d['peer'] for d in g['differences']))
                cols = list(dict.fromkeys(d['col'] for d in g['differences']))
                out.append(chart(dict(kind='matrix', title=f'Differences by peer: {g["title"]}', row_label='peer',
                                      rows=peers, cols=cols, cells=[dict(d, row=d['peer']) for d in g['differences']])))
            if g['selfpairs']:
                stations = sorted(dict.fromkeys(d['station'] for d in g['selfpairs']), key=lambda p: (p != name, p))
                cols = list(dict.fromkeys(d['col'] for d in g['selfpairs']))
                out.append(chart(dict(kind='matrix', title=f'Failures with itself: {g["title"]}', row_label='implementation',
                                      rows=stations, cols=cols, cells=[dict(d, row=d['station']) for d in g['selfpairs']])))
    else:
        out.append('<p class="muted">No interoperability results.</p>')
    for s in sections:
        if s['status'] == 'inapplicable':
            continue
        out.append(f'<h2 id="{escape(s["id"])}">{escape(s["title"])}</h2>')
        note = f': {s["reason"]}' if s['reason'] else ''
        out.append(f'<p class="muted"><span class="st st-{escape(s["status"].replace(" ", "-"))}">{escape(s["status"])}</span>'
                   f'{escape(note)}</p>')
        for text in s['notes']:
            out.append(f'<p>{escape(text)}</p>')
        if s['facts']:
            out.append(f'<div class="card">{facts(s["facts"])}</div>')
        charts = s['charts']
        for i, spec in enumerate(charts):
            if spec.get('small') and (i == 0 or charts[i - 1].get('row') != spec['row']):
                row = [c for c in charts if c.get('row') == spec['row']]
                out.append(f'<h3>{escape(spec["row"])}</h3><div class="grid">' + ''.join(chart(c) for c in row) + '</div>')
            elif not spec.get('small'):
                out.append(chart(spec))
        for title, head, body in s['tables']:
            if body:
                out.append(f'<figure><figcaption>{escape(title)}</figcaption>{table(head, body)}</figure>')
    out.append('<h2>Peers and pins</h2>')
    keys = ['version', 'tag', 'commit', 'verified_commit', 'resolved_commit', 'source_pin', 'archive_sha256',
            'inventory_sha256', 'receipt_sha256']
    used = [k for k in keys if any(k in p for p in report['peers'].values())]
    out.append(table(['implementation', *used], [[f'{p} (named)' if p == name else p,
                                                   *[short(pins.get(k)) for k in used]]
                                                  for p, pins in sorted(report['peers'].items(), key=lambda i: (i[0] != name, i[0]))]))
    out.append('<h2>Provenance</h2>')
    plan, render = report['plan_harness'], report['render_harness']
    out.append(facts([('plan sha256', report['plan_sha256']), ('root seed', report['root_seed']),
                      ('hfinterop at planning', plan.get('hfinterop')),
                      ('commit at planning', (plan.get('git') or {}).get('commit')),
                      ('hfinterop at rendering', render.get('hfinterop')),
                      ('commit at rendering', (render.get('git') or {}).get('commit')),
                      *[(f'{k} at rendering', v) for k, v in render['files'].items()]]))
    return page(f'Modem report: {name}', ''.join(out))
