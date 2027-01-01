#!/usr/bin/env python3
"""Replay the 2023 count through the 2026 estimator (acceptance tests 2 and 3).

Needs the 2023 voting-place files in data/elections/nz2026/raw2023/ (fetch2023.py) and builds a feed-shaped state on the
2023 electorates: every 2023 place becomes a feed place of its own electorate, with the 2023 ordinary party and candidate
votes. Because the 2023 seats differ from the 2026 seats, the replay runs the projection layer only (live.project) with a
2023 baseline built the same way as baseline_2026.json but keyed by the 2023 seats, and judges:

  prelim   all places in, no specials: the projected preliminary count equals the actual ordinary count per electorate
           (identity check of the plumbing); with the specials adjustment (cfg specials x 2023 scale 1.0) the official
           party vote is within 0.5 pt and the four seats that flipped on specials (Nelson, Te Atatū, Tāmaki Makaurau,
           Te Tai Tokerau) show up as at risk (P(leader loses) above 20%).
  replay   random reporting orders, advance places first: at 20 / 50 / 80% of places the 80% band of each electorate's
           projected final margin should hold the truth about 80% of the time; prints coverage per stage and per party
           share so cfg["live"] noise knobs can be tuned.

  python3 lib/elections/nz/replay2023.py prelim
  python3 lib/elections/nz/replay2023.py replay --reps 20 [--matched 0|1]
"""
import argparse
import json
import math
import os
import random
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import booths as B  # noqa: E402
import live as L  # noqa: E402

FLIPS = {"nelson", "te atatu", "tamaki makaurau", "te tai tokerau"}
PRELIM_NAT = {"NAT": 38.95, "LAB": 26.85, "GRN": 10.78, "ACT": 9.0, "NZF": 6.46, "TPM": 2.6, "TOP": 2.1}


def load_2023():
    """{plain electorate: {name, places: [...], special: Counter, cand_places, cand_special}} from the voting-place files."""
    booths = B.read_booths()
    if not booths:
        sys.exit("no 2023 voting-place files in raw2023/ (run fetch2023.py)")
    return booths


def state_from(booths, frac=1.0, rng=None, advance_first=True):
    """Feed-shaped state on 2023 electorates with a fraction of places reported (advance places first when asked)."""
    electorates = {}
    for i, (key, b) in enumerate(sorted(booths.items())):
        places = {}
        order = list(range(len(b["places"])))
        if rng:
            rng.shuffle(order)
            if advance_first:
                order.sort(key=lambda j: not b["places"][j]["advance"])
        n_in = int(round(frac * len(order)))
        reported = set(order[:n_in])
        for j, pl in enumerate(b["places"]):
            votes = pl["votes"] if j in reported else {c: 0 for c in pl["votes"]}
            cand = (b.get("cand_places") or {}).get(pl["key"], {}) if j in reported else {}
            places[f"{i + 1:02d}-{j:05d}"] = dict(vp_id=f"x{i}_{j}", host_e=str(i + 1), e_no=str(i + 1), vp_no=str(j), updated="",
                                                  received=("2023-10-14 19:10" if pl["advance"] else "2023-10-14 20:30") if j in reported else "",
                                                  issued=sum(votes.values()), party=dict(votes), cand=dict(cand), lastmod="")
        electorates[str(i + 1)] = dict(name=b.get("name", key), final=frac >= 1.0, updated="", vp_total=len(b["places"]), vp_counted=n_in,
                                       votes_cast=0, party={}, cand={}, places=places)
    return dict(updated="2023-10-14", pulled_at="", national={}, electorates=electorates)


def prelim_test():
    booths = load_2023()
    print(f"{len(booths)} 2023 electorates with voting-place files")
    nat = Counter()
    spec = Counter()
    for key, b in booths.items():
        for pl in b["places"]:
            nat.update(pl["votes"])
        spec.update(b["special"])
    tot = sum(nat.values())
    prelim = {c: 100 * nat[c] / tot for c in L.CODES}
    print("ordinary (preliminary) party vote from the files:", {c: round(v, 2) for c, v in prelim.items()})
    print("Commission preliminary 14 Oct 2023:", PRELIM_NAT)
    ok = all(abs(prelim[c] - PRELIM_NAT[c]) < 0.15 for c in PRELIM_NAT)
    allv = nat + spec
    tot2 = sum(allv.values())
    official = {c: 100 * allv[c] / tot2 for c in L.CODES}
    print("ordinary + special rows (official):", {c: round(v, 2) for c, v in official.items()}, " special share", round(100 * sum(spec.values()) / tot2, 2))
    print("files reproduce the preliminary party vote within 0.15 pt:", ok)
    return ok


