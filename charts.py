#!/usr/bin/env python3
"""
Small inline-SVG charts for the JavaScript-free dashboard.

Colours come from CSS classes (s1/s2/s3 -> --s1/--s2/--s3), so light and dark
themes follow the page tokens. Lines are labelled directly at their right end
instead of with a legend; a gap in the data (> max_gap on the x axis) breaks
the line rather than drawing across it.
"""

import math
from html import escape


def nice_ticks(lo, hi, n=4):
    """Round tick values covering lo..hi."""
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if (hi - lo) / (m * mag) <= n)
    v = math.floor(lo / step) * step
    ticks = [v]
    while ticks[-1] < hi - 1e-9:
        ticks.append(ticks[-1] + step)
    return ticks


def line_chart(series, *, x_ticks, y_fmt=lambda v: f"{v:.0f}", width=600, height=230,
               ref=None, max_gap=None, label_w=118, title="", x_domain=None):
    """series: [{"name", "cls", "points": [(x, y)], "dash": bool}] with numeric x.
    x_ticks: [(x, label)]. ref: y of a dashed reference line.
    x_domain: (x0, x1) to line several charts up on the same x axis."""
    pts = [(x, y) for s in series for x, y in s["points"] if y is not None]
    if not pts:
        return "<div class='chartempty'>Not enough data yet</div>"
    ml, mr, mt, mb = 46, label_w, 10, 26
    xs = [x for x, _ in pts] + [x for x, _ in x_ticks]
    x0, x1 = x_domain or (min(xs), max(xs))
    ys = [y for _, y in pts] + ([ref] if ref is not None else [])
    ticks = nice_ticks(min(ys), max(ys))
    y0, y1 = ticks[0], ticks[-1]
    pw, ph = width - ml - mr, height - mt - mb

    def X(x):
        return ml + (x - x0) / ((x1 - x0) or 1) * pw

    def Y(y):
        return mt + (1 - (y - y0) / ((y1 - y0) or 1)) * ph

    out = [f"<svg class='chart' viewBox='0 0 {width} {height}' role='img' aria-label='{escape(title)}'>"
           f"<title>{escape(title)}</title>"]
    for t in ticks:
        out.append(f"<line class='ch-grid' x1='{ml}' x2='{ml + pw}' y1='{Y(t):.1f}' y2='{Y(t):.1f}'/>"
                   f"<text class='ch-lbl' x='{ml - 6}' y='{Y(t) + 4:.1f}' text-anchor='end'>{escape(y_fmt(t))}</text>")
    for x, lab in x_ticks:
        out.append(f"<text class='ch-lbl' x='{X(x):.1f}' y='{height - 8}' text-anchor='middle'>{escape(lab)}</text>")
    if ref is not None:
        out.append(f"<line class='ch-ref' x1='{ml}' x2='{ml + pw}' y1='{Y(ref):.1f}' y2='{Y(ref):.1f}'/>")
    ends = []
    for s in series:
        p = sorted((x, y) for x, y in s["points"] if y is not None)
        if not p:
            continue
        segs, cur = [], [p[0]]
        for a, b in zip(p, p[1:]):
            if max_gap is not None and b[0] - a[0] > max_gap:
                segs.append(cur)
                cur = []
            cur.append(b)
        segs.append(cur)
        dash = " ch-dash" if s.get("dash") else ""
        for seg in segs:
            if len(seg) == 1:
                out.append(f"<circle class='{s['cls']} ch-dot' cx='{X(seg[0][0]):.1f}' cy='{Y(seg[0][1]):.1f}' r='2.5'/>")
                continue
            dpath = " ".join(f"{'M' if i == 0 else 'L'}{X(x):.1f},{Y(y):.1f}" for i, (x, y) in enumerate(seg))
            out.append(f"<path class='{s['cls']} ch-line{dash}' d='{dpath}'/>")
        lx, ly = p[-1]
        out.append(f"<circle class='{s['cls']} ch-dot' cx='{X(lx):.1f}' cy='{Y(ly):.1f}' r='3'/>")
        ends.append([Y(ly), s, ly, X(lx)])
    ends.sort(key=lambda e: e[0])                     # keep end labels at least 14px apart
    for i in range(1, len(ends)):
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + 14)
    for yy, s, val, xx in ends:
        out.append(f"<text class='ch-end {s['cls']}' x='{ml + pw + 8}' y='{yy + 4:.1f}'>"
                   f"{escape(s['name'])} {escape(y_fmt(val))}</text>")
    out.append("</svg>")
    return "".join(out)


def sparkline(series, width=132, height=30):
    """Tiny unlabeled lines (shared y scale) for table cells."""
    pts = [y for s in series for _x, y in s["points"] if y is not None]
    xs = [x for s in series for x, y in s["points"] if y is not None]
    if len(pts) < 2:
        return ""
    y0, y1, x0, x1 = min(pts), max(pts), min(xs), max(xs)

    def X(x):
        return 2 + (x - x0) / ((x1 - x0) or 1) * (width - 6)

    def Y(y):
        return 3 + (1 - (y - y0) / ((y1 - y0) or 1)) * (height - 6)

    out = [f"<svg class='spark' viewBox='0 0 {width} {height}' aria-hidden='true'>"]
    for s in series:
        p = sorted((x, y) for x, y in s["points"] if y is not None)
        if len(p) < 2:
            continue
        dpath = " ".join(f"{'M' if i == 0 else 'L'}{X(x):.1f},{Y(y):.1f}" for i, (x, y) in enumerate(p))
        out.append(f"<path class='{s['cls']} ch-line' d='{dpath}'/>"
                   f"<circle class='{s['cls']} ch-dot' cx='{X(p[-1][0]):.1f}' cy='{Y(p[-1][1]):.1f}' r='2'/>")
    out.append("</svg>")
    return "".join(out)
