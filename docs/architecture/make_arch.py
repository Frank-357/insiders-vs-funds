r"""Draw the Team 6 architecture diagram (dark isometric style) as SVG.

Linear CLO-92 (the diagram) and CLO-113 (what each line carries). Standard library only.
Run from the repo root.

This draws v3.2 (12/6, evening): the pipeline as it is on Dec 6 after the official Gold
run. Same layout, colours and line numbers as v3 and v3.1. Changed from v3.1: 13F Gold is
the official run from main (RUN_ID 20261206T191043Z, Dec 6; the Dec 5 run was provisional),
and the full backtest (line 13) ran on it in Snowflake. As in
v3.1, the Cloud SQL -> Snowflake sync (line 7) and the Streamlit app (line 14) run on Cloud
Run, and the app has a small dashed "GCP · Cloud Run" box of its own, in the Google Cloud
colour, so the boxes still say which cloud each part runs on. Every line has a
number 1-15 and the script or job that moves the data; the full line table (data, format,
batch or real time, frequency, which program, status) and the component table are in
docs/architecture/README.md and use the same numbers. Colour = status, the same four in
the legend, on the boxes and on the lines.

Data freeze (12/6, evening, CLO-97): only the label of line 13 changed, from "Dec 6 · draft PR #56"
(as merged in PR #105, commit 929c1bf) to "Dec 6 · v6 · on main": PR #56 was merged and the
backtest re-run with signals.yaml v6. Nothing else on the diagram changed.

Older versions are kept as they were shown:
  architecture_checkin.svg / .png  11/18 check-in, this script at commit 8b5071e
  architecture_v2.svg / .png       11/21-11/26, this script at commit c2944e6
  architecture_v3.svg / .png       12/5, this script at commit 6939343
  architecture_v3_1.svg / .png     12/6 morning, this script at commit 5f55f1b

SVG:
    python3 docs/architecture/make_arch.py docs/architecture/architecture_v3_2.svg

PNG (3840x2160) is a headless Chrome screenshot of that SVG at 2x:
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless=new \
        --force-device-scale-factor=2 --window-size=1920,1080 \
        --screenshot="$PWD/docs/architecture/architecture_v3_2.png" \
        "file://$PWD/docs/architecture/architecture_v3_2.svg"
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


# ---------------------------------------------------------------- status
# One status per box and per line; the evidence for each is in docs/architecture/README.md.
#   cloud   has run on the cloud service (Cloud Run, Cloud SQL, GCS, Databricks, Snowflake)
#   paused  ran on the cloud, then stopped on purpose (the poller: Dec 1, ~5 h)
#   local   runs only from a laptop so far (it may read or write cloud services)
#   wip     code merged or in a PR, not run yet (a trial run on provisional data does not count)
STATUS = {
    "cloud": ("RAN IN CLOUD", "#3ecf8e", "#113a32"),
    "paused": ("RAN · PAUSED", "#f2b33d", "#3a2d12"),
    "local": ("LOCAL ONLY", "#7fa6ff", "#1c2752"),
    "wip": ("IN PROGRESS", "#9aa3b8", "#232a44"),
}
LINE_DASH = {"cloud": "", "paused": "16 6", "local": "2 7", "wip": "10 8"}
LABEL_COLORS = {"cloud": "#a8f0cf", "paused": "#ffd98a", "local": "#c3d4ff", "wip": "#c9cfe3"}


def chip(x, y, status, note=None, anchor="middle"):
    label, col, bg = STATUS[status]
    cw = len(label) * 9.4 + 22
    nw = len(note) * 7.2 if note else 0
    total = cw + (10 + nw if note else 0)
    x0 = {"middle": x - total / 2, "start": x, "end": x - total}[anchor]
    dash = ' stroke-dasharray="4 3"' if status == "wip" else ""
    add(f'<rect x="{x0:.1f}" y="{y - 16}" width="{cw:.1f}" height="24" rx="12" fill="{bg}" '
        f'stroke="{col}" stroke-width="1.5"{dash}/>')
    text(x0 + cw / 2, y + 0.5, label, 12.5, col, "700", "middle", 'letter-spacing="1"')
    if note:
        text(x0 + cw + 10, y + 1, note, 14.5, "#aab3cc")


def link(d, status, main=False):
    col = STATUS[status][1]
    if main:
        add(f'<path d="{d}" fill="none" stroke="{col}" stroke-width="11" opacity="0.22" '
            f'stroke-linecap="round" filter="url(#blur)"/>')
    dash = f' stroke-dasharray="{LINE_DASH[status]}"' if LINE_DASH[status] else ""
    width = {"cloud": 3.5, "paused": 3.2, "local": 3.4, "wip": 2.6}[status]
    add(f'<path d="{d}" fill="none" stroke="{col}" stroke-width="{width}"{dash} '
        f'stroke-linecap="round" marker-end="url(#arr_{status})"/>')


def tag(x, y, n, label, status, sub=None, anchor="start", sub_end=False):
    """Number badge for line n, then its short label (and an optional second line).

    The number is the row in the line table in docs/architecture/README.md.
    sub_end puts the second line flush right at x (for anchor="end" labels whose second
    line is longer than the first).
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
    col = STATUS[status][1]
    dash = ' stroke-dasharray="3 2"' if status == "wip" else ""
    add(f'<circle cx="{bx:.1f}" cy="{y - 4.5:.1f}" r="{r}" fill="{BG_HALO}" stroke="{col}" '
        f'stroke-width="1.6"{dash}/>')
    text(bx, y, str(n), 12.5 if n < 10 else 11.5, col, "800", "middle")
    halo_text(tx, y, label, size, LABEL_COLORS[status], "600", "start")
    if sub:
        if sub_end:
            halo_text(x, y + 17, sub, 12.5, "#aab3cc", "400", "end")
        else:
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


