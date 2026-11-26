r"""Draw the Team 6 architecture diagram (dark isometric style) as SVG.

Linear CLO-92 (the diagram) and CLO-113 (what each line carries). Standard library only.
Run from the repo root.

This draws v2 (11/21): every line has a number 1-12 and a short label; the full line
table (data, format, batch or real time, frequency, which program) is in
docs/architecture/README.md and uses the same numbers. The check-in version
(architecture_checkin.svg / .png) is kept as it was shown on 11/18; it is this script
at commit 8b5071e.

SVG:
    python3 docs/architecture/make_arch.py docs/architecture/architecture_v2.svg

PNG (3840x2160) is a headless Chrome screenshot of that SVG at 2x:
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new \
        --force-device-scale-factor=2 --window-size=1920,1080 \
        --screenshot="$PWD/docs/architecture/architecture_v2.png" \
        "file://$PWD/docs/architecture/architecture_v2.svg"
"""
import html
import math
import sys
from pathlib import Path

W, H = 1920, 1080
FONT = "'Helvetica Neue', Helvetica, Arial, sans-serif"
BG_HALO = "#161b42"
out = []


def add(s):
    out.append(s)


def text(x, y, s, size=16, fill="#e8ecf5", weight="400", anchor="start", extra=""):
    add(f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" font-weight="{weight}" '
        f'fill="{fill}" text-anchor="{anchor}" {extra}>{html.escape(s)}</text>')


def halo_text(x, y, s, size=14, fill="#c9cfe3", weight="500", anchor="middle"):
    text(x, y, s, size, fill, weight, anchor,
         f'stroke="{BG_HALO}" stroke-width="7" paint-order="stroke" stroke-linejoin="round"')


def poly(pts, fill, stroke="none", sw=1.0, op=1.0, extra=""):
    p = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    add(f'<polygon points="{p}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}" '
        f'opacity="{op}" stroke-linejoin="round" {extra}/>')


def plate(cx, cy, w, t, top, left, right, stroke, op=0.93):
    h = w / 2
    poly([(cx - w, cy), (cx, cy + h), (cx, cy + h + t), (cx - w, cy + t)], left, stroke, 1, op)
    poly([(cx, cy + h), (cx + w, cy), (cx + w, cy + t), (cx, cy + h + t)], right, stroke, 1, op)
    poly([(cx, cy - h), (cx + w, cy), (cx, cy + h), (cx - w, cy)], top, stroke, 1.3, op)


STATUS = {
    "BUILT": ("#3ecf8e", "#113a32"),
    "PARTLY BUILT": ("#f2b33d", "#3a2d12"),
    "PLANNED": ("#9aa3b8", "#232a44"),
}


def chip(x, y, label, note=None, anchor="middle"):
    col, bg = STATUS[label]
    cw = len(label) * 9.4 + 22
    nw = len(note) * 7.2 if note else 0
    total = cw + (10 + nw if note else 0)
    x0 = {"middle": x - total / 2, "start": x, "end": x - total}[anchor]
    dash = ' stroke-dasharray="4 3"' if label == "PLANNED" else ""
    add(f'<rect x="{x0:.1f}" y="{y - 16}" width="{cw:.1f}" height="24" rx="12" fill="{bg}" '
        f'stroke="{col}" stroke-width="1.5"{dash}/>')
    text(x0 + cw / 2, y + 0.5, label, 12.5, col, "700", "middle", 'letter-spacing="1"')
    if note:
        text(x0 + cw + 10, y + 1, note, 14.5, "#aab3cc")


def link(d, kind, main=False):
    if kind == "run":
        if main:
            add(f'<path d="{d}" fill="none" stroke="#ff4f7e" stroke-width="12" opacity="0.30" '
                f'stroke-linecap="round" filter="url(#blur)"/>')
        add(f'<path d="{d}" fill="none" stroke="#ff6b93" stroke-width="{4 if main else 3}" '
            f'stroke-linecap="round" marker-end="url(#arrRun)"/>')
    elif kind == "plan":
        add(f'<path d="{d}" fill="none" stroke="#7d88a8" stroke-width="2.5" stroke-dasharray="10 8" '
            f'stroke-linecap="round" marker-end="url(#arrPlan)"/>')
    elif kind == "share":
        add(f'<path d="{d}" fill="none" stroke="#5fd0ff" stroke-width="3" stroke-dasharray="2 7" '
            f'stroke-linecap="round" marker-end="url(#arrShare)"/>')


