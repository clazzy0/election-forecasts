#!/usr/bin/env python3
"""NZ election model for a fair-value run: polls -> seat simulation -> formation -> model.json / model.md.

Usage:
  python3 lib/elections/nz/model.py --polls RUN_DIR/polls_2026.csv [--calib RUN_DIR/poll_calibration.csv]
         --out RUN_DIR [--config lib/elections/nz/config_2026.json] [--as-of YYYY-MM-DD] [--n 100000] [--sens]
         [--adjust-from-calib SHRINK]

Writes to --out:
  model.json   p per Polymarket leg (market order), inputs, in_distribution=false   (never shown to forecasters)
  model.md     inputs only: poll table, aggregate, house effects, calibration, electorate inputs, seat-state table
  model_full.json  everything incl. PM output and sensitivities (orchestrator only)
  draws.csv    per-draw seats, votes, electorates
"""
import argparse
import copy
import csv
import json
import os
import sys
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import polls as P  # noqa: E402
import sim as S  # noqa: E402
import formation as F  # noqa: E402

PARTIES = S.PARTIES


def centres_from(fit, cfg, adjust):
    c = {p: fit["centres"].get(p, 0.0) for p in PARTIES if p != "TTT"}
    for p in cfg.get("use_simple_average_for", []):   # tiny parties: a fitted trend on 0-2% prints is noise
        c[p] = fit["simple_average"].get(p, c[p])
    c["TTT"] = cfg["ttt_centre"]
    c = {p: v + adjust.get(p, 0.0) for p, v in c.items()}
    tot = sum(c.values())
    return {p: v * 100.0 / tot for p, v in c.items()}


def write_draws(draws, path):
    with open(path, "w", newline="") as fh:
        wr = csv.writer(fh)
        E = ("NAT", "LAB", "GRN", "ACT", "NZF", "TPM", "TTT")
        wr.writerow(["draw"] + [f"v_{p}" for p in S.LISTP] + [f"s_{p}" for p in S.LISTP] + ["ind", "house"]
                    + [f"sp_{p}" for p in S.LISTP] + ["ind_p", "house_p"] + [f"e_{p}" for p in E] + ["state"])
        for i, d in enumerate(draws):
            st, _ = F.classify(d["so"], d["ho"])
            wr.writerow([i] + [round(d["V"][p], 2) for p in S.LISTP] + [d["so"][p] for p in S.LISTP] + [d["ind_o"], d["ho"]]
                        + [d["sp"][p] for p in S.LISTP] + [d["ind_p"], d["hp"]] + [d["eo"].get(p, 0) for p in E] + [st])