def job_row(x, y, status, name, note):
    """One Cloud Run Job: status dot, job name, what it does."""
    col = STATUS[status][1]
    dash = ' stroke-dasharray="2 2"' if status == "wip" else ""
    fill = col if status != "wip" else "none"
    add(f'<circle cx="{x + 6}" cy="{y - 5}" r="6" fill="{fill}" stroke="{col}" stroke-width="1.8"{dash}/>')
    text(x + 20, y, name, 14.5, "#ffffff", "600")
    text(x + 20 + len(name) * 8.1, y, note, 13.5, "#aab3cc")


# ---------------------------------------------------------------- canvas
add(f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
    f'font-family="{FONT}">')
markers = "\n".join(
    f'<marker id="arr_{k}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="14" markerHeight="14" '
    f'markerUnits="userSpaceOnUse" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{v[1]}"/></marker>'
    for k, v in STATUS.items())
add(f"""<defs>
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
{markers}
</defs>""")
add(f'<rect width="{W}" height="{H}" fill="url(#bg)"/>')
add(f'<rect width="{W}" height="{H}" fill="url(#dots)"/>')

# ---------------------------------------------------------------- title + legend
text(60, 78, "Insiders Sell, Funds Buy · Pipeline", 36, "#ffffff", "700")
text(60, 114, "Status on Dec 6: sync and app on Cloud Run; 13F Gold official run from main; "
     "backtest ran on it; live poller paused.", 17.5, "#9aa4c0")
# Legend: colour = status, on boxes, Cloud Run job dots and lines alike.
for i, (k, (x, y)) in enumerate(zip(STATUS, [(1330, 62), (1600, 62), (1330, 100), (1600, 100)])):
    dash = f' stroke-dasharray="{LINE_DASH[k]}"' if LINE_DASH[k] else ""
    add(f'<line x1="{x}" y1="{y - 4}" x2="{x + 42}" y2="{y - 4}" stroke="{STATUS[k][1]}" '
        f'stroke-width="3.2"{dash} stroke-linecap="round"/>')
    chip(x + 54, y, k, anchor="start")

# ---------------------------------------------------------------- regions
region(350, 170, 750, 670, "Google Cloud · us-central1", "#c0567a")
region(1135, 170, 465, 830, "Snowflake on AWS · us-east-2", "#5aa9e6")
add('<ellipse cx="1367" cy="590" rx="230" ry="230" fill="url(#spot)"/>')
add('<ellipse cx="545" cy="625" rx="150" ry="110" fill="url(#spotPink)"/>')

