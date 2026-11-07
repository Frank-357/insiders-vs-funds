"""CLO-48 step 1: download latest 13F data set + SEC company_tickers_exchange.json."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import DATA_DIR, SecSession  # noqa: E402

OUT = DATA_DIR / "clo48"
OUT.mkdir(parents=True, exist_ok=True)
PAGE = "https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets"


def main():
    sec = SecSession()
    html = sec.get(PAGE).text
    links = sorted(set(re.findall(r'href="([^"]+\.zip)"', html)))
    links = [l for l in links if "13f" in l.lower()]
    # Newer files are named like 01jun2026-31aug2026_form13f.zip; order by end date.
    def end_key(l):
        m = re.search(r"-(\d{2})([a-z]{3})(\d{4})_form13f", l)
        if m:
            mon = "janfebmaraprmayjunjulaugsepoctnovdec".index(m.group(2)) // 3 + 1
            return (int(m.group(3)), mon, int(m.group(1)))
        m = re.search(r"(\d{4})q(\d)_form13f", l)
        return (int(m.group(1)), int(m.group(2)) * 3, 31) if m else (0, 0, 0)
    links.sort(key=end_key)
    print("found", len(links), "zip links; latest:")
    for l in links[-4:]:
        print("  ", l)
    want = sys.argv[1] if len(sys.argv) > 1 else None
    pick = next((l for l in links if want and want in l), None) or links[-1]
    url = pick if pick.startswith("http") else "https://www.sec.gov" + pick
    dest = OUT / url.rsplit("/", 1)[-1]
    if not dest.exists():
        print("downloading", url)
        r = sec.get(url, stream=True)
        with dest.open("wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    print("13F zip:", dest, dest.stat().st_size // 1_000_000, "MB")

    t = OUT / "company_tickers_exchange.json"
    t.write_bytes(sec.get("https://www.sec.gov/files/company_tickers_exchange.json").content)
    print("tickers:", t, t.stat().st_size // 1000, "KB")


if __name__ == "__main__":
    main()