LINE_COLORS = {"run": "#ff6b93", "plan": "#9aa3b8", "share": "#5fd0ff"}
LABEL_COLORS = {"run": "#ffb3c8", "plan": "#c9cfe3", "share": "#9fe6ff"}


def tag(x, y, n, label, kind, sub=None, anchor="start"):
    """Number badge for line n, then its short label (and an optional second line).

    The number is the row in the line table in docs/architecture/README.md.
    """
    size = 13.5
    width = len(label) * size * 0.52
    r = 10.5
    if anchor == "start":
        bx = x + r
        tx = x + 2 * r + 6
    elif anchor == "end":
        bx = x - width - 6 - r
        tx = x - width
    else:  # middle: badge left of the centred label
        bx = x - width / 2 - 6 - r
        tx = x - width / 2
    col = LINE_COLORS[kind]
    dash = ' stroke-dasharray="3 2"' if kind == "plan" else ""
    add(f'<circle cx="{bx:.1f}" cy="{y - 4.5:.1f}" r="{r}" fill="{BG_HALO}" stroke="{col}" '
        f'stroke-width="1.6"{dash}/>')
    text(bx, y, str(n), 12.5, col, "800", "middle")
    halo_text(tx, y, label, size, LABEL_COLORS[kind], "600", "start")
    if sub:
        halo_text(tx, y + 17, sub, 12.5, "#aab3cc", "400", "start")


def region(x, y, w, h, label, col):
    add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="24" fill="{col}" fill-opacity="0.035" '
        f'stroke="{col}" stroke-width="1.6" stroke-dasharray="9 7" opacity="0.9"/>')
    text(x + w / 2, y + 7, label, 19, "#d8dcec", "500", "middle",
         f'stroke="{BG_HALO}" stroke-width="18" paint-order="stroke"')


def doc(x, y, w, h, rot, label, op=1.0, fill="#7d2440", stroke="#e07592", fs=15):
    f = max(6, w * 0.22)
    d = f"M{x},{y} h{w - f} l{f},{f} v{h - f} h{-w} z"
    add(f'<g transform="rotate({rot} {x + w / 2} {y + h / 2})" opacity="{op}">')
    add(f'<path d="{d}" fill="{fill}" stroke="{stroke}" stroke-width="1.5" stroke-linejoin="round"/>')
    add(f'<path d="M{x + w - f},{y} v{f} h{f}" fill="none" stroke="{stroke}" stroke-width="1.5"/>')
    if label:
        for i in range(3):
            yy = y + h * 0.25 + i * h * 0.1
            add(f'<line x1="{x + w * 0.15}" y1="{yy}" x2="{x + w * 0.6}" y2="{yy}" stroke="{stroke}" '
                f'stroke-width="1.5" opacity="0.6"/>')
        text(x + w / 2, y + h * 0.82, label, fs, "#ffd7e1", "700", "middle")
    add("</g>")


def snowflake(cx, cy, r, col, sw=2.2):
    for i in range(6):
        a = math.radians(i * 60 - 90)
        x2, y2 = cx + r * math.cos(a), cy + r * math.sin(a)
        add(f'<line x1="{cx}" y1="{cy}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{col}" stroke-width="{sw}" '
            f'stroke-linecap="round"/>')
        bx, by = cx + 0.58 * r * math.cos(a), cy + 0.58 * r * math.sin(a)
        for s in (-1, 1):
            b = a + s * math.radians(42)
            add(f'<line x1="{bx:.1f}" y1="{by:.1f}" x2="{bx + 0.32 * r * math.cos(b):.1f}" '
                f'y2="{by + 0.32 * r * math.sin(b):.1f}" stroke="{col}" stroke-width="{sw}" '
                f'stroke-linecap="round"/>')


# ---------------------------------------------------------------- canvas
add(f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
    f'font-family="{FONT}">')