# ---------------------------------------------------------------- links (under icons)
# Numbers = rows of the line table in docs/architecture/README.md. Keep the two in step.
link("M262,590 L450,590", "local")                                           # 1 SEC -> raw/
link("M206,806 C300,790 400,700 458,630", "local")                           # 3 id_map -> staged/id_map/
link("M205,470 C215,385 330,392 486,394", "paused")                          # 4 feed -> form4-poll
link("M592,540 L566,466", "cloud")                                           # 5 raw/form345 -> load-dataset
link("M602,398 L864,398", "cloud", main=True)                                # 6 Cloud Run -> ops
link("M994,398 C1090,398 1130,640 1214,690", "cloud")                        # 7 Cloud SQL -> RAW.CLOUDSQL_*
link("M638,620 L1060,620 C1130,620 1160,695 1214,700", "cloud", main=True)    # 8 staged/ -> RAW
link("M1555,272 L1578,300 L1578,680 L1512,698", "cloud")                     # 9 Marketplace -> RAW
link("M626,640 C760,690 990,740 1012,846", "cloud")                          # 10 staged/13f -> Bronze
link("M962,866 C900,790 760,750 634,676", "cloud")                           # 11 Gold -> gold/
link("M634,656 L1040,656 C1110,656 1150,712 1214,712", "cloud")               # 12 gold/ -> RAW/STAGING
link("M1322,404 L1262,306", "cloud")                                         # 13 MART -> backtest
link("M1510,450 C1590,446 1640,405 1706,392", "cloud")                       # 14 MART -> Streamlit
link("M1505,466 C1600,490 1640,740 1708,758", "local")                       # 15 MART -> MCP

# ---------------------------------------------------------------- SEC EDGAR
for (x, y, r, o) in [(60, 170, -14, .45), (112, 205, 9, .35), (172, 160, -4, .55), (232, 190, 16, .4),
                     (82, 255, 6, .5), (150, 240, -18, .4), (212, 262, 4, .3), (58, 322, -8, .35),
                     (124, 300, 14, .45), (40, 385, -3, .3), (100, 372, 10, .4)]:
    doc(x, y, 22, 28, r, None, o)
doc(110, 478, 74, 94, -10, None)
doc(140, 492, 74, 94, 3, None)
doc(170, 506, 74, 94, 12, "SEC", fs=17)
text(170, 645, "SEC EDGAR", 23, "#ffffff", "700", "middle")
text(170, 671, "Form 3/4/5 · 13F · FSN", 15, "#aab3cc", "400", "middle")
text(170, 693, "bulk zips + live Form 4 feed", 15, "#aab3cc", "400", "middle")
text(170, 715, "public · free", 15, "#7f89a8", "400", "middle")

# ---------------------------------------------------------------- id_map
add('<circle cx="170" cy="820" r="34" fill="#2a2f66" stroke="#7fa6ff" stroke-width="2"/>')
text(170, 827, "ID", 20, "#d6e2ff", "800", "middle")
text(170, 882, "id_map", 19, "#ffffff", "700", "middle")
text(170, 905, "CUSIP → CIK → ticker", 15, "#aab3cc", "400", "middle")
text(170, 925, "OpenFIGI + SEC filings", 13.5, "#7f89a8", "400", "middle")
chip(170, 958, "local", "built on a laptop")

# ---------------------------------------------------------------- Cloud Storage (bucket)
add('<path d="M450,560 L470,676 Q545,704 620,676 L640,560 Z" fill="url(#maroon)" stroke="#e07592" stroke-width="2"/>')
add('<ellipse cx="545" cy="560" rx="95" ry="24" fill="#2b1430" stroke="#e07592" stroke-width="2"/>')
add('<g fill="#d7e6ff" filter="url(#glow)"><circle cx="525" cy="549" r="14"/><circle cx="547" cy="540" r="19"/>'
    '<circle cx="569" cy="550" r="13"/><rect x="512" y="548" width="70" height="13" rx="6.5"/></g>')