def md_table(headers, rows):
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    for r in rows:
        out.append("| " + " | ".join(str(x) for x in r) + " |")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--polls", required=True)
    ap.add_argument("--calib")
    ap.add_argument("--out", required=True)
    ap.add_argument("--config", default=os.path.join(HERE, "config_2026.json"))
    ap.add_argument("--as-of", default=date.today().isoformat())
    ap.add_argument("--since", default="2026-08-01")
    ap.add_argument("--half-life", type=float, default=14.0)
    ap.add_argument("--ridge", type=float, default=2.0)
    ap.add_argument("--n", type=int)
    ap.add_argument("--seed", type=int)
    ap.add_argument("--adjust-from-calib", type=float, default=None,
                    help="replace cfg.poll_adjust for NAT/LAB/GRN/NZF/ACT with -SHRINK x historical bias (enrolment trims kept for TOP/TPM/OTH)")
    ap.add_argument("--sens", action="store_true")
    a = ap.parse_args()
    cfg = json.load(open(a.config, encoding="utf-8"))
    notional = json.load(open(os.path.join(HERE, "notional_2023_on_2025.json"), encoding="utf-8"))
    as_of = date.fromisoformat(a.as_of)
    rows = P.load_polls(a.polls, a.since)
    fit = P.fit(rows, as_of, a.half_life, a.ridge)
    calib = P.load_calibration(a.calib) if a.calib else None
    adjust = {k: v for k, v in cfg["poll_adjust"].items() if not k.startswith("_")}   # structural trims
    calib_adj = {}
    if a.adjust_from_calib is not None and calib:
        for p, s in calib["stats"].items():
            if s["n"] >= 3:
                calib_adj[p] = round(-a.adjust_from_calib * s["bias"], 2)
                adjust[p] = round(adjust.get(p, 0.0) + calib_adj[p], 2)
    C = centres_from(fit, cfg, adjust)
    n = a.n or cfg["n_draws"]
    draws, C_used, Sc = S.simulate(cfg, notional, C, n=n, seed=a.seed)
    summ = S.summarize(draws)
    p_state, natop = F.state_probs(draws)
    k = cfg["formation"]
    pm, who = F.price(p_state, k)

    # sensitivities (seat model 20k draws each; formation knobs on the base draws)
    sens = {}
    if a.sens:
        grid = [("nat_lab_shift=-3 (Lab +1.5, Nat -1.5)", dict(nat_lab_shift=-3.0)),
                ("nat_lab_shift=+3", dict(nat_lab_shift=3.0)),
                ("top_shift=-1.5", dict(top_shift=-1.5)),
                ("top_shift=+1.5", dict(top_shift=1.5)),
                ("k_mean=0.35 (National candidates hold up)", dict(k_mean=0.35)),
                ("k_mean=0.65", dict(k_mean=0.65)),
                ("nat_partner_shift=+2 (Nat -2, ACT/NZF +1 each)", dict(nat_partner_shift=2.0))]
        for label, kw in grid:
            dd, _, _ = S.simulate(cfg, notional, C, n=20000, seed=11, **kw)
            ps, _ = F.state_probs(dd)
            pm2, who2 = F.price(ps, k)
            sm = S.summarize(dd)
            sens[label] = {"right_majority": sm["bloc_official"]["right_NAT_ACT_NZF"],
                           "left_majority": sm["bloc_official"]["left_LAB_GRN_TPM"],
                           "nat_electorates_p50": sm["quantiles_p10_p50_p90"]["nat_electorates"][1],
                           "Luxon": round(pm2["Christopher Luxon"], 1), "Hipkins": round(pm2["Chris Hipkins"], 1)}
        fgrid = {
            "TOP leans right-minority (Rbig left 45)": {"hung": {**k["hung"], "H_TOP_M_Rbig": [0.45, 0.47, 0.08], "H_TOP_noM_Rbig": [0.55, 0.39, 0.06]}},
            "TOP firmly left (Rbig left 80)": {"hung": {**k["hung"], "H_TOP_M_Rbig": [0.80, 0.14, 0.06], "H_TOP_noM_Rbig": [0.85, 0.10, 0.05]}},
            "Luxon survives hung-right 35": {"luxon_hung_right": 0.35},
            "Luxon survives hung-right 75": {"luxon_hung_right": 0.75},
            "right majority -10 pts": {"_right_shift": -0.10},
            "right majority +10 pts": {"_right_shift": 0.10},
        }
        for label, ch in fgrid.items():
            kk = copy.deepcopy(k)
            rs = ch.pop("_right_shift", 0.0)
            kk.update(ch)
            pm2, _ = F.price(p_state, kk, right_shift=rs)
            sens[label] = {"Luxon": round(pm2["Christopher Luxon"], 1), "Hipkins": round(pm2["Chris Hipkins"], 1)}

    os.makedirs(a.out, exist_ok=True)
    inputs = {
        "as_of": a.as_of, "n_polls": fit["n_polls"], "pollsters": fit["pollsters"],
        "poll_aggregate_house_adjusted": {p: round(v, 2) for p, v in fit["centres"].items()},
        "simple_average": {p: round(v, 2) for p, v in fit["simple_average"].items()},
        "slope_per_month": {p: round(v, 2) for p, v in fit["slope_per_month"].items()},
        "house_effects": {pr: {p: round(v, 1) for p, v in h.items()} for pr, h in fit["house"].items()},
        "poll_adjust_total": adjust, "poll_adjust_from_calibration": calib_adj, "poll_adjust_structural": {k: v for k, v in cfg["poll_adjust"].items() if not k.startswith("_")}, "centres": {p: round(v, 2) for p, v in C_used.items()},
        "central_candidate_swing_S": round(Sc, 2), "n_draws": n,
        "calibration": (calib["stats"] if calib else None),
    }
    legs = F.LEGS
    model = {"family": "elections", "market": "next-prime-minister-of-new-zealand-174", "legs": legs,
             "p": [round(pm[l] / 100.0, 4) for l in legs], "inputs": inputs, "in_distribution": False,
             "note": "one-off NZ MMP seat simulation + formation tree; formation conditionals are judgment"}
    json.dump(model, open(os.path.join(a.out, "model.json"), "w"), indent=1, ensure_ascii=False)
    full = {"model": model, "pm_pct": {l: round(v, 2) for l, v in pm.items()}, "who_forms_pct": {w: round(v, 1) for w, v in who.items()},
            "states_pct": {s: round(100 * v, 2) for s, v in sorted(p_state.items(), key=lambda x: -x[1])},
            "natop_given_state": {s: round(100 * v, 1) for s, v in natop.items()},
            "seat_summary": summ, "sensitivity": sens, "formation_knobs": k, "poll_fit": fit,
            "calibration": calib}
    json.dump(full, open(os.path.join(a.out, "model_full.json"), "w"), indent=1, ensure_ascii=False)
    write_draws(draws, os.path.join(a.out, "draws.csv"))

    # ---- model.md: inputs only
    L = ["# Systematic prior M: inputs only (output withheld on purpose)", "",
         f"Source: `lib/elections/nz/model.py` (poll aggregate with house effects -> {n:,} party-vote draws -> 71 electorates -> Sainte-Laguë with overhang -> formation states). "
         f"As of {a.as_of}. The PM probabilities and the formation conditionals are withheld; forecasters supply their own formation judgment. in_distribution = false (one-off model).", "",
         "## Polls used (fieldwork end >= %s; shares renormalised to 100)" % a.since]
    L.append(md_table(["end", "start", "pollster", "n", "NAT", "LAB", "GRN", "ACT", "NZF", "TOP", "TPM", "OTH", "weight"],
                      [[r["end"], r["start"] or "", r["pollster"], int(r["n"])] + [round(r["shares"][p], 1) for p in P.PARTIES]
                       + [fit["weights"][f"{r['end'].isoformat()} {r['pollster']}"]] for r in rows]))
    L += ["", "## Aggregate", md_table(["", *P.PARTIES],
                                       [["house-adjusted trend at as_of"] + [round(fit["centres"][p], 2) for p in P.PARTIES],
                                        ["simple weighted average"] + [round(fit["simple_average"][p], 2) for p in P.PARTIES],
                                        ["slope, points per month"] + [round(fit["slope_per_month"][p], 2) for p in P.PARTIES],
                                        ["structural trim (enrolment rule, 2026)"] + [cfg["poll_adjust"].get(p, 0.0) for p in P.PARTIES],
                                        ["calibration adjustment (-%s x historical bias)" % a.adjust_from_calib] + [calib_adj.get(p, 0.0) for p in P.PARTIES],
                                        ["total adjustment"] + [adjust.get(p, 0.0) for p in P.PARTIES],
                                        ["simulation centre"] + [round(C_used[p], 2) for p in P.PARTIES]])]
    L += ["", f"Method: weighted ridge least squares per party (weight sqrt(n/1000) x 0.5^(age/{a.half_life:g} days), ridge {a.ridge:g} on house effects, house effects sum to zero so the aggregate is anchored to the all-pollster mean). TTT centre {cfg['ttt_centre']}.",
          "", "## House effects (points vs all-pollster mean, shrunk)",
          md_table(["pollster", *P.PARTIES], [[pr] + [round(fit["house"][pr][p], 1) for p in P.PARTIES] for pr in fit["pollsters"]])]
    if calib:
        L += ["", "## Calibration: final-poll average minus result, past elections",
              md_table(["election", "pollsters", "NAT", "LAB", "GRN", "NZF", "ACT"],
                       [[el, d["n_pollsters"]] + [round(d["error"].get(p, float("nan")), 1) for p in ("NAT", "LAB", "GRN", "NZF", "ACT")] for el, d in calib["per_election"].items()]),
              "", md_table(["party", "elections", "bias", "rms"], [[p, s["n"], round(s["bias"], 2), round(s["rms"], 2)] for p, s in calib["stats"].items()])]
    VE = cfg["vote_error"]
    L += ["", "## Vote error structure", f"Student-t (df {VE['df']}) bloc swing with loadings {VE['b']}; National-vs-partners transfer {VE['w']}; Labour-vs-Green transfer {VE['v']}; party noise sd {VE['e']}.",
          "Implied official-vote p10/p50/p90: " + json.dumps({k_: v for k_, v in summ["quantiles_p10_p50_p90"].items() if k_.startswith("vote_") or k_ == "nat_minus_lab"}),
          "", "## Electorate model inputs",
          f"Candidate swing S = k x ({cfg['candidate_swing']['nat_2023']} - NAT vote) + {cfg['candidate_swing']['labc_mean']} (+{cfg['candidate_swing']['labc_lab']} x Labour surprise) + noise sd {cfg['candidate_swing']['labc_sd']}; k ~ N({cfg['candidate_swing']['k_mean']}, {cfg['candidate_swing']['k_sd']}); central S = {Sc:.2f}. Seat noise sd {cfg['candidate_swing']['seat_sd']}, region sd {cfg['candidate_swing']['region_sd']}. Notional 2023 results on 2025 boundaries (Tallyroom): 45 NAT, 16 LAB, 6 TPM, 2 GRN, 2 ACT.",
          "", "General-seat overrides (expected Nat-Lab margin at central swing):",
          md_table(["seat", "exp/shift", "why"], [[s, o.get("exp", o.get("shift")), o["why"]] for s, o in cfg["general_overrides"].items() if not s.startswith("_")]),
          "", "Special seats:", md_table(["seat", "type", "inputs", "why"], [[s, o["type"], o.get("exp", o.get("cands")), o["why"]] for s, o in cfg["special_seats"].items() if not s.startswith("_")]),
          "", "Maori seats (candidate shares, sd %s, TPM common factor sd %s):" % (cfg["maori_seats"]["sd"], cfg["maori_seats"]["tpm_common_sd"]),
          md_table(["seat", "shares", "source"], [[s, c, cfg["maori_seats"]["notes"].get(s, "")] for s, c in cfg["maori_seats"]["seats"].items()]),
          "", f"Specials (prelim minus official): party vector {cfg['specials']['party']} scaled by s ~ N({cfg['specials']['s_mean']}, {cfg['specials']['s_sd']}); National electorate margins +{cfg['specials']['nat_margin']}s.",
          "", "## Seat-model outputs (inputs to the PM question)",
          f"- National electorates p10/p50/p90 {summ['quantiles_p10_p50_p90']['nat_electorates']}; P(National overhang) {summ['flags_pct']['NAT_overhang']}%; overhang distribution {summ['nat_overhang']}",
          f"- House size p10/p50/p90 {summ['quantiles_p10_p50_p90']['house']}; TPM overhang {summ['flags_pct']['TPM_overhang']}%; P(TOP < 5%) {summ['flags_pct']['TOP_below_5']}%; NZF < 5% {summ['flags_pct']['NZF_below_5']}%; ACT < 5% {summ['flags_pct']['ACT_below_5']}%",
          f"- Mean seats {summ['mean_seats']}; right bloc p10/p50/p90 {summ['quantiles_p10_p50_p90']['right_bloc']}, left bloc {summ['quantiles_p10_p50_p90']['left_bloc']}",
          f"- Bloc majorities (official count): {summ['bloc_official']}",
          f"- Right-bloc surplus over the majority line (seats): {summ['right_surplus_vs_majority']}",
          f"- Competitive seats (P winner): " + "; ".join(f"{s} {w}" for s, w in summ["seat_winners"].items() if max(w.values()) < 85),
          "", "## Seat states, official count (formation conditionals withheld)",
          md_table(["state", "definition", "P(state) %", "P(N+A+TOP majority | state) %"],
                   [[s, F.STATE_DOC.get(s, ""), round(100 * p_state[s], 1), round(100 * natop[s], 1)] for s in sorted(p_state, key=lambda s: -p_state[s])])]
    if sens:
        L += ["", "## Seat-model sensitivity (right/left majority %, National electorates median; PM columns withheld)",
              md_table(["scenario", "right majority", "left majority", "Nat electorates p50"],
                       [[lab, v["right_majority"], v["left_majority"], v["nat_electorates_p50"]] for lab, v in sens.items() if "right_majority" in v])]
    open(os.path.join(a.out, "model.md"), "w", encoding="utf-8").write("\n".join(L) + "\n")
    print("states:", full["states_pct"])
    print("who forms:", full["who_forms_pct"])
    print("PM:", full["pm_pct"])
    print("centres:", inputs["centres"])
    print("nat electorates:", summ["quantiles_p10_p50_p90"]["nat_electorates"], "right maj:", summ["bloc_official"]["right_NAT_ACT_NZF"])
    if sens:
        for lab, v in sens.items():
            print(f"  {lab:50s} {v}")


if __name__ == "__main__":
    main()