add("""<defs>
<radialGradient id="bg" cx="50%" cy="48%" r="75%">
  <stop offset="0" stop-color="#1c2252"/><stop offset="1" stop-color="#0c0f2a"/></radialGradient>
<pattern id="dots" width="28" height="28" patternUnits="userSpaceOnUse">
  <circle cx="2" cy="2" r="1.1" fill="#3a4378" opacity="0.55"/></pattern>
<linearGradient id="maroon" x1="0" y1="0" x2="0" y2="1">
  <stop offset="0" stop-color="#a8345c"/><stop offset="1" stop-color="#5e1a33"/></linearGradient>
<radialGradient id="spot" cx="50%" cy="50%" r="50%">
  <stop offset="0" stop-color="#3a5bd0" stop-opacity="0.35"/><stop offset="1" stop-color="#3a5bd0" stop-opacity="0"/></radialGradient>
<radialGradient id="spotPink" cx="50%" cy="50%" r="50%">
  <stop offset="0" stop-color="#ff4f7e" stop-opacity="0.30"/><stop offset="1" stop-color="#ff4f7e" stop-opacity="0"/></radialGradient>
<filter id="blur" x="-20%" y="-20%" width="140%" height="140%"><feGaussianBlur stdDeviation="5"/></filter>
<filter id="glow" x="-80%" y="-80%" width="260%" height="260%"><feGaussianBlur stdDeviation="7" result="b"/>
  <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
<marker id="arrRun" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="15" markerHeight="15" markerUnits="userSpaceOnUse" orient="auto">
  <path d="M0,0 L10,5 L0,10 z" fill="#ff6b93"/></marker>
<marker id="arrPlan" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="13" markerHeight="13" markerUnits="userSpaceOnUse" orient="auto">
  <path d="M0,0 L10,5 L0,10 z" fill="#7d88a8"/></marker>
<marker id="arrShare" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="13" markerHeight="13" markerUnits="userSpaceOnUse" orient="auto">
  <path d="M0,0 L10,5 L0,10 z" fill="#5fd0ff"/></marker>
</defs>""")
add(f'<rect width="{W}" height="{H}" fill="url(#bg)"/>')
add(f'<rect width="{W}" height="{H}" fill="url(#dots)"/>')

# ---------------------------------------------------------------- title + legend
text(60, 80, "Insiders Sell, Funds Buy · Pipeline", 38, "#ffffff", "700")
text(60, 118, "2025Q3 ran end to end at the check-in: SEC files → Snowflake star schema → 2×2 signals; "
     "the app runs locally.", 19, "#9aa4c0")
chip(1505, 72, "BUILT", anchor="start")
chip(1597, 72, "PARTLY BUILT", anchor="start")
chip(1754, 72, "PLANNED", anchor="start")
add('<line x1="1505" y1="108" x2="1555" y2="108" stroke="#ff6b93" stroke-width="4" stroke-linecap="round"/>')
text(1565, 113, "has run", 15, "#aab3cc")
add('<line x1="1650" y1="108" x2="1700" y2="108" stroke="#7d88a8" stroke-width="2.5" stroke-dasharray="10 8"/>')
text(1710, 113, "to build by Dec 11", 15, "#aab3cc")

# ---------------------------------------------------------------- regions
region(390, 190, 685, 625, "Google Cloud · us-central1", "#c0567a")
region(1140, 190, 400, 800, "Snowflake on GCP · us-central1", "#5aa9e6")
add('<ellipse cx="1330" cy="600" rx="230" ry="230" fill="url(#spot)"/>')
add('<ellipse cx="520" cy="610" rx="150" ry="110" fill="url(#spotPink)"/>')

# ---------------------------------------------------------------- links (under icons)
link("M255,600 L436,600", "run", main=True)                                   # SEC -> GCS
link("M200,468 C220,330 330,300 452,300", "plan")                              # SEC -> Cloud Run
link("M586,300 L812,300", "plan")                                             # Cloud Run -> Cloud SQL
link("M590,552 C650,470 700,350 814,346", "plan")                             # GCS -> Cloud SQL
link("M946,300 C1090,300 1160,590 1198,676", "plan")                          # Cloud SQL -> RAW.CLOUDSQL_* (CLO-47)
link("M604,608 L1070,608 C1130,608 1150,684 1184,688", "run", main=True)      # GCS -> RAW
link("M600,630 C760,650 900,700 900,834", "plan")                             # GCS -> Databricks
# Gold goes back to GCS gold/ as Parquet and reaches RAW through the same stage + COPY
# (line 7): Databricks Free Edition cannot reach Snowflake (CLO-51, CLO-56).
link("M842,866 C760,860 700,700 592,668", "plan")                             # Databricks -> GCS gold/
link("M1490,292 L1510,318 L1510,676 L1478,690", "share")                       # Marketplace -> RAW.PRICE_SNAPSHOT
link("M1474,468 C1560,460 1600,380 1660,372", "run", main=True)               # MART -> Streamlit
link("M1468,490 C1580,520 1600,720 1686,722", "plan")                         # MART -> MCP