for (yy, name) in [(590, "raw/"), (620, "staged/"), (650, "gold/")]:
    add(f'<rect x="512" y="{yy - 11}" width="86" height="22" rx="11" fill="#2b1430" stroke="#e07592" '
        f'stroke-width="1.2" opacity="0.95"/>')
    text(555, yy + 4.5, name, 13.5, "#ffd7e1", "700", "middle")
# line 2 (sec_stage.py): raw/ -> staged/ inside the bucket; its label is under the bucket
link("M506,592 C490,598 490,614 504,619", "local")
text(545, 732, "Cloud Storage · landing zone", 21, "#ffffff", "700", "middle")
tag(545, 758, 2, "sec_stage.py · zip → gzip TSV", "local", anchor="middle")
chip(545, 792, "cloud", "50.4 GB raw (Nov 24)")

# ---------------------------------------------------------------- Cloud Run (jobs)
text(392, 220, "Cloud Run Jobs · Form 4 ingest + sync", 21, "#ffffff", "700")
job_row(392, 250, "paused", "form4-poll", "feed every 5 min")
job_row(392, 274, "cloud", "form4-load-dataset", "history, 7 tasks")
job_row(392, 298, "wip", "form4-backfill", "daily index · not deployed")
job_row(392, 322, "cloud", "cloudsql-sync", "line 7 · by hand, no schedule")
cx, cy, w, h, t = 545, 388, 52, 26, 46
poly([(cx - w, cy), (cx, cy + h), (cx, cy + h + t), (cx - w, cy + t)], "#7a2342", "#e07592", 1.3)
poly([(cx, cy + h), (cx + w, cy), (cx + w, cy + t), (cx, cy + h + t)], "#5c1a33", "#e07592", 1.3)
poly([(cx, cy - h), (cx + w, cy), (cx, cy + h), (cx - w, cy)], "#b23a62", "#e07592", 1.5)
add(f'<ellipse cx="{cx}" cy="{cy}" rx="22" ry="11" fill="#ff8fb0" filter="url(#glow)"/>')
poly([(cx - 36, cy + 27), (cx - 20, cy + 43), (cx - 36, cy + 49)], "#ff9fbc", op=0.85)

# ---------------------------------------------------------------- Cloud SQL (cylinder)
text(930, 220, "Cloud SQL · OLTP", 21, "#ffffff", "700", "middle")
text(930, 245, "MySQL · 3NF, one row per filing", 14.5, "#aab3cc", "400", "middle")
text(930, 267, "1.81M Form 3/4/5 filings, 2017Q1–2025Q4", 14.5, "#aab3cc", "400", "middle")
chip(930, 300, "cloud", "+ 317 live")
for dcy in (362, 388, 414):
    add(f'<path d="M870,{dcy} L870,{dcy + 20} A60,17 0 0 0 990,{dcy + 20} L990,{dcy} Z" fill="#5e1a33" '
        f'stroke="#e07592" stroke-width="1.3"/>')
    add(f'<ellipse cx="930" cy="{dcy}" rx="60" ry="17" fill="#a8345c" stroke="#e07592" stroke-width="1.5"/>')
    add(f'<circle cx="886" cy="{dcy + 18}" r="3" fill="#ff8fb0"/>')
add('<ellipse cx="930" cy="362" rx="30" ry="8" fill="#ff8fb0" opacity="0.8" filter="url(#glow)"/>')

# ---------------------------------------------------------------- Databricks (Bronze/Silver/Gold)
plate(1000, 940, 60, 9, "#b87a4b", "#8a5534", "#6e4329", "#e2a679", 0.7)
plate(1000, 915, 60, 9, "#aab4c6", "#7f899c", "#667083", "#dfe6f2", 0.7)
plate(1000, 890, 60, 9, "#e0b84e", "#b08a2e", "#8c6d22", "#ffe08a", 0.75)
text(920, 897, "Databricks · 13F lakehouse", 21, "#ffffff", "700", "end")
text(920, 921, "Bronze raw Delta → Silver cleaned → Gold", 14.5, "#aab3cc", "400", "end")
chip(920, 954, "cloud", "official run from main · Dec 6", anchor="end")
text(920, 984, "Free Edition · RUN_ID 20261206T191043Z · rows MATCH", 14, "#7f89a8", "400", "end")