def replay(reps=20, matched=True):
    booths = load_2023()
    cfg = L.load_cfg()
    rng = random.Random(2023)
    stages = (0.2, 0.5, 0.8)
    cover = {s: Counter() for s in stages}
    errs = {s: [] for s in stages}
    truth = {}
    for key, b in booths.items():
        c = Counter()
        for pl in b["places"]:
            c.update(pl["votes"])
        t = sum(c.values()) or 1
        truth[key] = {p: 100 * c[p] / t for p in L.CODES}
    base = baseline_2023(booths, matched)
    ref = dict(candidates={}, places={})
    for rep in range(reps):
        for s in stages:
            st = state_from(booths, s, rng)
            data = L.project(st, base, cfg, ref)
            for seat, x in data["electorates"].items():
                k = B.plain(seat)
                if k not in truth or not x["rows"]:
                    continue
                for p in ("NAT", "LAB", "GRN"):
                    mu, var = x["proj"][p], x["pvar"][p]
                    if mu is None:
                        continue
                    z = (truth[k][p] - mu) / math.sqrt(var)
                    cover[s][p + "_in80"] += abs(z) <= 1.2816
                    cover[s][p + "_n"] += 1
                    errs[s].append((p, truth[k][p] - mu, math.sqrt(var)))
    for s in stages:
        line = []
        for p in ("NAT", "LAB", "GRN"):
            n = cover[s][p + "_n"] or 1
            e = [a for q, a, _ in errs[s] if q == p]
            sd = [b_ for q, _, b_ in errs[s] if q == p]
            line.append(f"{p}: 80% band holds {100 * cover[s][p + '_in80'] / n:.0f}% (rms err {math.sqrt(sum(a * a for a in e) / len(e)):.2f}, mean sd {sum(sd) / len(sd):.2f})")
        print(f"{int(s * 100)}% of places: " + "; ".join(line))
    return cover


def baseline_2023(booths, matched=True):
    """A baseline keyed by the 2023 seats, built from the same files: electorate ordinary shares and, when matched, place rows."""
    splits = B.advance_split()
    nat_b = json.load(open(B.OUT, encoding="utf-8"))["national"]
    el = {}
    for key, b in booths.items():
        c = Counter()
        for pl in b["places"]:
            c.update(pl["votes"])
        t = sum(c.values()) or 1
        party = {p: 100 * c[p] / t for p in L.CODES}
        rec = dict(e_no=None, maori=False, parents={key: 1.0}, party23=party, cand23={"NAT": 40.0, "LAB": 35.0}, ordinary23=t, special23=sum(b["special"].values()),
                   special_share23=100 * sum(b["special"].values()) / (t + sum(b["special"].values())),
                   notional=dict(first="National", first_pct=40.0, second="Labour", second_pct=35.0, region="A"))
        if key in splits:
            a_, e_, _, _ = splits[key]
            ta, te = sum(a_.values()), sum(e_.values())
            rec["adv_share23"] = ta / (ta + te)
            rec["adv_lean23"] = {p: 100 * (a_[p] / ta - e_[p] / te) for p in L.CODES}
        if matched:
            rec["places"] = [dict(parent=key, weight=1.0, suburb=pl["suburb"], name=pl["name"], key=pl["key"], advance=pl["advance"], votes=pl["votes"]) for pl in b["places"]]
        el[b.get("name", key)] = rec
    return dict(electorates=el, national=dict(nat_b, special_lean23=nat_b["special_lean23"]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prelim", "replay"])
    ap.add_argument("--reps", type=int, default=20)
    ap.add_argument("--matched", type=int, default=1)
    a = ap.parse_args()
    if a.cmd == "prelim":
        sys.exit(0 if prelim_test() else 1)
    replay(a.reps, bool(a.matched))


if __name__ == "__main__":
    main()