# ---------------------------------------------------------------- SEC EDGAR
for (x, y, r, o) in [(60, 170, -14, .45), (112, 205, 9, .35), (172, 160, -4, .55), (232, 190, 16, .4),
                     (82, 255, 6, .5), (150, 240, -18, .4), (212, 262, 4, .3), (58, 322, -8, .35),
                     (124, 300, 14, .45), (40, 385, -3, .3), (100, 372, 10, .4), (278, 222, -10, .3)]:
    doc(x, y, 22, 28, r, None, o)
doc(110, 478, 74, 94, -10, None)
doc(140, 492, 74, 94, 3, None)
doc(170, 506, 74, 94, 12, "SEC", fs=17)
text(170, 645, "SEC EDGAR", 23, "#ffffff", "700", "middle")
text(170, 671, "Form 3/4/5 · 13F · FSN", 15, "#aab3cc", "400", "middle")
text(170, 693, "bulk zips + live Form 4 feed", 15, "#aab3cc", "400", "middle")
text(170, 715, "public · free", 15, "#7f89a8", "400", "middle")

# ---------------------------------------------------------------- id_map
# Tickers come from OpenFIGI and SEC's own data (ingestion/id_map/rules.py, ticker_source).
link("M214,808 C300,800 390,720 452,662", "run")
add('<circle cx="170" cy="808" r="34" fill="#2a2f66" stroke="#e07592" stroke-width="2"/>')
text(170, 815, "ID", 20, "#ffd7e1", "800", "middle")
text(170, 870, "id_map", 19, "#ffffff", "700", "middle")
text(170, 894, "CUSIP → CIK → ticker", 15, "#aab3cc", "400", "middle")
text(170, 914, "OpenFIGI + SEC filings", 13.5, "#7f89a8", "400", "middle")
chip(170, 944, "BUILT", "v1 · 2025Q3")

# ---------------------------------------------------------------- Cloud Storage (bucket)
add('<path d="M442,565 L460,652 Q520,678 580,652 L598,565 Z" fill="url(#maroon)" stroke="#e07592" stroke-width="2"/>')
add('<path d="M452,610 Q520,632 588,610" fill="none" stroke="#e07592" stroke-width="1.5" opacity="0.5"/>')
add('<ellipse cx="520" cy="565" rx="78" ry="22" fill="#2b1430" stroke="#e07592" stroke-width="2"/>')
add('<g fill="#d7e6ff" filter="url(#glow)"><circle cx="500" cy="553" r="15"/><circle cx="523" cy="543" r="20"/>'
    '<circle cx="546" cy="554" r="14"/><rect x="486" y="552" width="74" height="14" rx="7"/></g>')
text(520, 705, "Cloud Storage", 23, "#ffffff", "700", "middle")
text(520, 731, "raw zips, never changed", 15, "#aab3cc", "400", "middle")
text(520, 753, "+ load-ready gzip TSV", 15, "#aab3cc", "400", "middle")
chip(520, 787, "BUILT", "34.6 GB raw (Nov 13)")

# ---------------------------------------------------------------- Cloud Run (poller)
cx, cy, w, h, t = 520, 275, 58, 29, 52
poly([(cx - w, cy), (cx, cy + h), (cx, cy + h + t), (cx - w, cy + t)], "#7a2342", "#e07592", 1.3)
poly([(cx, cy + h), (cx + w, cy), (cx + w, cy + t), (cx, cy + h + t)], "#5c1a33", "#e07592", 1.3)
poly([(cx, cy - h), (cx + w, cy), (cx, cy + h), (cx - w, cy)], "#b23a62", "#e07592", 1.5)
add('<ellipse cx="520" cy="275" rx="24" ry="12" fill="#ff8fb0" filter="url(#glow)"/>')
poly([(482, 304), (500, 322), (482, 328)], "#ff9fbc", op=0.85)
text(520, 400, "Cloud Run", 23, "#ffffff", "700", "middle")
text(520, 425, "Form 4 poller · every 5 min", 15, "#aab3cc", "400", "middle")
text(520, 447, "poller + deploy scripts written", 15, "#aab3cc", "400", "middle")
chip(520, 480, "PARTLY BUILT", "not deployed")

# ---------------------------------------------------------------- Cloud SQL (cylinder)
for dcy in (325, 297, 269):
    add(f'<path d="M820,{dcy} L820,{dcy + 22} A60,17 0 0 0 940,{dcy + 22} L940,{dcy} Z" fill="#5e1a33" '
        f'stroke="#e07592" stroke-width="1.3"/>')
    add(f'<ellipse cx="880" cy="{dcy}" rx="60" ry="17" fill="#a8345c" stroke="#e07592" stroke-width="1.5"/>')
    add(f'<circle cx="836" cy="{dcy + 19}" r="3" fill="#ff8fb0"/>')
