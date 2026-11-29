# Tower Scan data

Map-ready tiles of public FCC data for the **Tower Scan** iOS app by Fresh Coast RF.
The app code lives elsewhere. This repo holds only the build script and the weekly data releases.

## What's in a release

| File | What it is |
|---|---|
| `manifest.json` | Data version, tile list, sizes, SHA-256s, download base URL |
| `tile_<lat>_<lon>.sqlz` | One 2°×2° square of data: raw-DEFLATE-compressed SQLite |
| `index.sqlz` | Nationwide call sign / ASR number → coordinates, for search |
| `areas.sqlz` | Market-area licenses, market → county lists and county outlines |

The app reads `releases/latest/download/manifest.json` and downloads only the tiles for the areas the user searches.

Tile key = `floor(lat / 2)_floor(lon / 2)`. For example, Grand Rapids, MI (42.96, −85.67) is `21_-43`.

## Sources

All public FCC data:

- **ASR**: `r_tower.zip` from <https://data.fcc.gov/download/pub/uls/complete/>.
  RA (registration), CO (coordinates), EN (owner). Constructed and granted structures only.
- **ULS**: `l_LMpriv`, `l_LMcomm`, `l_micro`, `l_cell`, `l_paging`, `l_LMbcast` and `l_coast`, from the same place.
  HD, EN, LO, FR, EM and PA records. Active licenses only. Fixed and temporary-fixed locations only, because mobile and itinerant areas aren't sites.
- **Broadcast**: FCC FM / TV / AM query (`transition.fcc.gov/fcc-bin/{fmq,tvq,amq}`), pipe-delimited output, LIC and STA records only.

Market-area licenses (PCS, AWS, 700 MHz, 3.5 GHz and others) have no transmitter coordinates, so they go into a separate `areas.sqlz` (see `areas.py`): the licenses from `l_market.zip`, which counties make up each market (FCC county cross-reference, PEA workbook), and Census 2017 county outlines. A market is drawn as the union of its counties.

## Field positions (0-based, checked against real files 2026-10-15)

- **LO**:
  - 1 usi
  - 4 call sign
  - 6 location type (F/6/T kept)
  - 7 location class
  - 8 location number
  - 11 address
  - 12 city
  - 14 state
  - 18 ground elevation
  - 19–22 latitude (d, m, s, hemisphere)
  - 23–26 longitude
  - 37 ASR number
  - 38 support structure height
  - 39 overall height
  - 40 structure type
  - 42 location name
- **HD**:
  - 1 usi
  - 4 call sign
  - 5 status (A = active)
  - 6 radio service
  - 8 expiration date
- **EN** (ULS):
  - 1 usi
  - 5 entity type (L = licensee)
  - 7 name
  - 22 FRN
- **FR**:
  - 1 usi
  - 6 location number
  - 8 station class
  - 10 frequency
  - 11 upper frequency
  - 15 output power
  - 16 ERP
  - 20 EIRP
- **EM**:
  - 1 usi
  - 5 location number
  - 7 frequency
  - 9 emission designator
- **PA**:
  - 1 usi
  - 6 path number
  - 7 transmit location
  - 9 receive location
- **RA** (ASR):
  - 1 REG
  - 3 registration number
  - 4 usi
  - 8 status (C/G kept)
  - 12 date constructed
  - 23–25 address, city, state
  - 28 structure height
  - 29 ground elevation
  - 30 overall height AGL
  - 31 overall height AMSL
  - 32 structure type
  - 34 FAA study number
- **CO** (ASR):
  - 4 usi
  - 5 coordinate type (T)
  - 6–9 latitude
  - 11–14 longitude
- **EN** (ASR):
  - 4 usi
  - 5 entity type (O = owner)
  - 9 name
  - 24 FRN
- **fmq / tvq**:
  - 1 call sign
  - 2 frequency
  - 3 service
  - 4 channel
  - 9 status
  - 14 ERP
  - 16 HAAT
  - 18 facility ID
  - 19–26 coordinates
  - 27 licensee
  - 35 ASR number

## Phone contacts (`contact` table in each tile)

Public phone numbers for the people who can switch a transmitter off or answer for a tower. **Organizations only:**
individuals' numbers are never published.

| `kind` | `ref` | `label` | Source |
|---|---|---|---|
| `owner` | ASR number | owner name | ASR `EN` record, phone at 14 |
| `control` | ULS usi | control point "City, ST" | ULS `CP` record (1 usi, 8 city, 9 state, 10 phone) |
| `licensee` | ULS usi | licensee name | ULS `EN` record, phone at 12 |

- `phone` is 10 digits, no punctuation. Placeholders (0000000000, 1111111111) and numbers with area codes starting 0 or 1 are dropped.
- **Who counts as an organization** (`is_organization` in `build_db.py`): the applicant type isn't `I` (individual) and there is no
  first or last name on the record. A blank type code is only trusted when the name reads like a business or agency (INC, LLC, COUNTY, ...).
  An individual's own license also drops its control point numbers.
