#!/usr/bin/env python3
"""2023 baseline per 2026 electorate, for the election-night estimator (live.py).

Sources, in data/elections/nz2026/raw2023/:
  scg/*.csv                      electorate-level 2023 official results (party votes, candidate votes by party, vote
                                 type ordinary/special, turnout) exported from the scgElectionsNZ R package, which
                                 copies the Electoral Commission tables; names without macrons
  party-votes-by-voting-place-N.csv, candidate-votes-by-voting-place-N.csv
                                 Electoral Commission 2023 results by voting place (via the Wayback Machine,
                                 fetch2023.py); optional: when present, places are matched to the 2026 feed and
                                 the baseline carries per-place rows and the advance/election-day split
  lib/elections/nz/notional_2023_on_2025.json   2023 candidate result on 2026 boundaries (Tallyroom)
  lib/elections/nz/boundaries_2025.json         2023 parent electorates per changed 2026 seat, with weights

Output: data/elections/nz2026/baseline_2026.json
  electorates{name: {e_no, maori, parents, party23{code: share of valid official party vote}, party23_ord{...} (ordinary
              only = preliminary count), ordinary23, special23, special_share23, special_lean23{code: special share -
              ordinary share}, cand23{party: share} (official), cand23_ord (ordinary only, when booth data), notional{...},
              places{key: {...}} (when booth data)}}
  national{party23, party23_ord, special_share, adv_share, adv_lean{code}} and notes on gaps.

  python3 lib/elections/nz/booths.py build        write baseline_2026.json and print the gap report
  python3 lib/elections/nz/booths.py check        2023 reproduction checks (national prelim vs official, flips)
"""
import csv
import glob
import json
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
DATA = os.path.join(ROOT, "data", "elections", "nz2026")
RAW = os.path.join(DATA, "raw2023")
OUT = os.path.join(DATA, "baseline_2026.json")
CODES = ["NAT", "LAB", "GRN", "ACT", "NZF", "TOP", "TPM", "OTH"]
PARTY23 = {"National Party": "NAT", "Labour Party": "LAB", "Green Party": "GRN", "ACT Party": "ACT", "ACT New Zealand": "ACT",
           "NZ First": "NZF", "New Zealand First Party": "NZF", "The Opportunities Party (TOP)": "TOP", "Maori Party": "TPM",
           "Te Pāti Māori": "TPM", "Te Pati Maori": "TPM"}
MAORI = {"Hauraki-Waikato", "Ikaroa-Rāwhiti", "Tāmaki Makaurau", "Te Tai Hauāuru", "Te Tai Tokerau", "Te Tai Tonga", "Waiariki"}


def plain(s):
    """Lower-case ASCII key: strips macrons so scg names ('Otahuhu') meet feed names ('Ōtāhuhu')."""
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(ch for ch in s if not unicodedata.combining(ch)).lower().strip()


def code_of(party):
    return PARTY23.get(party, "OTH")


def rows(name, year="2023"):
    return [r for r in csv.DictReader(open(os.path.join(RAW, "scg", name + ".csv"), encoding="utf-8")) if r["Election"] == year]


# ---------------------------------------------------------------- 2023 electorate tables (scg)
def electorate_tables():
    """Per 2023 electorate (plain key): party vote by code (valid), candidate vote by code, vote-type totals."""
    pv, cv, vt, inf = defaultdict(Counter), defaultdict(Counter), defaultdict(Counter), Counter()
    for r in rows("party_votes"):
        e = plain(r["Electorate"])
        if r["Party"] == "Informal":
            inf[e] += int(float(r["Votes"]))
        else:
            pv[e][code_of(r["Party"])] += int(float(r["Votes"]))
    for r in rows("candidate_votes"):
        cv[plain(r["Electorate"])][code_of(r["Party"])] += int(float(r["Votes"]))
    for r in rows("vote_type"):
        if r["Validity"] != "Valid":
            continue
        kind = "ordinary" if r["Method"] == "Ordinary" else "special"
        vt[plain(r["Electorate"])][(r["Ballot"], kind)] += int(float(r["Votes"]))
    names = {plain(r["Electorate"]): r["Electorate"] for r in rows("turnout")}
    return pv, cv, vt, names


def shares(c):
    t = sum(c.values()) or 1
    return {k: round(100.0 * v / t, 3) for k, v in c.items()}


# ---------------------------------------------------------------- voting-place files (optional)
def booth_files():
    return sorted(glob.glob(os.path.join(RAW, "party-votes-by-voting-place-*.csv")))


