#!/usr/bin/env python3
"""
Amateur license data for the HAMDashboard iOS app, built from the FCC's weekly l_amat.zip.

Source: https://data.fcc.gov/download/pub/uls/complete/l_amat.zip (FCC ULS public access files,
https://www.fcc.gov/wireless/data/public-access-files-database-downloads). US government public data.

Output (out_dir/, served from data.freshcoastrf.com/ham/builds/<tag>/):
  manifest.json          version, data date, shard count, file list, source URLs
  calls/<n>.json         gzip. { "<CALL>": record }   n = fnv1a32(call) % SHARDS
  frn/<n>.json           gzip. { "<FRN>": ["CALL", ...] }   n = fnv1a32(frn) % SHARDS
  held.json              gzip. sorted list of every call on an unexpired license
  stats.json             gzip. national, per-state and per-ZIP counts, legacy classes, new licensees,
                         club stations by ZIP
  vanity/<group>.json    gzip. [[call, date free, why E/G/C, regional 1/0, was vanity 1/0], ...]
                         groups A, B, C, D; was vanity: the license that held it was a vanity
                         license (radio service HV), not a sequentially issued call
                         why: E expired, G still in grace period, C cancelled

Privacy: no names, street addresses, phone numbers or email addresses are published. A record only
says whether an email and a street address are on file, for the license review checks.

Record keys (short to keep shards small):
  c call  u usi  s status (A/E/C/T)  k operator class (T/G/E/A/N/P, "" for clubs)  g group  r region
  gd grant  ed expires  cd cancelled  pc previous call  pk previous class  tr trustee call (clubs)
  t applicant type (I person, B club ...)  st state  z ZIP5  f FRN  fs first date on FCC record
  h history [[date, code], ...]  cl club calls this call is trustee for  em email on file (1/0)
  sa street address on file (1/0)  tu / ts licensed longer than this % of active licensees, US / state
  ci mailing-address city  rk rankings by first date on record: {level: [rank, of, class rank, of class]},
  levels t town, z ZIP, c county, g grid square, s state, d call district, u US
  cf county FIPS  co county name  gr grid square (from the ZIP's Census center point, approximate)
  hs date this call was granted to the licensee  ha [rank, of] call held longest among same format
  rn renewals on record  rr [rank, of] most renewals (ties share a rank)
Dates are YYYY-MM-DD.

Usage: python ham_data.py --raw raw --out out_ham [--version 2026-11-28]
"""

from __future__ import annotations

import argparse
import bisect
import collections
import datetime as dt
import gzip
import json
import os
import re
import sys
import io
import zipfile

from build_db import dat_rows, download, log

SOURCE_URL = "https://data.fcc.gov/download/pub/uls/complete/l_amat.zip"
SOURCE_PAGE = "https://www.fcc.gov/wireless/data/public-access-files-database-downloads"
# Census ZIP Code Tabulation Areas: center points (for grid squares) and ZCTA-to-county overlap.
CENSUS_ZCTA_GAZ = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer/2024_Gaz_zcta_national.zip"
CENSUS_ZCTA_COUNTY = "https://www2.census.gov/geo/docs/maps-data/data/rel2020/zcta520/tab20_zcta520_county20_natl.txt"
SHARDS = 512
CLASSES = ["T", "G", "E", "A", "N"]          # order of per-ZIP / per-state count arrays
REGIONAL_PREFIXES = ("AH", "AL", "AP", "KH", "KL", "KP", "NH", "NL", "NP", "WH", "WL", "WP")
NEW_DAYS = 30
CALL_DIGIT = re.compile(r"\d")


def town_key(r: dict) -> str:
    """'MI|GRAND RAPIDS'. Mailing-address city, so a PO box town counts as the town."""
    return f"{r['st']}|{r['ci']}"


def fnv1a32(s: str) -> int:
    """Shard hash. The app computes the same thing (Shard.swift)."""
    h = 0x811C9DC5
    for b in s.encode("ascii", "ignore"):
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return h