# ---------------------------------------------------------------- Snowflake stack
SX = 1367
plate(SX, 690, 140, 16, "#b87a4b", "#8a5534", "#6e4329", "#e2a679", 0.9)
plate(SX, 570, 140, 16, "#aab4c6", "#7f899c", "#667083", "#e6ecf7", 0.9)
plate(SX, 450, 140, 16, "#e0b84e", "#b08a2e", "#8c6d22", "#ffe08a", 0.92)
for (y, name, sub, by) in [(690, "RAW", "rows as loaded", "loaded by 01, 04, 10 + sync"),
                           (570, "STAGING", "typed · deduped", "built by 02_staging"),
                           (450, "MART", "star schema · 2×2 signals", "built by 05_mart, 06")]:
    text(SX, y - 8, name, 21, "#151935", "800", "middle", 'letter-spacing="1.5"')
    text(SX, y + 12, sub, 13.5, "#20254a", "700", "middle")
    text(SX, y + 29, by, 12, "#2a3060", "600", "middle")
# Backtest: 11_backtest.sql builds MART.BACKTEST_EVENT and MART.EVENT_RETURN, 12 reports the 2x2.
# Ran in Snowflake on Dec 6 on the official Gold with signals.yaml v6 (CLO-72); code on main since PR #56.
add('<rect x="1150" y="212" width="190" height="92" rx="14" fill="#18224f" stroke="#3ecf8e" '
    'stroke-width="1.6"/>')
text(1245, 238, "Backtest 2018Q1–2025Q3", 14, "#ffffff", "700", "middle")
text(1245, 259, "excess return by 2×2 cell", 12.5, "#aab3cc", "400", "middle")
chip(1245, 288, "cloud")
# Marketplace prices: a Snowflake share; RAW.PRICE_SNAPSHOT copies the rows a run needs, with snapshot_date
mx, my, mw, mh, mt = 1555, 240, 28, 14, 26
poly([(mx - mw, my), (mx, my + mh), (mx, my + mh + mt), (mx - mw, my + mt)], "#1f4c73", "#5fd0ff", 1.2)
poly([(mx, my + mh), (mx + mw, my), (mx + mw, my + mt), (mx, my + mh + mt)], "#173a59", "#5fd0ff", 1.2)
poly([(mx, my - mh), (mx + mw, my), (mx, my + mh), (mx - mw, my)], "#2f7fb8", "#5fd0ff", 1.4)
add(f'<ellipse cx="{mx}" cy="{my}" rx="12" ry="6" fill="#9fe6ff" filter="url(#glow)"/>')
text(1518, 238, "Marketplace prices", 16, "#ffffff", "700", "end")
text(1518, 259, "Snowflake share", 14, "#aab3cc", "400", "end")
# OPS: 07 reconciliation (latest batch Dec 6) and the Form 4 three-way check (CLO-68, Nov 30)
add(f'<line x1="{SX}" y1="779" x2="{SX}" y2="797" stroke="#5aa9e6" stroke-width="2" stroke-dasharray="2 4"/>')
add('<rect x="1170" y="798" width="394" height="84" rx="14" fill="#18224f" stroke="#5aa9e6" stroke-width="1.6"/>')
text(SX, 823, "OPS · prove the numbers (07, 15)", 16, "#ffffff", "700", "middle")
text(SX, 845, "07: 2,031 checks file → RAW → STAGING → MART (Dec 6)", 13, "#aab3cc", "400", "middle")
text(SX, 865, "Form 4 three-way SEC → Cloud SQL → Snowflake: 648 MATCH", 13, "#aab3cc", "400", "middle")
snowflake(1222, 921, 15, "#7cc8ff")
text(1380, 928, "Snowflake · warehouse", 21, "#ffffff", "700", "middle")
chip(SX, 962, "cloud", "SQL files run with snow CLI")

# ---------------------------------------------------------------- Streamlit (monitor)
region(1652, 246, 246, 308, "GCP · Cloud Run", "#c0567a")  # the app runs on Cloud Run since Dec 6
add('<g transform="translate(1700,292) skewY(-9.5)">')
add('<rect x="0" y="0" width="144" height="104" rx="6" fill="#20285a" stroke="#7fa6ff" stroke-width="2"/>')
add('<rect x="0" y="0" width="144" height="15" rx="6" fill="#33408a"/>')
add('<circle cx="10" cy="7.5" r="3" fill="#ff6b93"/>')
for i, hgt in enumerate([26, 40, 18, 50, 34]):
    add(f'<rect x="{12 + i * 12}" y="{92 - hgt}" width="8" height="{hgt}" fill="#e0b84e" opacity="0.9"/>')