def read_booths():
    """Parse the Electoral Commission voting-place CSVs. Returns {2023 electorate plain key: {places: [...], special: Counter,
    special_cand: Counter}} or None when the files are not downloaded. Layout learned from the files themselves
    (see parse_vp_csv); a file that does not parse is reported and skipped."""
    files = booth_files()
    if not files:
        return None
    out = {}
    for f in files:
        try:
            e, parsed = parse_vp_csv(f)
        except Exception as ex:  # layout surprise: report, keep going
            print(f"  booth file {os.path.basename(f)}: {ex!r}", file=sys.stderr)
            continue
        cpath = f.replace("party-votes-by-voting-place", "candidate-votes-by-voting-place")
        if os.path.exists(cpath):
            try:
                by_key = parse_cand_csv(cpath)
                parsed["cand_places"] = by_key
                for pl in parsed["places"]:
                    pl["cand"] = by_key.get(pl["key"], {})
            except Exception as ex:
                print(f"  booth file {os.path.basename(cpath)}: {ex!r}", file=sys.stderr)
        out[e] = parsed
    return out


def parse_vp_csv(path):
    """Electoral Commission 'Party and Electorate Candidate Votes Recorded at each Voting Place' CSV (2023 layout, checked
    against a real Auckland Central file) -> (electorate plain key, dict).
    Row 1 title; row 2 '<Electorate> <number>,Party Vote Details'; row 3 header: '', '', one column per party, 'Total Valid
    Party Votes', 'Informal Party Votes'. Then sections introduced by a one-cell row: 'Advance Voting Places', 'Voting Places',
    'Voting places where less than 6 votes were taken'; special-vote rows have an empty suburb and a name containing
    'Special'; the last row is '<Electorate> Total'. Data rows: suburb (blank = same as above), place name, votes..."""
    rd = list(csv.reader(open(path, encoding="utf-8-sig").read().splitlines()))
    title = rd[0][0] if rd and rd[0] else ""
    e_name = re.sub(r"\s+\d+$", "", rd[1][0].strip()) if len(rd) > 1 and rd[1] else ""
    hdr_i = next(i for i, r in enumerate(rd[:8]) if len(r) > 4 and not r[0].strip() and not r[1].strip() and r[2].strip())
    hdr = rd[hdr_i]
    pcols = {}
    for j, h in enumerate(hdr):
        if j < 2 or not h.strip():
            continue
        hl = h.strip().lower()
        if hl.startswith("total") or hl.startswith("informal"):
            continue
        pcols[j] = code_of(h.strip())
    places, special, less6 = [], Counter(), Counter()
    section = None
    suburb = ""
    for r in rd[hdr_i + 1:]:
        if not any(x.strip() for x in r):
            continue
        if len(r) < 3 or not any(x.strip() for x in r[2:]):
            low = r[0].strip().lower()
            if low.startswith("advance"):
                section = "advance"
            elif low.startswith("voting places where"):
                section = "less6"
            elif low.startswith("voting place"):
                section = "eday"
            continue
        label = (r[0] or "").strip()
        name = (r[1] or "").strip()
        if label.lower().startswith("electorate "):   # footer table of electorate totals
            break
        low = name.lower()
        if "valid party votes" in low or "valid candidate votes" in low or "total" in label.lower():
            continue
        if label:
            suburb = label
        votes = Counter()
        for j, c in pcols.items():
            if j < len(r):
                try:
                    votes[c] += int((r[j] or "0").replace(",", ""))
                except ValueError:
                    pass
        if not sum(votes.values()) and "total" not in low:
            continue
        if low.endswith(" total") or low == "total":
            continue
        if "special" in low:
            special.update(votes)
        elif section == "less6":
            less6.update(votes)
        elif section in ("advance", "eday"):
            places.append(dict(suburb=suburb, name=name, key=plain(name), advance=section == "advance", votes=dict(votes)))
    return plain(e_name), dict(name=e_name, places=places, special=dict(special), less6=dict(less6), title=title, header=hdr[:4])


def advance_split():
    """2023 advance vs election-day party votes per electorate (ordinary places only), from nz2023_advance_split.csv
    (derived by a third party from the Commission's voting-place files; Crown copyright). {plain key: (adv Counter, eday Counter)}"""
    path = os.path.join(RAW, "nz2023_advance_split.csv")
    if not os.path.exists(path):
        return {}
    lines = [l for l in open(path, encoding="utf-8") if not l.startswith("#")]
    out = {}
    ab = {"ACT": "ACT", "GP": "GRN", "LAB": "LAB", "NAT": "NAT", "NZF": "NZF", "OPP": "TOP", "TPMAO": "TPM"}
    for r in csv.DictReader(lines):
        adv, eday = Counter(), Counter()
        for k, v in r.items():
            if k in ("electorate", "adv_places", "ed_places") or not v:
                continue
            side, party = k.split("_", 1)
            (adv if side == "adv" else eday)[ab.get(party, "OTH")] += int(v)
        out[plain(r["electorate"])] = (adv, eday, int(r["adv_places"]), int(r["ed_places"]))
    return out