def iso(mdy: str) -> str | None:
    """'07/14/1994' -> '1994-07-14'."""
    mdy = (mdy or "").strip()
    m = re.match(r"^(\d\d)/(\d\d)/(\d{4})$", mdy)
    return f"{m.group(3)}-{m.group(1)}-{m.group(2)}" if m else None


def add_years(d: str, years: int) -> str:
    y, m, day = int(d[:4]), int(d[5:7]), int(d[8:10])
    try:
        return dt.date(y + years, m, day).isoformat()
    except ValueError:  # Feb 29
        return dt.date(y + years, m, 28).isoformat()


def call_format(call: str) -> str:
    """'1x2', '2x1', '2x2', '1x3', '2x3', or '' for anything else."""
    m = re.match(r"^([A-Z]{1,2})(\d)([A-Z]{1,3})$", call)
    return f"{len(m.group(1))}x{len(m.group(3))}" if m else ""


def call_group(call: str) -> str:
    """Sequential-system group a call's format belongs to (the app mirrors this in CallSign.swift).

    A (Extra): 1x2, 2x1, 2x2 with prefix AA-AL.  B (Advanced): 2x2 with K, N or W prefix.
    C (General, Technician): 1x3.  D (Novice and up): 2x3.
    """
    fmt = call_format(call)
    if fmt in ("1x2", "2x1"):
        return "A"
    if fmt == "2x2":
        return "A" if "AA" <= call[:2] <= "AL" else "B"
    if fmt == "1x3":
        return "C"
    if fmt == "2x3":
        return "D"
    return ""


