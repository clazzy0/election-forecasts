"""Government formation: classify each seat draw into a state, then P(PM) = sum_state P(state) x P(PM | state).

The conditional tables (who forms out of each hung state, who leads) are judgment knobs in cfg["formation"];
the seat states come from the simulation. Pure Python.
"""
from collections import Counter

LEGS = ["Christopher Luxon", "Chris Hipkins", "Winston Peters", "Nicola Willis", "Chlöe Swarbrick",
        "David Seymour", "Carmel Sepuloni", "Other"]


def classify(so, ho):
    """so: official seats dict, ho: house size. Returns (state, flags)."""
    N, L, G, A, F, T, M, X = (so.get(k, 0) for k in ("NAT", "LAB", "GRN", "ACT", "NZF", "TOP", "TPM", "TTT"))
    maj = ho // 2 + 1
    right = N + A + F
    lg = L + G
    left = lg + M
    flags = {"NA_TOP": N + A + T >= maj, "surplus": right - maj}
    if N + A >= maj:
        return "R_NA", flags
    if right >= maj:
        return ("R_thin" if right - maj <= 0 else "R_clear"), flags
    if lg >= maj:
        return "L_LG", flags
    if left >= maj:
        return "L_LGM", flags
    if right + X >= maj:
        return "H_TTT", flags
    if lg + T >= maj:
        s = "H_TOP_noM"
    elif left + T >= maj:
        s = "H_TOP_M"
    else:
        return "H_NZF", flags
    flags["right_bigger"] = right > left + X
    return s + ("_Rbig" if flags["right_bigger"] else "_Lbig"), flags


STATE_DOC = {
    "R_clear": "N+A+NZF majority with 1+ seat to spare, N+A alone short",
    "R_thin": "N+A+NZF exactly at the majority line",
    "R_NA": "National + ACT alone majority",
    "H_TOP_M_Rbig": "hung; left needs TOP and TPM; right larger than L+G+TPM+TTT, so a TOP abstention leaves a right minority",
    "H_TOP_M_Lbig": "hung; left needs TOP and TPM; left larger",
    "H_TOP_noM_Lbig": "hung; L+G+TOP is a majority (TPM not needed); left larger",
    "H_TOP_noM_Rbig": "hung; L+G+TOP is a majority; right larger",
    "H_NZF": "hung; left short even with TOP+TPM (only NZF completes it); right survives a TOP abstention",
    "H_TTT": "right short only by the Te Tai Tokerau Party seat",
    "L_LGM": "L+G+TPM majority, L+G short",
    "L_LG": "Labour + Green alone majority",
}


def state_probs(draws):
    c = Counter()
    natop = Counter()
    for d in draws:
        s, f = classify(d["so"], d["ho"])
        c[s] += 1
        natop[s] += f["NA_TOP"]
    n = len(draws)
    return {s: c[s] / n for s in c}, {s: natop[s] / c[s] for s in c}


def _right_pm(st, k):
    if st in ("R_NA", "R_clear", "R_thin"):
        lux = k["luxon_right_majority"][st]
        pm = {"Christopher Luxon": lux, "David Seymour": 0.003, "Winston Peters": 0.002}
        rest = 1 - lux - 0.005
    else:
        lux = k["luxon_hung_right"]
        pm = {"Christopher Luxon": lux, "Winston Peters": 0.01, "David Seymour": 0.005}
        rest = 1 - lux - 0.015
    for n, w in k["new_national_leader"].items():
        pm[n] = pm.get(n, 0) + rest * w
    return pm


def _left_pm(k):
    return dict(k["left_pm"])


def _other_pm(k):
    return dict(k["deadlock_pm"])


def mix(st, k):
    """list of (weight, pm_dist) for a state."""
    if st.startswith("R_"):
        return [(1.0, _right_pm(st, k))]
    if st == "L_LG":
        return [(0.97, _left_pm(k)), (0.03, _other_pm(k))]
    if st == "L_LGM":
        return [(0.94, _left_pm(k)), (0.02, _right_pm("H", k)), (0.04, _other_pm(k))]
    l, r, o = k["hung"][st]
    return [(l, _left_pm(k)), (r, _right_pm(st, k)), (o, _other_pm(k))]


def price(p_state, k, right_shift=0.0):
    p_state = dict(p_state)
    if right_shift:
        rs = [s for s in p_state if s.startswith("R_")]
        hs = [s for s in p_state if not s.startswith("R_")]
        R = sum(p_state[s] for s in rs)
        Hm = 1 - R
        for s in rs:
            p_state[s] *= (R + right_shift) / R
        for s in hs:
            p_state[s] *= (Hm - right_shift) / Hm
    pm = Counter()
    who = Counter()   # left / right / other forms
    for st, ps in p_state.items():
        for w, dist in mix(st, k):
            for n, pw in dist.items():
                pm[n] += ps * w * pw
        if st.startswith("R_"):
            who["right"] += ps
        elif st.startswith("L_"):
            who["left"] += ps * (0.97 if st == "L_LG" else 0.94)
            who["other"] += ps * (0.03 if st == "L_LG" else 0.06)
        else:
            l, r, o = k["hung"][st]
            who["left"] += ps * l
            who["right"] += ps * r
            who["other"] += ps * o
    out = {}
    for leg in LEGS:
        out[leg] = pm.pop(leg, 0.0)
    out["Other"] += sum(pm.values())   # unlisted names
    return {l: 100 * v for l, v in out.items()}, {a: 100 * b for a, b in who.items()}
