# hdb-resale-data

Data for the **Resale Price Simple Explorer**: HDB resale prices for the latest 12 complete months, by town, flat type, month, street and block.

## How it works

- On the 1st of every month (10 am Singapore time), GitHub runs `scripts/refresh.py` (see the **Actions** tab).
- The script downloads resale transactions from data.gov.sg, keeps the latest 12 complete months, and rebuilds:
  - `data/resale-simple.json`: prices by town, flat type, month and street
  - `data/blocks-simple.json`: prices by block, with map locations
- Block locations are saved in `data/geocode.json`. Blocks that appear for the first time are looked up on OneMap, which needs a OneMap login (see below).
- The web page (`index.html`, also pasted into Squarespace) loads these files every time someone opens it, so it always shows the latest data.

## Run it now

**Actions** tab → **Monthly resale data refresh** → **Run workflow**.

## OneMap login (for new blocks on the map)

**Settings** → **Secrets and variables** → **Actions** → **New repository secret**, and add:

- `ONEMAP_EMAIL`: your OneMap account email
- `ONEMAP_PASSWORD`: your OneMap account password

Without these, prices still update every month, but blocks resold for the first time are left off the map until the login is added.

## Live data address

`https://angbinmarist.github.io/hdb-resale-data/` (needs **Settings** → **Pages** → Deploy from branch `main`, folder `/ (root)`).