def maidenhead(lat: float, lon: float) -> str:
    """4-character Maidenhead grid square, e.g. EN72."""
    lon, lat = lon + 180, lat + 90
    return (chr(65 + int(lon // 20)) + chr(65 + int(lat // 10))
            + str(int((lon % 20) // 2)) + str(int(lat % 10)))


def load_zcta(raw_dir: str) -> tuple[dict, dict]:
    """ZIP -> grid square, and ZIP -> (county FIPS, "Kent County"), from Census files.

    The county is the one holding most of the ZIP area's land. PO-box-only ZIPs have no ZCTA, so
    they get neither."""
    gaz = download(CENSUS_ZCTA_GAZ, os.path.join(raw_dir, "zcta_gaz.zip"))
    rel = download(CENSUS_ZCTA_COUNTY, os.path.join(raw_dir, "zcta_county.txt"))
    grid: dict[str, str] = {}
    with zipfile.ZipFile(gaz) as z, z.open(z.namelist()[0]) as f:
        for i, line in enumerate(io.TextIOWrapper(f, encoding="utf-8")):
            parts = line.split("\t")
            if i == 0 or len(parts) < 7:
                continue
            try:
                grid[parts[0].strip()] = maidenhead(float(parts[5]), float(parts[6]))
            except ValueError:
                pass
    best: dict[str, tuple] = {}
    with open(rel, encoding="utf-8-sig") as f:
        for i, line in enumerate(f):
            p = line.rstrip("\r\n").split("|")
            if i == 0 or len(p) < 17 or not p[1]:
                continue
            land = int(p[16] or 0)
            if p[1] not in best or land > best[p[1]][0]:
                best[p[1]] = (land, p[9], p[10])
    county = {z: (fips, name) for z, (_, fips, name) in best.items()}
    log(f"Census: {len(grid):,} ZIP centers, {len(county):,} ZIP-to-county")
    return grid, county


def vanity_date(rec: dict, died: bool) -> str | None:
    """Earliest date the call may be requested again, per 47 CFR 97.19(c).

    (c)(1) expired: 2 years after expiration. (c)(2) surrendered or cancelled: 2 years after the
    action. (c)(3) cancelled for death: 2 years after death or after expiration, whichever is
    sooner. The death date is not in the bulk file, so the cancellation date stands in for it
    (an estimate; the 30-day late-cancellation case is not modelled).
    """
    ed, cd = rec.get("ed"), rec.get("cd")
    if rec["s"] in ("A", "E") and ed:  # ULS keeps "A" through the grace period, then "E"
        return add_years(ed, 2)
    if rec["s"] in ("C", "T") and cd:
        v = add_years(cd, 2)
        if died and ed:
            v = min(v, add_years(ed, 2))
        return v
    return None


def vanity_row(call: str, free: str, rec: dict) -> list:
    why = "C" if rec["s"] in ("C", "T") else ("G" if rec["s"] == "A" else "E")  # G = in grace
    return [call, free, why, 1 if call.startswith(REGIONAL_PREFIXES) else 0, 1 if rec.get("rs") == "HV" else 0]


def write_gz_json(path: str, obj) -> int:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = json.dumps(obj, separators=(",", ":"), ensure_ascii=True).encode()
    with open(path, "wb") as f:
        f.write(gzip.compress(data, 9, mtime=0))
    return os.path.getsize(path)


def zip_clubs(rows) -> dict:
    """{ZIP: [[club call, trustee call or ""], ...]}. Same "club" test as the ZIP counts, so the
    app's list is as long as the number it opens from."""
    out = collections.defaultdict(list)
    for r in rows:
        if r.get("z") and r.get("t") not in ("I", None, ""):
            out[r["z"]].append([r["c"], r.get("tr", "")])
    return {z: sorted(v) for z, v in sorted(out.items())}


def build(raw_dir: str, out_dir: str, version: str) -> None:
    os.makedirs(raw_dir, exist_ok=True)
    zpath = download(SOURCE_URL, os.path.join(raw_dir, "l_amat.zip"))
    zip_grid, zip_county = load_zcta(raw_dir)

    # --- HD: one row per license (usi) --------------------------------------------------------
    lic: dict[str, dict] = {}
    for r in dat_rows(zpath, "HD.dat"):
        if len(r) < 10 or r[6] not in ("HA", "HV"):
            continue
        rec = {"c": r[4].strip().upper(), "u": int(r[1]), "s": r[5], "rs": r[6]}
        for key, idx in (("gd", 7), ("ed", 8), ("cd", 9)):
            v = iso(r[idx])
            if v:
                rec[key] = v
        lic[r[1]] = rec
    log(f"HD: {len(lic):,} licenses")

    # --- AM: class, group, region, trustee, previous call/class --------------------------------
    for r in dat_rows(zpath, "AM.dat"):
        rec = lic.get(r[1])
        if rec is None or len(r) < 17:
            continue
        rec["k"] = r[5].strip().upper()
        rec["g"] = r[6].strip().upper()
        if r[7].strip():
            rec["r"] = int(r[7]) if r[7].strip().isdigit() else r[7].strip()
        for key, idx in (("tr", 8), ("pc", 15), ("pk", 16)):
            v = r[idx].strip().upper()
            if v:
                rec[key] = v

    # --- EN: licensee FRN, state, ZIP, email/street on file -----------------------------------
    for r in dat_rows(zpath, "EN.dat"):
        rec = lic.get(r[1])
        if rec is None or len(r) < 24 or r[5] != "L":
            continue
        rec["t"] = r[23].strip()
        if r[22].strip():
            rec["f"] = r[22].strip()
        if r[17].strip():
            rec["st"] = r[17].strip().upper()
        city = " ".join(r[16].upper().split())
        if city:
            rec["ci"] = city
        z = re.sub(r"\D", "", r[18])[:5]
        if len(z) == 5:
            rec["z"] = z
        rec["em"] = 1 if "@" in r[14] else 0
        rec["sa"] = 1 if r[15].strip() else 0

    # --- LA: death certificates / obituaries (vanity timing only, never published) ------------
    died: set[str] = set()
    for r in dat_rows(zpath, "LA.dat"):
        text = " ".join(r[3:5]).lower()
        if "death" in text or "obituar" in text or "deceased" in text:
            died.add(r[2].strip().upper())

    # --- HS: history events; first date on record ----------------------------------------------
    history: dict[str, list] = collections.defaultdict(list)
    data_date = "0000-00-00"
    for r in dat_rows(zpath, "HS.dat"):
        rec = lic.get(r[1])
        d = iso(r[4]) if len(r) > 5 else None
        if rec is None or not d:
            continue
        history[r[1]].append([d, r[5].strip()])
        data_date = max(data_date, d)
    log(f"HS: data through {data_date}")

    first_by_usi = {}
    for usi, rec in lic.items():
        dates = [h[0] for h in history.get(usi, [])]
        if rec.get("gd"):
            dates.append(rec["gd"])
        if dates:
            first_by_usi[usi] = min(dates)
    first_by_frn: dict[str, str] = {}
    for usi, rec in lic.items():
        f, d = rec.get("f"), first_by_usi.get(usi)
        if f and d and (f not in first_by_frn or d < first_by_frn[f]):
            first_by_frn[f] = d
    for usi, rec in lic.items():
        d = first_by_frn.get(rec.get("f", "")) or first_by_usi.get(usi)
        if d:
            rec["fs"] = d

    # --- which license represents each call sign -----------------------------------------------
    # Active beats anything; otherwise the most recent grant. Records past their grace period stay
    # out of the call shards (but feed the vanity lists).
    today = dt.date.fromisoformat(data_date) if data_date != "0000-00-00" else dt.date.today()
    by_call: dict[str, dict] = {}
    for usi, rec in lic.items():
        cur = by_call.get(rec["c"])
        rank = (rec["s"] == "A", rec.get("gd", ""), rec["u"])
        if cur is None or rank > (cur["s"] == "A", cur.get("gd", ""), cur["u"]):
            by_call[rec["c"]] = rec
    # ULS leaves a license at status A through its 2-year grace period. Only an unexpired grant
    # confers privileges (97.21(b)), so counts and rankings use unexpired licenses only.
    today_s = today.isoformat()
    active = [r for r in by_call.values() if r["s"] == "A" and r.get("ed", "9999") >= today_s]
    log(f"active call signs: {len(active):,} (plus "
        f"{sum(1 for r in by_call.values() if r['s'] == 'A') - len(active):,} in grace)")

    # clubs: trustee call -> club calls
    clubs: dict[str, list] = collections.defaultdict(list)
    for r in active:
        if r.get("tr") and r.get("t") != "I":
            clubs[r["tr"]].append(r["c"])

    # --- county, grid square, call held since, renewals ------------------------------------------
    for r in active:
        z = r.get("z")
        if z in zip_county:
            r["cf"], r["co"] = zip_county[z]
        if z in zip_grid:
            r["gr"] = zip_grid[z]
        hist = history.get(str(r["u"]), [])
        grants = [d for d, code in hist if code in ("VANGRT", "SYSGRT")]
        issued = [d for d, code in hist if code == "LIISS"]
        # The call on this license was granted on the latest vanity/sequential grant, else when
        # the license was first issued, else (older records) the first date on record.
        r["hs"] = max(grants) if grants else (min(issued) if issued else r.get("fs"))
        r["rn"] = sum(1 for _, code in hist if code == "LIREN")

    # --- tenure percentiles among active individual licensees ----------------------------------
    people = [r for r in active if r.get("t") == "I" and r.get("k") and r.get("fs")]
    us_dates = sorted(r["fs"] for r in people)
    st_dates: dict[str, list] = collections.defaultdict(list)
    for r in people:
        if r.get("st"):
            st_dates[r["st"]].append(r["fs"])
    for v in st_dates.values():
        v.sort()

    def longer_than(sorted_dates: list, d: str) -> int:
        later = len(sorted_dates) - bisect.bisect_right(sorted_dates, d)
        return round(100 * later / len(sorted_dates)) if sorted_dates else 0

    for r in people:
        r["tu"] = longer_than(us_dates, r["fs"])
        if r.get("st") in st_dates:
            r["ts"] = longer_than(st_dates[r["st"]], r["fs"])

    # --- rankings by time on record, at each level -------------------------------------------
    # rk = {level: [rank, of, class rank, of class]}. Rank 1 = earliest first date on record;
    # ties share a rank (1 + the number of hams with a strictly earlier date). Levels: t town
    # (state + city of the mailing address), s state, d call district (the digit in the call,
    # which a vanity call can make differ from where the ham lives), u United States.
    def level_keys(r) -> dict:
        keys = {"u": "US"}
        if r.get("st"):
            keys["s"] = r["st"]
            if r.get("ci"):
                keys["t"] = town_key(r)
        d = CALL_DIGIT.search(r["c"])
        if d:
            keys["d"] = d.group(0)
        if r.get("z"):
            keys["z"] = r["z"]
        if r.get("cf"):
            keys["c"] = r["cf"]
        if r.get("gr"):
            keys["g"] = r["gr"]
        return keys

    groups: dict[tuple, list] = collections.defaultdict(list)
    for r in people:
        for lvl, key in level_keys(r).items():
            groups[(lvl, key)].append(r["fs"])
            groups[(lvl, key, r["k"])].append(r["fs"])
    for v in groups.values():
        v.sort()
    for r in people:
        rk = {}
        for lvl, key in level_keys(r).items():
            everyone, same = groups[(lvl, key)], groups[(lvl, key, r["k"])]
            rk[lvl] = [bisect.bisect_left(everyone, r["fs"]) + 1, len(everyone),
                       bisect.bisect_left(same, r["fs"]) + 1, len(same)]
        r["rk"] = rk

    # Call held longest, among holders of the same format: ha = [rank, of]. Rank 1 = earliest.
    by_fmt: dict[str, list] = collections.defaultdict(list)
    for r in people:
        if r.get("hs"):
            by_fmt[call_format(r["c"])].append(r["hs"])
    for v in by_fmt.values():
        v.sort()
    # Most renewals: rr = [rank, of]. Rank 1 = most; ties share a rank.
    renewals = sorted((-r["rn"] for r in people))
    for r in people:
        if r.get("hs"):
            lst = by_fmt[call_format(r["c"])]
            r["ha"] = [bisect.bisect_left(lst, r["hs"]) + 1, len(lst)]
        r["rr"] = [bisect.bisect_left(renewals, -r["rn"]) + 1, len(renewals)]

    # --- call shards ---------------------------------------------------------------------------
    call_shards: list[dict] = [{} for _ in range(SHARDS)]
    frn_shards: list[dict] = [{} for _ in range(SHARDS)]
    kept = 0
    for call, rec in by_call.items():
        if rec["s"] != "A":  # A covers unexpired and in-grace licenses
            continue
        out = dict(rec)
        out["h"] = sorted(history.get(str(rec["u"]), []))
        if call in clubs:
            out["cl"] = sorted(clubs[call])
        call_shards[fnv1a32(call) % SHARDS][call] = out
        if rec.get("f"):
            frn_shards[fnv1a32(rec["f"]) % SHARDS].setdefault(rec["f"], []).append(call)
        kept += 1
    log(f"call records published: {kept:,}")

    total = 0
    for i in range(SHARDS):
        total += write_gz_json(os.path.join(out_dir, "calls", f"{i}.json"), call_shards[i])
        total += write_gz_json(os.path.join(out_dir, "frn", f"{i}.json"), frn_shards[i])
    log(f"shards: {total / 1e6:.1f} MB")

    # --- stats ---------------------------------------------------------------------------------
    def counts(rows) -> list:
        c = collections.Counter(r.get("k", "") for r in rows)
        return [c[k] for k in CLASSES] + [sum(1 for r in rows if r.get("t") not in ("I", ""))]

    by_state = collections.defaultdict(list)
    by_zip = collections.defaultdict(list)
    by_town = collections.defaultdict(list)
    by_district = collections.defaultdict(list)
    by_county = collections.defaultdict(list)
    by_grid = collections.defaultdict(list)
    for r in active:
        if r.get("st"):
            by_state[r["st"]].append(r)
            if r.get("ci"):
                by_town[town_key(r)].append(r)
        if r.get("z"):
            by_zip[r["z"]].append(r)
        d = CALL_DIGIT.search(r["c"])
        if d:
            by_district[d.group(0)].append(r)
        if r.get("cf"):
            by_county[r["cf"]].append(r)
        if r.get("gr"):
            by_grid[r["gr"]].append(r)

    new_cut = (today - dt.timedelta(days=NEW_DAYS)).isoformat()
    new_zip3 = collections.Counter(r["z"][:3] for r in people if r["fs"] >= new_cut and r.get("z"))
    new_state = collections.Counter(r["st"] for r in people if r["fs"] >= new_cut and r.get("st"))
    new_town = collections.Counter(town_key(r) for r in people
                                   if r["fs"] >= new_cut and r.get("st") and r.get("ci"))
    new_district = collections.Counter(CALL_DIGIT.search(r["c"]).group(0) for r in people
                                       if r["fs"] >= new_cut and CALL_DIGIT.search(r["c"]))

    stats = {
        "dataDate": data_date,
        "classes": CLASSES + ["club"],
        "us": counts(active),
        "state": {k: counts(v) for k, v in sorted(by_state.items())},
        "zip": {k: counts(v) for k, v in sorted(by_zip.items())},
        # Which stations the ZIP club counts are.
        "zipClubs": zip_clubs(active),
        "town": {k: counts(v) for k, v in sorted(by_town.items())},
        "district": {k: counts(v) for k, v in sorted(by_district.items())},
        "county": {k: counts(v) for k, v in sorted(by_county.items())},
        "grid": {k: counts(v) for k, v in sorted(by_grid.items())},
        # Hams who are trustee of exactly k club stations: {"1": n, "2": n, ...}
        "trustees": {str(k): v for k, v in sorted(collections.Counter(
            len(clubs[r["c"]]) for r in people if r["c"] in clubs).items())},
        "newTown": dict(sorted(new_town.items())),
        "newDistrict": dict(sorted(new_district.items())),
        "newDays": NEW_DAYS,
        "newUS": sum(new_state.values()),
        "newState": dict(sorted(new_state.items())),
        "newZip3": dict(sorted(new_zip3.items())),
        "formats": dict(collections.Counter(call_format(r["c"]) for r in active)),
    }
    write_gz_json(os.path.join(out_dir, "stats.json"), stats)

    # --- vanity watch --------------------------------------------------------------------------
    # Calls with no active holder, whose waiting period ends between a year ago and two years out.
    lo, hi = add_years(today.isoformat(), -1), add_years(today.isoformat(), 2)
    vanity: dict[str, list] = {"A": [], "B": [], "C": [], "D": []}
    for call, rec in by_call.items():
        in_use = rec["s"] == "A" and rec.get("ed", "9999") >= today_s
        if in_use or call_group(call) not in vanity:
            continue
        v = vanity_date(rec, call in died)
        if not v or not (lo <= v <= hi):
            continue
        vanity[call_group(call)].append(vanity_row(call, v, rec))
    files = {}
    for g, rows in vanity.items():
        rows.sort(key=lambda x: (x[1], x[0]))
        files[g] = write_gz_json(os.path.join(out_dir, "vanity", f"{g}.json"), rows)
        log(f"vanity {g}: {len(rows):,} calls, {files[g] / 1e3:.0f} kB")

    # Every call sign on an unexpired license, for the app's call sign search ("which calls with
    # MARK in them are free?"). Calls in their grace period are in the vanity lists instead.
    held = sorted(r["c"] for r in active)
    files["held"] = write_gz_json(os.path.join(out_dir, "held.json"), held)
    log(f"held: {len(held):,} calls, {files['held'] / 1e6:.1f} MB")

    manifest = {
        "version": version,
        "dataDate": data_date,
        "shards": SHARDS,
        "hash": "fnv1a32",
        "files": {"stats": "stats.json", "calls": "calls/{n}.json", "frn": "frn/{n}.json",
                  "vanity": {g: f"vanity/{g}.json" for g in vanity},
                  "held": "held.json"},
        "source": SOURCE_URL,
        "sourcePage": SOURCE_PAGE,
        "baseURL": "",
    }
    with open(os.path.join(out_dir, "manifest.json"), "w") as f:
        json.dump(manifest, f, separators=(",", ":"))
    log("done")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--raw", default="raw")
    ap.add_argument("--out", default="out_ham")
    ap.add_argument("--version", default=dt.date.today().isoformat())
    a = ap.parse_args()
    build(a.raw, a.out, a.version)


if __name__ == "__main__":
    sys.exit(main())
