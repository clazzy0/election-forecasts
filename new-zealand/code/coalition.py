#!/usr/bin/env python3
"""Coalition legs for Polymarket's "which coalition" event: seat states x who forms x Cabinet shape.

Seat states come from a model.py run's draws.csv and who-forms from cfg["formation"]["hung"]; the Cabinet-shape
conditionals are judgment knobs in cfg["coalition"]. Parties count only with a Cabinet post, per the market rules.

Usage:
  python3 lib/elections/nz/coalition.py --draws PM_RUN/draws.csv --out RUN_DIR [--config lib/elections/nz/config_2026.json]

Writes to --out: model.json (p per leg, market order; not for forecasters), model_coalition_full.json (state and
sensitivity detail, orchestrator only).
"""
import argparse
import csv
import json
import os
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import formation as F  # noqa: E402

LEGS = ["Labour", "Labour + Green", "Labour + Maori", "Labour + NZF", "Labour + Green + Maori", "Labour + Green + NZF",
        "Labour + Maori + NZF", "Labour + Green + Maori + NZF", "National", "National + ACT", "National + NZF",
        "National + Maori", "National + ACT + NZF", "National + ACT + Maori", "National + NZF + Maori",
        "National + ACT + NZF + Maori", "National + Labour", "Other"]
TPM_NEEDED = ("L_LGM", "H_TOP_M_Rbig", "H_TOP_M_Lbig")


def state_probs(path):
    c = Counter(r["state"] for r in csv.DictReader(open(path)))
    n = sum(c.values())
    return {s: v / n for s, v in c.items()}


def who_forms(st, hung):
    """(left, right, deadlock) for a seat state; the tails match formation.mix."""
    if st.startswith("R_"):
        return 0.0, 1.0, 0.0
    if st == "L_LG":
        return 0.97, 0.0, 0.03
    if st == "L_LGM":
        return 0.94, 0.02, 0.04
    return tuple(hung[st])


def left_shape(st, c):
    """P(leg | Labour-led government): Greens and TPM in Cabinet are judged separately, TPM by whether it is needed."""
    g = c["greens_cabinet"]
    t = c["tpm_cabinet_needed"] if st in TPM_NEEDED else c["tpm_cabinet_not_needed"]
    t_g = min(1.0, t * c["tpm_cabinet_given_no_greens_ratio"])
    return {"Labour + Green + Maori": g * t, "Labour + Green": g * (1 - t), "Labour + Maori": (1 - g) * t_g,
            "Labour": (1 - g) * (1 - t_g)}


def price(p_state, cfg, overrides=None):
    c = dict(cfg["coalition"], **(overrides or {}))
    hung = cfg["formation"]["hung"]
    p = Counter()
    who = Counter()
    for st, ps in p_state.items():
        l, r, o = who_forms(st, hung)
        who["left"] += ps * l
        who["right"] += ps * r
        who["deadlock"] += ps * o
        for leg, w in left_shape(st, c).items():
            p[leg] += ps * l * w
        right = c["right_shape_majority"] if st.startswith("R_") else c["right_shape_hung"]
        for leg, w in right.items():
            p[leg] += ps * r * w
        for leg, w in c["deadlock_shape"].items():
            p[leg] += ps * o * w
    return {leg: 100 * p[leg] for leg in LEGS}, {k: 100 * v for k, v in who.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--draws", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--config", default=os.path.join(HERE, "config_2026.json"))
    a = ap.parse_args()
    cfg = json.load(open(a.config, encoding="utf-8"))
    ps = state_probs(a.draws)
    legs, who = price(ps, cfg)
    sens = {}
    for name, ov in (("tpm_cabinet_needed=0.15", {"tpm_cabinet_needed": 0.15}),
                     ("tpm_cabinet_needed=0.50", {"tpm_cabinet_needed": 0.50}),
                     ("greens_cabinet=0.75", {"greens_cabinet": 0.75}),
                     ("greens_cabinet=0.97", {"greens_cabinet": 0.97})):
        sens[name] = {k: round(v, 1) for k, v in price(ps, cfg, ov)[0].items() if v >= 0.5}
    tot = sum(legs.values())
    json.dump({"family": "elections", "market": "which-coalition-will-form-the-next-new-zealand-government",
               "legs": LEGS, "p": [round(legs[l] / tot, 5) for l in LEGS],
               "inputs": {"seat_states_pct": {k: round(100 * v, 2) for k, v in ps.items()}, "draws": a.draws},
               "in_distribution": False, "note": "NZ seat simulation x formation and Cabinet-shape judgment knobs"},
              open(os.path.join(a.out, "model.json"), "w"), indent=1)
    json.dump({"legs_pct": legs, "who_forms_pct": who, "states_pct": ps, "sensitivity": sens, "knobs": cfg["coalition"]},
              open(os.path.join(a.out, "model_coalition_full.json"), "w"), indent=1, ensure_ascii=False)
    for k, v in sorted(legs.items(), key=lambda kv: -kv[1]):
        if v >= 0.1:
            print(f"{k:28s} {v:5.1f}")
    print({k: round(v, 1) for k, v in who.items()})


if __name__ == "__main__":
    main()