def parse_cand_csv(path):
    """Candidate-vote twin of parse_vp_csv: {place key: {party code: votes}} for ordinary places. The file's footer table
    names each candidate's party; an independent candidate counts as OTH."""
    rd = list(csv.reader(open(path, encoding="utf-8-sig").read().splitlines()))
    hdr_i = next(i for i, r in enumerate(rd[:8]) if len(r) > 4 and not r[0].strip() and not r[1].strip() and r[2].strip())
    foot = next(i for i, r in enumerate(rd) if r and r[0].strip().lower().startswith("electorate candidate"))
    party_of = {r[0].strip(): code_of(r[1].strip()) for r in rd[foot + 1:] if len(r) > 1 and r[0].strip()}
    cols = {j: party_of.get(h.strip(), "OTH") for j, h in enumerate(rd[hdr_i]) if j >= 2 and h.strip() and not h.strip().lower().startswith(("total", "informal"))}
    out = {}
    for r in rd[hdr_i + 1:foot]:
        if len(r) < 3 or not (r[1] or "").strip() or "special" in r[1].lower() or "total" in r[1].lower() or "valid" in r[1].lower():
            continue
        votes = Counter()
        for j, c in cols.items():
            if j < len(r):
                try:
                    votes[c] += int((r[j] or "0").replace(",", ""))
                except ValueError:
                    pass
        out.setdefault(plain(r[1].strip()), Counter()).update(votes)
    return {k: dict(v) for k, v in out.items()}


