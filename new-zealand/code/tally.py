#!/usr/bin/env python3
"""Bottom-up check of the live fair: each general seat's notional NAT-LAB margin plus its same-booth candidate swing, shrunk to the
national mean by votes in. Independent of the ensemble in live.py.

  python3 lib/elections/nz/tally.py
"""
import json
import math
import os
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import feed as FEED  # noqa: E402
import live as L  # noqa: E402

SHRINK_VOTES = 4000


def main():
    base = json.load(open(os.path.join(L.DATA, "baseline_2026.json"), encoding="utf-8"))
    state = json.load(open(FEED.STATE, encoding="utf-8"))
    ref = FEED.load_ref()
    cfg = L.load_cfg()
    cutoff = cfg["live"]["cutoff_nzdt"]
    now, then = Counter(), Counter()
    seats = {}
    for e in state["electorates"].values():
        b = base["electorates"].get(e["name"])
        if not b or not b.get("places"):
            continue
        mt = {}
        for pl in b["places"]:
            for k in (pl["key"], L.venue_key(pl["name"])):
                mt.setdefault((k, pl["advance"]), pl)
        for pl in e["places"].values():
            tot = sum(pl["party"].values())
            if tot < 50:
                continue
            addr = (ref["places"].get(pl["vp_id"]) or {}).get("address", "")
            clock = L.received_clock(pl.get("received"))
            early = bool(clock and clock < cutoff)
            m = None
            for was_adv in (early, not early):
                m = mt.get((L.FEED_plain(addr), was_adv)) or mt.get((L.venue_key(addr), was_adv))
                if m:
                    break
            if not m or sum(m["votes"].values()) < 50:
                continue
            for c, v in pl["party"].items():
                now[c if c in L.CODES else "OTH"] += v
            then.update(m["votes"])
            cv = Counter()
            for cn, v in pl["cand"].items():
                cv[ref["candidates"].get(cn, {}).get("code", "IND")] += v
            tc, tp = sum(cv.values()), sum((m.get("cand") or {}).values())
            if tc and tp:
                d = 100 * (cv["NAT"] - cv["LAB"]) / tc - 100 * (m["cand"].get("NAT", 0) - m["cand"].get("LAB", 0)) / tp
                seats.setdefault(e["name"], []).append((d, tc))
    ta, tb = sum(now.values()), sum(then.values())
    print(f"same-booth votes {ta}: " + ", ".join(f"{c} {100 * now[c] / ta:.1f} ({100 * now[c] / ta - 100 * then[c] / tb:+.1f})" for c in L.CODES))
    per = {s: (sum(d * t for d, t in v) / sum(t for _, t in v), sum(t for _, t in v)) for s, v in seats.items()}
    mean = sum(d * t for d, t in per.values()) / sum(t for _, t in per.values())
    nat, lab, close = 0, 0, []
    for seat, b in base["electorates"].items():
        if L.seat_kind(cfg, seat) != "general":
            continue
        n = b["notional"]
        m0 = (n["first_pct"] - n["second_pct"]) * (1 if n["first"] == "National" else -1)
        sw = mean
        if seat in per:
            d, t = per[seat]
            g = t / (t + SHRINK_VOTES)
            sw = g * d + (1 - g) * mean
        m = m0 + sw
        nat, lab = nat + (m > 0), lab + (m <= 0)
        if abs(m) < 4:
            close.append((seat, round(m, 1)))
    print(f"NAT-LAB candidate swing {mean:+.2f} over {len(per)} seats; general seats NAT {nat} LAB {lab}; close {sorted(close, key=lambda x: abs(x[1]))}")
    day_test(base, state, ref)


def day_test(base, state, ref):
    """Same-venue swing at venues with only an election-day row in 2023, by region, against venues with only an advance row."""
    groups = {}

    def add(g, now, then):
        a = groups.setdefault(g, [Counter(), Counter(), 0])
        for c, v in now.items():
            a[0][c if c in L.CODES else "OTH"] += v
        a[1].update(then)
        a[2] += 1

    for e in state["electorates"].values():
        b = base["electorates"].get(e["name"])
        if not b or not b.get("places"):
            continue
        mt = {}
        for pl in b["places"]:
            for k in (pl["key"], L.venue_key(pl["name"])):
                rows = mt.setdefault(k, [])
                if pl not in rows:
                    rows.append(pl)
        for pl in e["places"].values():
            tot = sum(pl["party"].values())
            if tot < 30:
                continue
            addr = (ref["places"].get(pl["vp_id"]) or {}).get("address", "")
            c = mt.get(L.FEED_plain(addr)) or mt.get(L.venue_key(addr)) or []
            adv, ed = [r for r in c if r["advance"]], [r for r in c if not r["advance"]]
            if ed and not adv:
                r = min(ed, key=lambda r: abs(math.log(tot / max(sum(r["votes"].values()), 1))))
                if 0.4 < tot / max(sum(r["votes"].values()), 1) < 2.2:
                    add("election day " + b["notional"].get("region", "?"), pl["party"], r["votes"])
                    add("election day all", pl["party"], r["votes"])
            elif adv and not ed:
                add("advance only", pl["party"], adv[0]["votes"])
    for g, (a, t, k) in sorted(groups.items()):
        ta, tb = sum(a.values()), sum(t.values())
        right = sum(100 * a[c] / ta - 100 * t[c] / tb for c in ("NAT", "ACT", "NZF"))
        print(f"{g}: {k} booths {ta} votes, right bloc {right:+.1f}; " + ", ".join(f"{c} {100 * a[c] / ta - 100 * t[c] / tb:+.1f}" for c in ("NAT", "LAB", "GRN", "ACT", "NZF", "TOP")))


if __name__ == "__main__":
    main()
