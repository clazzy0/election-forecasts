"""Special-vote stress for the 2026 NZ official count.

Takes the preliminary party-vote counts and electorate tallies, draws the valid special-vote pool,
per-party special-vote ratios (special share / ordinary share) and the close-electorate flips, then
re-runs the Sainte-Lague allocation with overhang to get the official-count seat picture.

Usage: python3 lib/elections/nz/specials.py --n 200000 --seed 1 [--out DIR]
Ratios: 2023 implied (prelim vs official, specials 20.9%): NAT .89 LAB 1.00 GRN 1.35 ACT .79 NZF .71 TOP 1.24 TPM 1.9.
The Overhang 2.17 (Nov 17 2026) projects NAT -1.0, GRN +1.0, NZF -0.5, ACT -0.3, TOP +0.4, LAB 0 on ~405k valid specials,
which implies stronger ratios (NAT .76, GRN 1.52, NZF .64, ACT .81, TOP 1.47) because overseas specials are 25% of the pool.
Centres below sit between the two with the gap as one standard deviation.
"""
import argparse, json, math, os, random, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
from lib.elections.nz.seats import sainte_lague

PRELIM = {"NAT": 706680, "LAB": 710330, "GRN": 321902, "ACT": 264121, "NZF": 236630, "TOP": 144298, "TPM": 13845}
OTHER_PRELIM = 2418565 - sum(PRELIM.values())
ELEC = {"NAT": 42, "LAB": 21, "GRN": 2, "ACT": 1, "NZF": 0, "TOP": 0, "TPM": 5}
RATIO = {  # (centre, sd)
    "NAT": (0.825, 0.07), "LAB": (1.00, 0.05), "GRN": (1.44, 0.10), "ACT": (0.80, 0.06),
    "NZF": (0.68, 0.06), "TOP": (1.35, 0.12), "TPM": (1.9, 0.3),
}
FLIPS = {  # The Overhang 2.17 margins and leans; p = chance the preliminary winner loses
    "Wairarapa": ("NAT", "LAB", 0.55), "Hamilton East": ("NAT", "LAB", 0.45),
    "Mt Roskill": ("LAB", "NAT", 0.12), "Wellington Bays": ("LAB", "GRN", 0.60),
    "Te Tai Tokerau": ("TPM", "GRN", 0.20), "Takanini": ("NAT", "LAB", 0.01), "Whangarei": ("NAT", "LAB", 0.01),
}
HE_GIVEN_WAI = (0.65, 0.20)  # Hamilton East flip chance given Wairarapa flips / holds (correlated swing)


def allocate_official(V, elec):
    """V: party vote counts incl. 'OTH'; returns (seats, house, ent)."""
    total = sum(V.values())
    eligible = {p: v for p, v in V.items() if p != "OTH" and (v / total >= 0.05 or elec.get(p, 0) > 0)}
    ent = sainte_lague(eligible, 120)
    seats = {p: max(ent.get(p, 0), elec.get(p, 0)) for p in PRELIM}
    return seats, sum(seats.values()), ent


def draw(rng, valid_specials):
    ord_total = 2418565
    shares = {p: PRELIM[p] / ord_total for p in PRELIM}
    sp = {}
    for p, (c, sd) in RATIO.items():
        sp[p] = max(0.0, rng.gauss(c, sd)) * shares[p]
    oth = OTHER_PRELIM / ord_total
    s = sum(sp.values()) + oth
    sp = {p: v / s for p, v in sp.items()}
    V = {p: PRELIM[p] + sp[p] * valid_specials for p in PRELIM}
    V["OTH"] = OTHER_PRELIM + (oth / s) * valid_specials
    elec = dict(ELEC)
    wai = rng.random() < FLIPS["Wairarapa"][2]
    he = rng.random() < (HE_GIVEN_WAI[0] if wai else HE_GIVEN_WAI[1])
    flips = []
    for name, (frm, to, p) in FLIPS.items():
        f = wai if name == "Wairarapa" else he if name == "Hamilton East" else rng.random() < p
        if f:
            elec[frm] -= 1; elec[to] += 1; flips.append(name)
    return V, elec, flips


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=100000)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--specials-lo", type=float, default=382000)
    ap.add_argument("--specials-hi", type=float, default=435000)
    ap.add_argument("--out")
    a = ap.parse_args()
    rng = random.Random(a.seed)
    states = {"R_maj": 0, "H_TOP_both": 0, "H_TOP_Ronly": 0, "L_maj": 0, "deadlock": 0}
    right_margin = {}
    seat_hist = {p: {} for p in PRELIM}
    share_sum = {p: 0.0 for p in PRELIM}
    nzf_lose = 0; nat_ent_lose = 0; house_hist = {}
    for _ in range(a.n):
        V, elec, flips = draw(rng, rng.uniform(a.specials_lo, a.specials_hi))
        seats, house, ent = allocate_official(V, elec)
        line = house // 2 + 1
        right = seats["NAT"] + seats["ACT"] + seats["NZF"]
        left4 = seats["LAB"] + seats["GRN"] + seats["TPM"] + seats["TOP"]
        left3 = left4 - seats["TOP"]
        if right >= line: st = "R_maj"
        elif left3 >= line: st = "L_maj"
        elif left4 >= line: st = "H_TOP_both"
        elif right + seats["TOP"] >= line: st = "H_TOP_Ronly"
        else: st = "deadlock"
        states[st] += 1
        m = right - line
        right_margin[m] = right_margin.get(m, 0) + 1
        house_hist[house] = house_hist.get(house, 0) + 1
        for p in PRELIM:
            seat_hist[p][seats[p]] = seat_hist[p].get(seats[p], 0) + 1
            share_sum[p] += V[p] / sum(V.values()) * 100
        nzf_lose += seats["NZF"] < 12
        nat_ent_lose += ent.get("NAT", 0) < 35
    n = a.n
    out = {
        "n": n, "states": {k: round(v / n * 100, 2) for k, v in states.items()},
        "right_minus_line": {str(k): round(v / n * 100, 2) for k, v in sorted(right_margin.items())},
        "house": {str(k): round(v / n * 100, 2) for k, v in sorted(house_hist.items())},
        "seats": {p: {str(k): round(v / n * 100, 1) for k, v in sorted(h.items())} for p, h in seat_hist.items()},
        "mean_share": {p: round(s / n, 2) for p, s in share_sum.items()},
        "p_nzf_loses_seat": round(nzf_lose / n * 100, 1), "p_nat_entitlement_below_35": round(nat_ent_lose / n * 100, 1),
        "inputs": {"ratio": RATIO, "flips": FLIPS, "he_given_wai": HE_GIVEN_WAI, "specials": [a.specials_lo, a.specials_hi]},
    }
    print(json.dumps(out, indent=1))
    if a.out:
        with open(os.path.join(a.out, "specials.json"), "w") as f: json.dump(out, f, indent=1)


if __name__ == "__main__":
    main()