add('<ellipse cx="880" cy="269" rx="30" ry="8" fill="#ff8fb0" opacity="0.8" filter="url(#glow)"/>')
text(880, 400, "Cloud SQL", 23, "#ffffff", "700", "middle")
text(880, 425, "3NF operational store · Form 4", 15, "#aab3cc", "400", "middle")
text(880, 447, "loader tested on local MySQL", 15, "#aab3cc", "400", "middle")
chip(880, 480, "PARTLY BUILT")

# ---------------------------------------------------------------- Databricks (Bronze/Silver/Gold)
plate(900, 922, 60, 9, "#b87a4b", "#8a5534", "#6e4329", "#e2a679", 0.7)
plate(900, 897, 60, 9, "#aab4c6", "#7f899c", "#667083", "#dfe6f2", 0.7)
plate(900, 872, 60, 9, "#e0b84e", "#b08a2e", "#8c6d22", "#ffe08a", 0.75)
text(820, 870, "Databricks", 23, "#ffffff", "700", "end")
text(820, 895, "13F + FSN at scale", 15, "#aab3cc", "400", "end")
text(820, 917, "Bronze → Silver → Gold", 15, "#aab3cc", "400", "end")
chip(820, 950, "PARTLY BUILT", "code in review, not run", anchor="end")

# ---------------------------------------------------------------- Snowflake stack
plate(1330, 690, 140, 16, "#b87a4b", "#8a5534", "#6e4329", "#e2a679", 0.9)
plate(1330, 580, 140, 16, "#aab4c6", "#7f899c", "#667083", "#e6ecf7", 0.9)
plate(1330, 470, 140, 16, "#e0b84e", "#b08a2e", "#8c6d22", "#ffe08a", 0.92)
for (y, name, sub) in [(690, "RAW", "rows as loaded"), (580, "STAGING", "typed · deduped"),
                       (470, "MART", "star schema · 2×2 signals")]:
    text(1330, y - 2, name, 21, "#151935", "800", "middle", 'letter-spacing="1.5"')
    text(1330, y + 19, sub, 13.5, "#20254a", "600", "middle")
# Marketplace prices: a Snowflake share; RAW.PRICE_SNAPSHOT copies the rows a run needs, with snapshot_date
mx, my, mw, mh, mt = 1490, 250, 30, 15, 28
poly([(mx - mw, my), (mx, my + mh), (mx, my + mh + mt), (mx - mw, my + mt)], "#1f4c73", "#5fd0ff", 1.2)
poly([(mx, my + mh), (mx + mw, my), (mx + mw, my + mt), (mx, my + mh + mt)], "#173a59", "#5fd0ff", 1.2)
poly([(mx, my - mh), (mx + mw, my), (mx, my + mh), (mx - mw, my)], "#2f7fb8", "#5fd0ff", 1.4)
add(f'<ellipse cx="{mx}" cy="{my}" rx="13" ry="6.5" fill="#9fe6ff" filter="url(#glow)"/>')
text(1448, 252, "Marketplace prices", 16, "#ffffff", "700", "end")
text(1448, 274, "170M-row share → dated snapshot in RAW", 14.5, "#aab3cc", "400", "end")
# OPS reconciliation (CLO-66: 23 + 24 + 6 row checks, plus 1 NYSE calendar vs SPY check)
add('<line x1="1330" y1="779" x2="1330" y2="799" stroke="#5aa9e6" stroke-width="2" stroke-dasharray="2 4"/>')
add('<rect x="1165" y="800" width="330" height="80" rx="14" fill="#18224f" stroke="#5aa9e6" stroke-width="1.6"/>')
text(1330, 827, "OPS · reconciliation", 16.5, "#ffffff", "700", "middle")
text(1330, 849, "53 row checks: file → RAW → STAGING → MART", 13, "#aab3cc", "400", "middle")
text(1330, 867, "+ 1 trading-calendar check", 13, "#aab3cc", "400", "middle")
snowflake(1250, 917, 15, "#7cc8ff")
text(1340, 925, "Snowflake", 23, "#ffffff", "700", "middle")
chip(1330, 959, "BUILT", "2025Q3 · moving to a new account")

