"""Monthly refresh for the Resale Price Simple Explorer.

Downloads HDB resale transactions from data.gov.sg, keeps the latest 12
complete months, and writes the two data files the web page reads:

  data/resale-simple.json   prices by town, flat type, month and street
  data/blocks-simple.json   prices by block, with map locations

Block locations are cached in data/geocode.json. Blocks not seen before
are looked up on OneMap, and a result is only accepted when both the block
number and the street name match.

Run:  python scripts/refresh.py
"""
import csv, io, json, math, os, re, string, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from statistics import median

DATASET = "d_8b84c4ee58e3cfc0ece0d773c8ca6abc"  # Resale flat prices, Jan 2017 onwards
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
UA = {"User-Agent": "hdb-resale-data-refresh/1.0"}

TYPES = ["1-room", "2-room", "3-room", "4-room", "5-room", "Executive", "Multi-generation"]
TYPE_OF = {"1 ROOM": 0, "2 ROOM": 1, "3 ROOM": 2, "4 ROOM": 3, "5 ROOM": 4, "EXECUTIVE": 5,
           "MULTI-GENERATION": 6, "MULTI GENERATION": 6}


def get(url, tries=5):
    for a in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r:
                return r.read()
        except Exception as e:
            if a == tries - 1:
                raise
            print(f"  retry {a + 1} after error: {e}", file=sys.stderr)
            time.sleep(5 * (a + 1))


def download_csv():
    base = f"https://api-open.data.gov.sg/v1/public/api/datasets/{DATASET}"
    get(base + "/initiate-download")
    for _ in range(30):
        time.sleep(4)
        d = json.loads(get(base + "/poll-download"))["data"]
        if d.get("status") == "DOWNLOAD_SUCCESS" and d.get("url"):
            return get(d["url"]).decode("utf-8")
    raise RuntimeError("data.gov.sg did not provide a download link")