add('<polyline points="78,80 92,64 104,72 118,44 132,52" fill="none" stroke="#ff6b93" stroke-width="2.5"/>')
add('<circle cx="118" cy="30" r="9" fill="none" stroke="#5fd0ff" stroke-width="4" stroke-dasharray="40 17"/>')
add('</g>')
poly([(1762, 386), (1784, 382), (1788, 404), (1758, 409)], "#33408a", "#7fa6ff", 1.2)
text(1772, 448, "Streamlit app", 23, "#ffffff", "700", "middle")
text(1772, 472, "flagged companies · timeline", 15, "#aab3cc", "400", "middle")
text(1772, 494, "Cloud Run service", 15, "#aab3cc", "400", "middle")
chip(1772, 527, "cloud", "since Dec 6")

# ---------------------------------------------------------------- Claude + MCP
add('<circle cx="1765" cy="760" r="50" fill="#262b62" stroke="#7fa6ff" stroke-width="2"/>')
add('<rect x="1736" y="736" width="58" height="38" rx="12" fill="#8f7bff"/>')
poly([(1747, 772), (1741, 788), (1761, 774)], "#8f7bff")
for dx in (-14, 0, 14):
    add(f'<circle cx="{1765 + dx}" cy="755" r="4" fill="#ffffff"/>')
text(1765, 840, "Claude + MCP", 23, "#ffffff", "700", "middle")
text(1765, 864, "questions in plain English", 15, "#aab3cc", "400", "middle")
text(1765, 886, "read-only tools over MART", 15, "#aab3cc", "400", "middle")
chip(1765, 918, "local", "stdio server")

# ---------------------------------------------------------------- line labels
tag(262, 557, 1, "sec_download.py → raw/", "local", sub="laptop · launchd daily")
tag(214, 762, 3, "id_map CSV", "local", sub="uploaded by hand")
tag(226, 360, 4, "Atom feed · form4-poll", "paused", sub="ran Dec 1 ~5 h, paused")
tag(604, 506, 5, "zips in raw/form345/", "cloud", sub="load_dataset.py · Nov 30")
tag(612, 384, 6, "load.py → ops", "cloud")
tag(1088, 520, 7, "cloudsql_to_snowflake.py", "cloud", sub="Cloud Run Job · by hand, no schedule", anchor="end",
    sub_end=True)
tag(820, 607, 8, "01_raw_copy.sql · stage + COPY", "cloud", anchor="middle")
tag(1568, 330, 9, "04_price_snapshot.sql", "cloud", anchor="end")
tag(958, 776, 10, "staged/13f → Bronze", "cloud", sub="spark/01 → 02 → 03")
tag(938, 862, 11, "Gold Parquet: spark/04_publish_gold.py", "cloud", anchor="end")
tag(905, 680, 12, "10_gold_publish.sql", "cloud", anchor="middle")
tag(1272, 352, 13, "11_backtest → 12", "cloud", sub="Dec 6 · v6 · on main", anchor="end",
    sub_end=True)
tag(1512, 425, 14, "app/", "cloud")
tag(1640, 600, 15, "mcp/server.py", "local", sub="AGENT role")

# ---------------------------------------------------------------- footer
add('<line x1="60" y1="1018" x2="1860" y2="1018" stroke="#2c3463" stroke-width="1"/>')
text(60, 1050, "ADSP 31011 · Team 6 · v3.2, Dec 6 · lines 1–15 and status evidence: docs/architecture/README.md",
     15.5, "#7f89a8")
text(1860, 1050, "GitHub: one repo · CI on every PR (ruff · pytest · gitleaks)", 15.5, "#7f89a8", "400", "end")

add("</svg>")
Path(sys.argv[1]).write_text("\n".join(out), encoding="utf-8")
print("wrote", sys.argv[1])
