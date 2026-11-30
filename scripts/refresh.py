"""Monthly refresh for the HDB resale price explorers.

1. Downloads HDB resale transactions since Jan 2017 from data.gov.sg and
   saves them, one compressed file per month, in data/raw/monthly/.
   Older transactions (1990-2016) are saved once in data/raw/*.csv.gz.
2. Builds the data the web pages read:
   data/full/summary.json         every town, year and flat type since 1990
   data/full/towns/<town>.json    streets and block map for one town
   data/resale-simple.json        latest 12 complete months (simple page)
   data/blocks-simple.json        block map for the latest 12 months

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



def write_gz_csv(path, header, rows):
    """Deterministic gzip (no timestamp) so an unchanged month gives identical bytes."""
    import gzip
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    data = buf.getvalue().encode("utf-8")
    if os.path.exists(path):
        with gzip.open(path, "rb") as f:
            if f.read() == data:
                return False
    with open(path, "wb") as fo, gzip.GzipFile(filename="", mode="wb", fileobj=fo, mtime=0, compresslevel=9) as gz:
        gz.write(data)
    return True


def slug(t):
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")


def main():
    import glob
    import pandas as pd
    sgt = datetime.now(timezone.utc) + timedelta(hours=8)
    this_month = sgt.strftime("%Y-%m")
    raw_dir = os.path.join(DATA, "raw")
    mon_dir = os.path.join(raw_dir, "monthly")
    os.makedirs(mon_dir, exist_ok=True)

    # ---------- 1. download and save the latest transactions ----------
    print(f"Downloading resale data since 2017 (today in Singapore: {sgt:%Y-%m-%d}) ...")
    text = download_csv()
    reader = csv.reader(io.StringIO(text))
    header = next(reader)
    mi = header.index("month")
    by_month = {}
    for r in reader:
        if r and r[mi] < this_month:          # complete months only
            by_month.setdefault(r[mi], []).append(r)
    changed = 0
    for m, rs in by_month.items():
        rs.sort()
        changed += write_gz_csv(os.path.join(mon_dir, f"{m}.csv.gz"), header, rs)
    print(f"  {sum(map(len, by_month.values())):,} transactions, {len(by_month)} months ({min(by_month)} to {max(by_month)}); {changed} month file(s) new or updated")

    # ---------- 2. load the full saved history ----------
    cols = ["month", "town", "flat_type", "block", "street_name", "floor_area_sqm", "resale_price"]
    files = sorted(glob.glob(os.path.join(raw_dir, "*.csv.gz"))) + sorted(glob.glob(os.path.join(mon_dir, "*.csv.gz")))
    df = pd.concat([pd.read_csv(f, usecols=cols, dtype=str) for f in files], ignore_index=True)
    df = df[df.month < this_month]
    df["price"] = df.resale_price.astype(float)
    df["sqm"] = df.floor_area_sqm.astype(float)
    df["t"] = df.flat_type.str.upper().map(TYPE_OF)
    df = df[df.t.notna()].copy()
    df["t"] = df.t.astype(int)
    df["town"] = df.town.str.title()
    df["street"] = df.street_name.map(lambda x: string.capwords(x.lower()))
    df["year"] = df.month.str[:4].astype(int)
    df["key"] = df.block + "|" + df.street_name
    print(f"  full history: {len(df):,} transactions, {df.month.min()} to {df.month.max()}")

    # ---------- 3. block locations for map years (2017 onwards) ----------
    gpath = os.path.join(DATA, "geocode.json")
    geo = json.load(open(gpath)) if os.path.exists(gpath) else {}
    recent = df[df.year >= 2017]
    new_keys = sorted(set(recent.key.unique()) - set(geo))
    print(f"  {len(new_keys)} block(s) not seen before")
    for k in new_keys:
        blk, st = k.split("|", 1)
        try:
            geo[k] = onemap_lookup(blk, st)
        except AuthError as e:
            print(f"  WARNING: {e}. {len(new_keys) - new_keys.index(k)} new block(s) left off the map this month.", file=sys.stderr)
            break
        print(f"    {k} -> {geo[k]}")
    json.dump(geo, open(gpath, "w"), separators=(",", ":"), sort_keys=True)

    def agg(d, keys, quart=False):
        g = d.groupby(keys)
        a = g.price.agg(["size", "min", "median", "max"])
        if quart:
            a["p25"] = g.price.quantile(.25)
            a["p75"] = g.price.quantile(.75)
        a["sqm"] = g.sqm.median()
        return a

    # ---------- 4. full-history explorer ----------
    towns = sorted(df.town.unique())
    ti = {t: i for i, t in enumerate(towns)}
    full_dir = os.path.join(DATA, "full")
    town_dir = os.path.join(full_dir, "towns")
    os.makedirs(town_dir, exist_ok=True)
    yearly = [[ti[t], int(y), int(ty), int(r["size"]), int(r["min"]), round(r.p25), round(r["median"]), round(r.p75), int(r["max"]), round(r.sqm)]
              for (t, y, ty), r in agg(df, ["town", "year", "t"], quart=True).iterrows()]
    summary = {"generated": sgt.strftime("%Y-%m-%d"), "from": df.month.min(), "to": df.month.max(), "total": int(len(df)),
               "towns": towns, "types": TYPES, "streetCount": int(df.street.nunique()), "mapFrom": 2017,
               "townFiles": {t: slug(t) for t in towns}, "yearly": yearly}
    json.dump(summary, open(os.path.join(full_dir, "summary.json"), "w"), separators=(",", ":"))
    for t in towns:
        d = df[df.town == t]
        streets = sorted(d.street.unique())
        si = {s: i for i, s in enumerate(streets)}
        street_rows = [[int(y), int(ty), si[s], int(r["size"]), int(r["min"]), round(r["median"]), int(r["max"])]
                       for (y, ty, s), r in agg(d, ["year", "t", "street"]).iterrows()]
        dr = d[d.year >= 2017]
        blocks, bi = [], {}
        for k, blk, s in dr[["key", "block", "street"]].drop_duplicates("key").itertuples(index=False):
            if geo.get(k):
                lat, lon, pc = geo[k]
                bi[k] = len(blocks)
                blocks.append([lat, lon, blk, si[s], pc])
        dm = dr[dr.key.isin(bi)]
        rows = [[bi[k], int(y) - 2017, int(ty), int(r["size"]), round(r["median"]), int(r["min"]), int(r["max"]), round(r.sqm)]
                for (k, y, ty), r in agg(dm, ["key", "year", "t"]).iterrows()]
        psm = (dm.price / dm.sqm).groupby([dm.key, dm.year])
        by = [[bi[k], int(y) - 2017, int(n), round(v)] for ((k, y), v), n in zip(psm.median().items(), psm.size())]
        json.dump({"town": t, "streets": streets, "street": street_rows, "blocks": blocks, "rows": rows, "by": by},
                  open(os.path.join(town_dir, slug(t) + ".json"), "w"), separators=(",", ":"))
    print(f"  full explorer: {len(towns)} towns, {len(yearly):,} town/year/type rows")

    # ---------- 5. latest-12-month simple explorer ----------
    window = sorted(df.month.unique())[-12:]
    w = df[df.month.isin(window)].copy()
    w["m"] = w.month.map({m: i for i, m in enumerate(window)})
    wt = sorted(w.town.unique()); wti = {t: i for i, t in enumerate(wt)}
    ws = sorted(w.street.unique()); wsi = {s: i for i, s in enumerate(ws)}
    simple = {"generated": sgt.strftime("%Y-%m-%d"), "from": window[0], "to": window[-1], "months": window, "total": int(len(w)),
              "towns": wt, "types": TYPES, "streets": ws,
              "monthly": [[wti[t], int(m), int(ty), int(r["size"]), int(r["min"]), round(r.p25), round(r["median"]), round(r.p75), int(r["max"]), round(r.sqm)]
                          for (t, m, ty), r in agg(w, ["town", "m", "t"], quart=True).iterrows()],
              "period": [[wti[t], int(ty), int(r["size"]), int(r["min"]), round(r["median"]), int(r["max"]), round(r.sqm)]
                         for (t, ty), r in agg(w, ["town", "t"]).iterrows()],
              "street": [[wti[t], int(ty), wsi[s], int(r["size"]), int(r["min"]), round(r["median"]), int(r["max"])]
                         for (t, ty, s), r in agg(w, ["town", "t", "street"]).iterrows()]}
    json.dump(simple, open(os.path.join(DATA, "resale-simple.json"), "w"), separators=(",", ":"))
    blocks, bi = [], {}
    for k, blk, s, t in w[["key", "block", "street", "town"]].drop_duplicates("key").itertuples(index=False):
        if geo.get(k):
            lat, lon, pc = geo[k]
            bi[k] = len(blocks)
            blocks.append([lat, lon, blk, wsi[s], wti[t], pc])
    wm = w[w.key.isin(bi)]
    brows = [[bi[k], 0, int(ty), int(r["size"]), round(r["median"]), int(r["min"]), int(r["max"]), round(r.sqm)]
             for (k, ty), r in agg(wm, ["key", "t"]).iterrows()]
    psm = (wm.price / wm.sqm).groupby(wm.key)
    by = [[bi[k], 0, int(n), round(v)] for (k, v), n in zip(psm.median().items(), psm.size())]
    json.dump({"base": 0, "blocks": blocks, "rows": brows, "by": by, "tx_mapped": int(len(wm)), "tx_total": int(len(w))},
              open(os.path.join(DATA, "blocks-simple.json"), "w"), separators=(",", ":"))
    print(f"  simple explorer: {window[0]} to {window[-1]}, {len(w):,} transactions, {len(wm):,} on the map")
    print("Done.")


if __name__ == "__main__":
    main()