- At most 3 control points per license, de-duplicated.
- Not every license has a control point phone (about 20% of paging records do). The app falls back to the licensee number.
- `python3 -m unittest test_contacts` covers the rules and runs the real loader on a synthetic FCC file.

## ASR record link (`asr_key` table in each tile)

`asr_key(asr, regkey)` maps an ASR registration number to the FCC's internal key (RA record, field 4), which is what the
FCC's own page needs: `https://wireless2.fcc.gov/UlsApp/AsrSearch/asrRegistration.jsp?regKey=<regkey>`. The registration
number itself does not work in that URL, and the FCC's search form only accepts POST, so a plain link needs this key.

## FAA obstacle layer (Digital Obstacle File)

`dof.py` adds the FAA's [Digital Obstacle File](https://www.faa.gov/air_traffic/flight_info/aeronav/digital_products/dof/)
(public domain; updated every 56 days) as an `obstacle` table inside each tile: ~638,000 US obstacles
(towers, wind turbines, transmission towers, poles, buildings, stacks and more) with height, lighting, marking,
position/height accuracy, verified or not, and the FAA **aeronautical study number**.

- **Finding the file:** the build reads the FAA's DOF page for the newest `DOF_YYMMDD.zip`; if the page can't be read it
  falls back to the 56-day cycle (anchor 2026-09-27) and checks which file exists. `DOF_URL` overrides.
- **Linking to ASR towers** (`asr` + `match` columns): `study` when the obstacle's study number is the tower's and they're within
  1 km (a study can cover several structures; the nearest wins), otherwise `near` when an ASR tower is within 30 m. On the first
  run that was ~71,000 by study number and ~38,000 by position. Obstacles with no link are shown on the map as their own layer.
- It's optional: if the FAA site can't be reached the build warns and carries on without obstacles.
- The `manifest.json` `dof` block records the file's currency date and the link counts.
- Format and codes are in the FAA's DOF README. `python3 -m unittest test_dof` covers parsing, study-number normalization and linking.

The FAA's **aeronautical studies** themselves (case status, dates, determination letters) are *not* in this repo: the app looks them up
live from the FAA's OE/AAA site when you open a study. That response includes the sponsor's personal contact details, so the app reads
only structured, non-personal fields and stores nothing.

## Amateur licenses for HAMDashboard (`ham_data.py`, job `ham`)

A separate job in the same workflow builds amateur license data from `l_amat.zip` and publishes it to
R2 only, at `https://data.freshcoastrf.com/ham/latest/manifest.json` (files under `ham/builds/<tag>/`,
3 builds kept). A failure there never affects the tower tiles. Output: call sign and FRN shards
(512 each, `fnv1a32 % 512`, with rankings by town, state, call district and US), `stats.json`
(class counts for the US, states, ZIPs, counties, grid squares, towns and districts; club trustee counts;
club stations by ZIP), vanity lists for groups A to D, and
`held.json` (every call on an unexpired license). No names,
street addresses or emails are published. Details are in the `ham_data.py` docstring.

Amateur field positions (0-based, checked against the 2026-11-22 file):

- **HD**: 1 usi, 4 call sign, 5 status, 6 service (HA/HV), 7 grant, 8 expiration, 9 cancellation.
  ULS keeps status A through the 2-year grace period and changes it to E after.
- **AM**: 5 operator class, 6 group, 7 region, 8 trustee call sign, 15 previous call sign, 16 previous class
- **EN**: 14 email, 15 street, 17 state, 18 ZIP, 22 FRN, 23 applicant type (I person, B club)
- **HS**: 1 usi, 4 date, 5 event code (LIISS, SYSGRT, VANGRT, LIREN, LIMOD, LIEXP, LICAN, ...)
- **LA**: 2 call sign, 4 attachment description (used to spot death certificates for vanity timing)

Local run: `python ham_data.py --raw raw --out out_ham` (about 8 minutes, 130 MB of shards). Also downloads two Census files for county and grid square: the 2024 ZCTA gazetteer and the 2020 ZCTA-to-county relationship file (URLs in `ham_data.py`).
Tests: `python -m unittest test_ham_data`.
To rebuild only the amateur data, run the workflow by hand (Actions > Build FCC data > Run workflow) with **What to build** set to `ham`. That skips the tower build; the weekly schedule always builds everything.

## Running it

```bash
python3 build_db.py --raw raw --work work --out out \
  --base-url "https://github.com/markoverhuel-ios/tower-scan-data/releases/download/<tag>/"
python3 check_output.py out
python3 -m unittest test_dof
```

It needs Python 3.10+ and nothing else, and takes about 10 minutes plus about 800 MB of downloads.
The GitHub Action in `.github/workflows/build.yml` runs it every Tuesday and publishes a release.
It keeps the newest 3 releases.

## Notes

Data is as filed with the FCC and may be out of date or inaccurate. Not affiliated with the FCC.