def pct(sorted_vals, q):
    """Linear-interpolated percentile (same method as pandas' default)."""
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = (n - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, n - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


# ---------- OneMap lookups for new blocks ----------
ABBR = {"AVE": "AVENUE", "ST": "STREET", "RD": "ROAD", "DR": "DRIVE", "CRES": "CRESCENT", "CL": "CLOSE",
        "PL": "PLACE", "PK": "PARK", "NTH": "NORTH", "STH": "SOUTH", "UPP": "UPPER", "LOR": "LORONG",
        "JLN": "JALAN", "KG": "KAMPONG", "TG": "TANJONG", "BT": "BUKIT", "C'WEALTH": "COMMONWEALTH",
        "CTRL": "CENTRAL", "CTR": "CENTRE", "HTS": "HEIGHTS", "TER": "TERRACE", "GDNS": "GARDENS",
        "MKT": "MARKET", "MT": "MOUNT", "SQ": "SQUARE", "LK": "LINK", "BLVD": "BOULEVARD", "HWY": "HIGHWAY",
        "GRN": "GREEN", "VW": "VIEW", "ST.": "SAINT"}
expand = lambda s: " ".join(ABBR.get(w, w) for w in s.split())
norm = lambda s: re.sub(r"[^A-Z0-9]", "", s.upper())


class AuthError(Exception):
    pass


_TOKEN = None


def onemap_token():
    """Log in to OneMap with the ONEMAP_EMAIL / ONEMAP_PASSWORD secrets (token lasts 3 days)."""
    global _TOKEN
    if _TOKEN is None:
        email, pw = os.environ.get("ONEMAP_EMAIL", "").strip(), os.environ.get("ONEMAP_PASSWORD", "").strip()
        if not email or not pw:
            raise AuthError("ONEMAP_EMAIL / ONEMAP_PASSWORD not set")
        req = urllib.request.Request("https://www.onemap.gov.sg/api/auth/post/getToken",
                                     data=json.dumps({"email": email, "password": pw}).encode(),
                                     headers=dict(UA, **{"Content-Type": "application/json"}), method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                _TOKEN = json.load(r)["access_token"]
        except Exception as e:
            raise AuthError(f"OneMap login failed: {e}")
    return _TOKEN


def onemap_lookup(blk, street):
    headers = dict(UA, **{"Authorization": onemap_token()})
    want = norm(expand(street))
    num = (re.match(r"\d+", blk) or re.match(r".*", blk)).group()[-3:].zfill(3)
    best = None
    for text in (f"{blk} {expand(street)}", f"{blk} {street}"):
        url = "https://www.onemap.gov.sg/api/common/elastic/search?" + urllib.parse.urlencode(
            {"searchVal": text, "returnGeom": "Y", "getAddrDetails": "Y", "pageNum": 1})
        try:
            time.sleep(0.3)
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
                res = json.load(r).get("results", [])
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise AuthError(f"OneMap refused the login token ({e.code})")
            print(f"  OneMap error for {blk} {street}: {e}", file=sys.stderr)
            continue
        except Exception as e:
            print(f"  OneMap error for {blk} {street}: {e}", file=sys.stderr)
            continue
        for x in res:
            if x.get("BLK_NO", "").upper() != blk.upper() or norm(x.get("ROAD_NAME", "")) != want:
                continue
            score = 2 if x.get("POSTAL", "")[-3:] == num else 1
            if not best or score > best[0]:
                best = (score, x)
        if best and best[0] == 2:
            break
    if not best:
        return None
    x = best[1]
    pc = x.get("POSTAL")
    return [round(float(x["LATITUDE"]), 6), round(float(x["LONGITUDE"]), 6), None if pc in (None, "", "NIL") else pc]


def main():
    sgt = datetime.now(timezone.utc) + timedelta(hours=8)
    this_month = sgt.strftime("%Y-%m")
    print(f"Downloading resale data (today in Singapore: {sgt:%Y-%m-%d}) ...")
    rows = list(csv.DictReader(io.StringIO(download_csv())))
    print(f"  {len(rows):,} transactions since 2017")

    # latest 12 COMPLETE months: exclude the current calendar month in Singapore
    months = sorted({r["month"] for r in rows if r["month"] < this_month})
    window = months[-12:]
    if len(window) < 12:
        raise RuntimeError("fewer than 12 complete months in the data")
    keep = set(window)
    rows = [r for r in rows if r["month"] in keep]
    print(f"  window {window[0]} to {window[-1]}: {len(rows):,} transactions")

    # ---------- block locations ----------
    gpath = os.path.join(DATA, "geocode.json")
    geo = json.load(open(gpath)) if os.path.exists(gpath) else {}
    new_keys = sorted({f"{r['block']}|{r['street_name']}" for r in rows} - set(geo))
    print(f"  {len(new_keys)} block(s) not seen before")
    for k in new_keys:
        blk, st = k.split("|", 1)
        try:
            geo[k] = onemap_lookup(blk, st)
        except AuthError as e:
            # leave the remaining new blocks uncached so they are retried next month
            print(f"  WARNING: {e}. {len(new_keys) - new_keys.index(k)} new block(s) left off the map this month.", file=sys.stderr)
            break
        print(f"    {k} -> {geo[k]}")
    json.dump(geo, open(gpath, "w"), separators=(",", ":"), sort_keys=True)

    # ---------- shape rows ----------
    tx = []
    for r in rows:
        t = TYPE_OF.get(r["flat_type"].upper())
        if t is None:
            continue
        tx.append({"town": r["town"].title(), "type": t, "street": string.capwords(r["street_name"].lower()),
                   "key": f"{r['block']}|{r['street_name']}", "block": r["block"], "m": window.index(r["month"]),
                   "price": float(r["resale_price"]), "sqm": float(r["floor_area_sqm"])})
    towns = sorted({x["town"] for x in tx})
    streets = sorted({x["street"] for x in tx})
    ti = {t: i for i, t in enumerate(towns)}
    si = {s: i for i, s in enumerate(streets)}

    def group(keyf):
        g = {}
        for x in tx:
            g.setdefault(keyf(x), []).append(x)
        return g

    def stats(xs):
        p = sorted(x["price"] for x in xs)
        return len(p), int(p[0]), round(pct(p, .25)), round(median(p)), round(pct(p, .75)), int(p[-1]), round(median(x["sqm"] for x in xs))

    monthly = []
    for (t, m, ty), xs in sorted(group(lambda x: (x["town"], x["m"], x["type"])).items()):
        n, mn, p25, med, p75, mx, sqm = stats(xs)
        monthly.append([ti[t], m, ty, n, mn, p25, med, p75, mx, sqm])
    period = []
    for (t, ty), xs in sorted(group(lambda x: (x["town"], x["type"])).items()):
        n, mn, _, med, _, mx, sqm = stats(xs)
        period.append([ti[t], ty, n, mn, med, mx, sqm])
    street = []
    for (t, ty, s), xs in sorted(group(lambda x: (x["town"], x["type"], x["street"])).items()):
        n, mn, _, med, _, mx, _ = stats(xs)
        street.append([ti[t], ty, si[s], n, mn, med, mx])

    out = {"generated": sgt.strftime("%Y-%m-%d"), "from": window[0], "to": window[-1], "months": window,
           "total": len(tx), "towns": towns, "types": TYPES, "streets": streets,
           "monthly": monthly, "period": period, "street": street}
    json.dump(out, open(os.path.join(DATA, "resale-simple.json"), "w"), separators=(",", ":"))

    # ---------- block map data (whole 12-month period) ----------
    blocks, bi, mapped = [], {}, 0
    for x in tx:
        k = x["key"]
        if k not in bi and geo.get(k):
            lat, lon, pc = geo[k]
            bi[k] = len(blocks)
            blocks.append([lat, lon, x["block"], si[x["street"]], ti[x["town"]], pc])
    brow, by = [], []
    for (k, ty), xs in sorted(group(lambda x: (x["key"], x["type"])).items(), key=lambda kv: (bi.get(kv[0][0], -1), kv[0][1])):
        if k not in bi:
            continue
        n, mn, _, med, _, mx, sqm = stats(xs)
        brow.append([bi[k], 0, ty, n, med, mn, mx, sqm])
        mapped += n
    for k, xs in sorted(group(lambda x: x["key"]).items(), key=lambda kv: bi.get(kv[0], -1)):
        if k in bi:
            by.append([bi[k], 0, len(xs), round(median(x["price"] / x["sqm"] for x in xs))])
    json.dump({"base": 0, "blocks": blocks, "rows": brow, "by": by, "tx_mapped": mapped, "tx_total": len(tx)},
              open(os.path.join(DATA, "blocks-simple.json"), "w"), separators=(",", ":"))
    print(f"Done: {len(towns)} towns, {len(blocks):,} blocks on the map, {mapped:,}/{len(tx):,} transactions mapped")


if __name__ == "__main__":
    main()
