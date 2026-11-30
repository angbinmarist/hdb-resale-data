# hdb-resale-data

Data for the **HDB Resale Price Explorer**: every HDB resale transaction since January 1990, kept up to date every month.

## What is saved here

- `data/raw/`: the raw transactions, compressed.
  - `1990-01_to_1999-12.csv.gz` … `2015-01_to_2016-12.csv.gz`: older transactions (fixed).
  - `monthly/YYYY-MM.csv.gz`: one file per month from January 2017, added and refreshed every month.
- `data/full/`: what the full explorer page reads.
  - `summary.json`: every town, year and flat type since 1990.
  - `towns/<town>.json`: streets and block map (2017 onwards) for one town, loaded only when that town is chosen.
- `data/resale-simple.json`, `data/blocks-simple.json`: latest 12 complete months (for `simple.html`).
- `data/geocode.json`: saved map locations of every block.

## How it updates

On the 1st of every month (10 am Singapore time), GitHub runs `scripts/refresh.py` (see the **Actions** tab). It downloads the latest transactions from data.gov.sg, saves any new or changed months in `data/raw/monthly/`, rebuilds the page data from the full saved history, and looks up the map location of any block that appears for the first time. Only complete months are included.

The pages (`index.html` = full explorer, also pasted into Squarespace; `simple.html` = latest 12 months) load the data each time someone opens them, so they always show the latest data.

## Run it now

**Actions** tab → **Monthly resale data refresh** → **Run workflow**.

## OneMap login (for new blocks on the map)

**Settings** → **Secrets and variables** → **Actions** → **New repository secret**, and add:

- `ONEMAP_EMAIL`: your OneMap account email
- `ONEMAP_PASSWORD`: your OneMap account password

Without these, prices still update every month, but blocks resold for the first time are left off the map until the login is added.

## Live address

`https://angbinmarist.github.io/hdb-resale-data/` (needs **Settings** → **Pages** → Deploy from branch `main`, folder `/ (root)`).