# ---------------------------------------------------------------- build
def build(verbose=True):
    pv, cv, vt, names23 = electorate_tables()
    notional = {r["seat"]: r for r in json.load(open(os.path.join(HERE, "notional_2023_on_2025.json"), encoding="utf-8"))}
    parents_cfg = json.load(open(os.path.join(HERE, "boundaries_2025.json"), encoding="utf-8"))
    feed_ref = os.path.join(DATA, "feed_state.json")
    e_no = {}
    if os.path.exists(feed_ref):
        for k, e in json.load(open(feed_ref, encoding="utf-8"))["electorates"].items():
            e_no[e["name"]] = int(k)
    booths = read_booths()
    splits = advance_split()
    gaps = []
    out = {}
    for seat in notional:
        parents = parents_cfg.get(seat) or {seat: 1.0}
        pk = {plain(p): w for p, w in parents.items()}
        missing = [p for p in pk if p not in pv]
        if missing:
            gaps.append(f"{seat}: 2023 parent(s) {missing} not found in the 2023 tables")
            pk = {p: w for p, w in pk.items() if p in pv} or {plain(seat): 1.0}
        wsum = sum(pk.values())
        party, cand = Counter(), Counter()
        ordv = specv = cand_ord = cand_spec = 0.0
        for p, w in pk.items():
            w /= wsum
            tp = sum(pv[p].values()) or 1
            tc = sum(cv[p].values()) or 1
            for c, v in pv[p].items():
                party[c] += w * v / tp
            for c, v in cv[p].items():
                cand[c] += w * v / tc
            ordv += w * vt[p][("Party", "ordinary")]
            specv += w * vt[p][("Party", "special")]
            cand_ord += w * vt[p][("Candidate", "ordinary")]
            cand_spec += w * vt[p][("Candidate", "special")]
        adv_all, eday_all = Counter(), Counter()
        for p, w in pk.items():
            if p in splits:
                a_, e_, _, _ = splits[p]
                ta, te = sum(a_.values()), sum(e_.values())
                for c in CODES:
                    adv_all[c] += w / wsum * 100 * a_.get(c, 0) / max(ta, 1)
                    eday_all[c] += w / wsum * 100 * e_.get(c, 0) / max(te, 1)
                adv_all["_n"] += w / wsum * ta
                eday_all["_n"] += w / wsum * te
        party23 = {c: round(100 * party.get(c, 0.0), 3) for c in CODES}
        cand23 = {c: round(100 * v, 3) for c, v in cand.items() if v > 0}
        n = notional[seat]
        rec = dict(e_no=e_no.get(seat), maori=seat in MAORI, parents=parents, party23=party23, cand23=cand23,
                   adv_share23=round(adv_all["_n"] / (adv_all["_n"] + eday_all["_n"]), 3) if adv_all["_n"] else None,
                   adv_lean23={c: round(adv_all[c] - eday_all[c], 2) for c in CODES} if adv_all["_n"] else None,
                   ordinary23=round(ordv), special23=round(specv), special_share23=round(100 * specv / max(ordv + specv, 1), 2),
                   cand_ordinary23=round(cand_ord), cand_special23=round(cand_spec),
                   notional=dict(first=n["first"], first_pct=n["first_pct"], second=n["second"], second_pct=n["second_pct"], region=n["region"]))
        for k_ in ("adv_share23", "adv_lean23"):
            if rec[k_] is None:
                del rec[k_]
        out[seat] = rec
    nat_party = Counter()
    nat_ord = nat_spec = 0
    for p in pv:
        nat_party.update(pv[p])
        nat_ord += vt[p][("Party", "ordinary")]
        nat_spec += vt[p][("Party", "special")]
    national = dict(party23={c: round(v, 3) for c, v in shares(nat_party).items()}, ordinary23=nat_ord, special23=nat_spec,
                    special_share23=round(100 * nat_spec / (nat_ord + nat_spec), 2))
    # specials lean: national, from the Electoral Commission 2023 preliminary vs official party vote (points)
    national["prelim23"] = {"NAT": 38.95, "LAB": 26.85, "GRN": 10.78, "ACT": 9.0, "NZF": 6.46, "TPM": 2.6, "TOP": 2.1}
    national["special_lean23"] = {c: round((national["party23"][c] - national["prelim23"][c]) * (nat_ord + nat_spec) / nat_spec, 2)
                                  for c in national["prelim23"]}
    national["adv_share23"] = 0.57
    national["adv_lean23"] = {"NAT": 4.5, "LAB": -1.5, "GRN": -2.5, "ACT": 0.3, "NZF": 0.3, "TOP": -0.8, "TPM": -0.5, "OTH": 0.2}
    if splits:
        A, E = Counter(), Counter()
        for a_, e_, _, _ in splits.values():
            A.update(a_)
            E.update(e_)
        ta, te = sum(A.values()), sum(E.values())
        national["adv_share23"] = round(ta / (ta + te), 3)
        national["adv_lean23"] = {c: round(100 * (A[c] / ta - E[c] / te), 2) for c in CODES}
        national["_adv_doc"] = "from nz2023_advance_split.csv (Commission voting-place files, ordinary votes): advance share of ordinary votes and advance-minus-election-day party share in points"
    national["_adv_doc"] = ("advance ordinary votes as a share of ordinary votes, and party share in advance places minus share in election-day "
                            "places (points), 2023. Placeholders from the national figures (National 40.9 advance vs 38.1 overall); "
                            "replaced per electorate by booth data when the voting-place files are present.")
    booth_note = "no voting-place files: per-place baselines and the advance/election-day split are national placeholders"
    if booths:
        booth_note = attach_booths(out, booths, names23, gaps)
    result = dict(electorates=out, national=national, gaps=gaps, booth_data=booth_note)
    json.dump(result, open(OUT, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    if verbose:
        print(f"wrote {OUT}: {len(out)} electorates; booth data: {booth_note}")
        for g in gaps:
            print("  gap:", g)
    return result


def attach_booths(out, booths, names23, gaps):
    """Per-place rows for each 2026 seat from its 2023 parents' places, with the advance share and lean per seat."""
    matched = 0
    for seat, rec in out.items():
        rows_ = []
        for p, w in rec["parents"].items():
            b = booths.get(plain(p))
            if not b:
                gaps.append(f"{seat}: no booth file for 2023 parent {p}")
                continue
            for pl in b["places"]:
                rows_.append(dict(parent=p, weight=w, suburb=pl["suburb"], name=pl["name"], key=pl["key"], advance=pl["advance"], votes=pl["votes"], cand=pl.get("cand") or {}))
        adv = Counter()
        eday = Counter()
        for r in rows_:
            (adv if r["advance"] else eday).update(r["votes"])
        ta, te = sum(adv.values()), sum(eday.values())
        if ta + te:
            rec["adv_share23"] = round(ta / (ta + te), 3)
            rec["adv_lean23"] = {c: round(100 * (adv.get(c, 0) / max(ta, 1) - eday.get(c, 0) / max(te, 1)), 2) for c in CODES}
        rec["places"] = rows_
        matched += len(rows_)
    return f"{matched} 2023 place rows attached across {len(out)} seats"


def check():
    base = json.load(open(OUT, encoding="utf-8"))
    nat = base["national"]
    print("2023 official party vote (valid):", nat["party23"])
    print("2023 special share of valid party votes:", nat["special_share23"], "%  specials lean (points, special minus ordinary):", nat["special_lean23"])
    print("seat | notional 2023 margin | 2023 party vote NAT/LAB/GRN | special share")
    for seat, r in sorted(base["electorates"].items()):
        n = r["notional"]
        print(f"  {seat:24} {n['first'][:3]} +{n['first_pct'] - n['second_pct']:.1f} over {n['second'][:3]:4} | {r['party23']['NAT']:.1f}/{r['party23']['LAB']:.1f}/{r['party23']['GRN']:.1f} | {r['special_share23']}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    if cmd == "build":
        build()
    elif cmd == "check":
        check()
    else:
        sys.exit(__doc__)