# ---------------------------------------------------------------- Streamlit (monitor)
add('<g transform="translate(1668,312) skewY(-9.5)">')
add('<rect x="0" y="0" width="144" height="104" rx="6" fill="#20285a" stroke="#7fa6ff" stroke-width="2"/>')
add('<rect x="0" y="0" width="144" height="15" rx="6" fill="#33408a"/>')
add('<circle cx="10" cy="7.5" r="3" fill="#ff6b93"/>')
for i, hgt in enumerate([26, 40, 18, 50, 34]):
    add(f'<rect x="{12 + i * 12}" y="{92 - hgt}" width="8" height="{hgt}" fill="#e0b84e" opacity="0.9"/>')
add('<polyline points="78,80 92,64 104,72 118,44 132,52" fill="none" stroke="#ff6b93" stroke-width="2.5"/>')
add('<circle cx="118" cy="30" r="9" fill="none" stroke="#5fd0ff" stroke-width="4" stroke-dasharray="40 17"/>')
add('</g>')
poly([(1730, 406), (1752, 402), (1756, 424), (1726, 429)], "#33408a", "#7fa6ff", 1.2)
text(1752, 470, "Streamlit app", 23, "#ffffff", "700", "middle")
text(1752, 495, "flagged companies (cell A)", 15, "#aab3cc", "400", "middle")
text(1752, 517, "each number next to its SQL", 15, "#aab3cc", "400", "middle")
chip(1752, 551, "PARTLY BUILT", "runs locally")

# ---------------------------------------------------------------- Claude + MCP
add('<circle cx="1740" cy="722" r="50" fill="#262b62" stroke="#9a86ff" stroke-width="2" stroke-dasharray="6 5"/>')
add('<rect x="1711" y="698" width="58" height="38" rx="12" fill="#8f7bff"/>')
poly([(1722, 734), (1716, 750), (1736, 736)], "#8f7bff")
for dx in (-14, 0, 14):
    add(f'<circle cx="{1740 + dx}" cy="717" r="4" fill="#ffffff"/>')
text(1740, 805, "Claude + MCP", 23, "#ffffff", "700", "middle")
text(1740, 830, "questions in plain English", 15, "#aab3cc", "400", "middle")
text(1740, 852, "read-only tools over MART", 15, "#aab3cc", "400", "middle")
chip(1740, 886, "PLANNED")

# ---------------------------------------------------------------- line labels
# Numbers = rows of the line table in docs/architecture/README.md (data, format,
# batch or real time, frequency, which program writes it). Keep the two in step.
tag(258, 588, 1, "SEC files · batch", "run")
tag(206, 752, 2, "id_map CSV", "run", sub="manual")
tag(232, 292, 3, "Form 4 feed · near real time", "plan", sub="every 5 min")
tag(586, 288, 4, "parsed Form 4 · near real time", "plan")
tag(640, 434, 5, "Form 4 history", "plan", sub="batch")
tag(958, 288, 6, "incremental MERGE", "plan")
tag(840, 595, 7, "gzip TSV + CSV, later Gold Parquet · stage + COPY · batch", "run", anchor="middle")
tag(912, 766, 8, "13F TSV + FSN zips · batch", "plan")
tag(530, 840, 9, "Gold Parquet → gold/", "plan", sub="batch")
tag(1544, 462, 11, "read-only SQL", "run", sub="on demand")
tag(1612, 636, 12, "SQL tools · read-only", "plan", sub="on demand")
# 10 runs down the right edge of the Snowflake box, so its label is turned 90 degrees.
add(f'<circle cx="1531" cy="346" r="10.5" fill="{BG_HALO}" stroke="{LINE_COLORS["share"]}" stroke-width="1.6"/>')
text(1531, 350.5, "10", 11.5, LINE_COLORS["share"], "800", "middle")
text(1524, 366, "Snowflake share → dated snapshot · batch", 13.5, LABEL_COLORS["share"], "600", "start",
     f'transform="rotate(90 1524 366)" stroke="{BG_HALO}" stroke-width="7" paint-order="stroke"')

# ---------------------------------------------------------------- footer
add('<line x1="60" y1="1018" x2="1860" y2="1018" stroke="#2c3463" stroke-width="1"/>')
text(60, 1050, "ADSP 31011 · Team 6 · v2, Nov 21 · lines 1–12: docs/architecture/README.md",
     15.5, "#7f89a8")
text(1860, 1050, "GitHub: one repo · CI on every PR (ruff · pytest · gitleaks)", 15.5, "#7f89a8", "400", "end")

add("</svg>")
Path(sys.argv[1]).write_text("\n".join(out), encoding="utf-8")
print("wrote", sys.argv[1])
