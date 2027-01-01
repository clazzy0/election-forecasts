#!/usr/bin/env python3
"""Election-night estimator for the 2026 NZ general election.

Layers:
  1. project(state, base, ...)   data layer. Per electorate: reported places vs their 2023 baseline (matched place, else the
                                 electorate's 2023 figure for that place type, advance or election day), the electorate's
                                 swing shrunk toward the national swing, outstanding places projected by 2023 size.
                                 Gives a projected final preliminary (election-night) count per electorate and nationally,
                                 each with a variance.
  2. estimate(data, ...)         model layer. The pre-election draws (sim.draw_latent with the Nov 4 run's poll centres) are
                                 the prior ensemble; each projected quantity is an observation of the draw's latent
                                 variables (national party vote, candidate swing S, region effects, per-seat noise) and the
                                 ensemble is conditioned with Kalman updates (exact for the Gaussian pieces, perturbed
                                 observations). With no data the prior comes back unchanged, so the pre-count output is the
                                 Nov 4 fair value. Then seats_from(): specials, Sainte-Laguë, overhang, formation.
  3. outputs                     P(Luxon), P(Hipkins), bloc majorities on the night count and the projected official count,
                                 seat ladders, winner / 2nd / 3rd, coalition legs, party-vote legs, per-electorate table,
                                 all with p10/p50/p90 bands.

  python3 lib/elections/nz/live.py                      current feed_state.json -> print + data/elections/nz2026/live.json
  python3 lib/elections/nz/live.py --state X.json       any state in feed.py's shape (replay, tests)
  python3 lib/elections/nz/live.py --n 40000 --seed 7
Knobs (noise constants and shrinkage) live in cfg["live"] of config_2026.json; replay2023.py tunes them.
"""
import argparse
import json
import math
import os
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
DATA = os.path.join(ROOT, "data", "elections", "nz2026")
sys.path.insert(0, HERE)
import sim as S  # noqa: E402
import formation as F  # noqa: E402
import coalition as CO  # noqa: E402
import feed as FEED  # noqa: E402
from seats import LISTP  # noqa: E402

CODES = ["NAT", "LAB", "GRN", "ACT", "NZF", "TOP", "TPM", "OTH"]
OBS_CODES = ["NAT", "LAB", "GRN", "ACT", "NZF", "TOP", "TPM"]
PM_RUN = os.path.join(ROOT, "runs", "elections", "nz-next-pm-20261104")   # fallback when cfg live.prior_run is unset
DEFAULT_LIVE = {
    "_doc": "Noise constants for live.py, in points of share. booth_sd_matched: a place's 2026 swing around its electorate's swing "
            "when its own 2023 result is the baseline; booth_sd_unmatched: when the electorate's 2023 figure for the place type is "
            "the baseline (level dispersion between places). elec_sd: electorate swings around the national swing. adv_lean_sd: "
            "uncertainty of the 2026 advance-minus-election-day differential vs 2023. growth: ordinary votes 2026 / 2023 per "
            "electorate, prior mean and sd (2026 enrolment rule moves late enrolees out of the special pool). cutoff_nzdt: places "
            "received before this clock time are advance places when nothing else says.",
    "booth_sd_matched": 3.0, "booth_sd_unmatched": 9.0, "elec_sd": 3.0, "elec_sd_margin": 4.5,
    "adv_lean_sd": 1.5, "growth_mean": 1.05, "growth_sd": 0.06, "cutoff_nzdt": "19:40", "min_var": 0.0025,
    "cand_lean_scale": 0.8, "sys_sd_nat": 1.5, "sys_sd_elec": 3.0,
}


# ---------------------------------------------------------------- helpers
def load_cfg(path=None):
    cfg = json.load(open(path or os.path.join(HERE, "config_2026.json"), encoding="utf-8"))
    cfg.setdefault("live", {})
    for k, v in DEFAULT_LIVE.items():
        cfg["live"].setdefault(k, v)
    return cfg


def prior_run(cfg=None):
    """The model.py run the prior comes from: cfg live.prior_run (relative to the repo root), else the Nov 4 run."""
    rel = ((cfg or {}).get("live") or {}).get("prior_run")
    return os.path.join(ROOT, rel) if rel else PM_RUN


def centres_from_run(run=PM_RUN):
    mf = json.load(open(os.path.join(run, "model_full.json"), encoding="utf-8"))
    return mf["model"]["inputs"]["centres"], mf


def precount_fair(cfg, mf):
    """PM fair before any place has reported: the prior run's own 100,000-draw PM output with the forecaster offset. Used
    as the shown fair until the count starts, so the pre-election number moves only when model.py is re-run, never with
    the live estimator's sample size or seed."""
    anchor = cfg["live"].get("pm_anchor", {})
    return {l: round(anchored(v, anchor.get(l)), 2) for l, v in mf["pm_pct"].items()}


def shares_of(c, keys=CODES):
    t = sum(c.values()) or 1
    out = {k: 100.0 * c.get(k, 0) / t for k in keys}
    out["OTH"] = 100.0 * sum(v for k, v in c.items() if k not in keys or k == "OTH") / t
    return out


def received_clock(ts):
    """Local clock 'HH:MM' from the feed's time_received (ISO, NZ local), or None."""
    if not ts:
        return None
    m = ts.replace("T", " ").split(" ")
    for part in m:
        if ":" in part:
            return part[:5]
    return None


def wmean(pairs):
    w = sum(p[1] for p in pairs)
    return (sum(v * n for v, n in pairs) / w, w) if w else (0.0, 0.0)


def q(xs, qs=(0.1, 0.5, 0.9)):
    xs = sorted(xs)
    return [xs[min(int(p * len(xs)), len(xs) - 1)] for p in qs]


# ---------------------------------------------------------------- 1. projection (data layer)
def seat_kind(cfg, seat):
    if seat in cfg["maori_seats"]["seats"]:
        return "maori"
    if seat in cfg["special_seats"]:
        return cfg["special_seats"][seat]["type"]
    return "general"


def base_cand(base_e, cfg, seat):
    """2023 candidate shares by party on 2026 boundaries: electorate mix of parents, with the two notional leaders shifted
    so their gap equals the Tallyroom notional margin."""
    c = dict(base_e["cand23"])
    n = base_e["notional"]
    code = {"National": "NAT", "Labour": "LAB", "Green": "GRN", "ACT": "ACT", "NZ First": "NZF", "Te Pāti Māori": "TPM"}
    a, b = code.get(n["first"]), code.get(n["second"])
    if a in c and b in c:
        gap = n["first_pct"] - n["second_pct"]
        cur = c[a] - c[b]
        c[a] += (gap - cur) / 2
        c[b] -= (gap - cur) / 2
    return c


def type_baselines(share, adv_share, lean, scale=1.0):
    """(advance shares, election-day shares) around an all-ordinary share, given advance share a and advance-minus-eday lean."""
    adv = {k: share.get(k, 0) + (1 - adv_share) * lean.get(k, 0) * scale for k in share}
    eday = {k: share.get(k, 0) - adv_share * lean.get(k, 0) * scale for k in share}
    return adv, eday


def project(state, base, cfg, ref, log=lambda *a: None):
    L = cfg["live"]
    nat = base["national"]
    cands = ref["candidates"]
    cutoff = L["cutoff_nzdt"]
    elecs = {}
    by_name = {e["name"]: (k, e) for k, e in state["electorates"].items()}
    # pass 1: per-electorate swings from reported places
    for seat, b in base["electorates"].items():
        e_no, e = by_name.get(seat, (None, None))
        kind = seat_kind(cfg, seat)
        sp_lean = nat["special_lean23"]
        ssh = b["special_share23"] / 100.0
        p_ord = {c: b["party23"].get(c, 0) - ssh * sp_lean.get(c, 0) for c in CODES}   # 2023 ordinary (prelim) shares
        c_all = base_cand(b, cfg, seat)
        c_ord = {c: v - ssh * sp_lean.get(c, 0) * L["cand_lean_scale"] for c, v in c_all.items()}
        a = b.get("adv_share23", nat["adv_share23"])
        lean = b.get("adv_lean23", nat["adv_lean23"])
        p_adv, p_eday = type_baselines(p_ord, a, lean)
        c_adv, c_eday = type_baselines(c_ord, a, lean, L["cand_lean_scale"])
        matched = {}   # key -> 2023 places at that venue: one can hold both an advance and an election-day place
        for pl in b.get("places", []):
            for k_ in (pl["key"], venue_key(pl["name"])):
                rows_ = matched.setdefault(k_, [])
                if pl not in rows_:
                    rows_.append(pl)
        rows = []
        R_party, R_cand = Counter(), Counter()
        n_adv_votes = 0
        if e:
            for key, pl in e["places"].items():
                tot = sum(pl["party"].values())
                if tot <= 0:   # listed but nothing counted yet (or a zero-vote place): no information
                    continue
                clock = received_clock(pl.get("received"))
                addr = (ref["places"].get(pl["vp_id"]) or {}).get("address", "")
                # advance hubs keep reporting long after the first half hour, so the clock alone misfiles them: pick the 2023 row
                # at this venue closest in size (an advance hub polls thousands, an election-day booth hundreds)
                early = bool(clock and clock < cutoff) or "advance" in addr.lower()
                m = None
                if addr:
                    cands_ = matched.get(FEED_plain(addr)) or matched.get(venue_key(addr)) or []
                    if cands_:
                        # a 2026 place is cumulative: its advance tranches, then the booth's own votes on the day, in one file
                        if len(cands_) > 1:
                            both = dict(cands_[0], advance=True, votes=dict(sum((Counter(r["votes"]) for r in cands_), Counter())),
                                        cand=dict(sum((Counter(r.get("cand") or {}) for r in cands_), Counter())))
                            cands_ = cands_ + [both]
                        m = min(cands_, key=lambda r: abs(math.log(max(tot, 1) / max(sum(r["votes"].values()), 1))))
                adv = m["advance"] if m else (early or tot >= L["adv_min_votes"])
                psh = shares_of(pl["party"])
                cv = Counter()
                for c_no, v in pl["cand"].items():
                    cv[cands.get(c_no, {}).get("code", "IND")] += v
                csh = shares_of(cv, list(cv.keys()))
                if m:
                    bp = shares_of(m["votes"])
                    sd = L["booth_sd_matched"]
                else:
                    bp = p_adv if adv else p_eday
                    sd = L["booth_sd_unmatched"]
                bc = c_adv if adv else c_eday
                if m and sum((m.get("cand") or {}).values()):
                    bc = shares_of(m["cand"], list(m["cand"].keys()))
                rows.append(dict(key=key, votes=tot, cvotes=sum(cv.values()), adv=adv, matched=bool(m), sd=sd,
                                 sw_p={c: psh[c] - bp.get(c, 0) for c in CODES},
                                 sw_c={c: csh.get(c, 0) - bc.get(c, 0) for c in set(csh) | set(bc)}))
                R_party.update(pl["party"])
                R_cand.update(cv)
                if adv:
                    n_adv_votes += tot
        R = sum(R_party.values())
        sw_p, var_p = {}, {}
        for c in CODES:
            if rows:
                mu, w = wmean([(r["sw_p"][c], r["votes"]) for r in rows])
                var = sum((r["sd"] * r["votes"] / w) ** 2 for r in rows)   # booth noise, independent places
            else:
                mu, var = 0.0, None
            sw_p[c], var_p[c] = mu, var
        sw_c, var_c = {}, {}
        ckeys = set(c_ord) | {k for r in rows for k in r["sw_c"]}
        for c in ckeys:
            if rows:
                mu, w = wmean([(r["sw_c"].get(c, 0.0), r["cvotes"]) for r in rows])
                var = sum((r["sd"] * 1.3 * r["cvotes"] / max(w, 1)) ** 2 for r in rows)
            else:
                mu, var = 0.0, None
            sw_c[c], var_c[c] = mu, var
        elecs[seat] = dict(e_no=e_no, kind=kind, rows=rows, R=R, R_party=dict(R_party), R_cand=dict(R_cand), n_adv_votes=n_adv_votes,
                           p_ord=p_ord, p_adv=p_adv, p_eday=p_eday, c_ord=c_ord, c_adv=c_adv, c_eday=c_eday, adv_share=a,
                           sw_p=sw_p, var_p=var_p, sw_c=sw_c, var_c=var_c, ordinary23=b["ordinary23"],
                           vp_total=(e or {}).get("vp_total", 0), vp_counted=(e or {}).get("vp_counted", 0), final=(e or {}).get("final", False),
                           notional=b["notional"])
    # pass 2: national swing (data only) per party, weighted by reported votes
    nat_sw, nat_var = {}, {}
    with_data = [x for x in elecs.values() if x["rows"]]
    # noise constants are in points for a party near 30%; a share's noise goes with sqrt(share), so a 6% party gets about 0.45 of it
    R_all = sum(x["R"] for x in with_data)
    sc = {c: min(1.0, math.sqrt(max(100.0 * sum(x["R_party"].get(c, 0) for x in with_data) / R_all, 1.0) / 30.0)) if R_all else 1.0 for c in CODES}
    for c in CODES:
        pairs = [(x["sw_p"][c], x["R"]) for x in with_data]
        if pairs:
            mu, w = wmean(pairs)
            # between-electorate dispersion plus the booth part, over the effective number of electorates
            n_eff = w ** 2 / sum(n ** 2 for _, n in pairs)
            var = (L["elec_sd"] ** 2 / n_eff + sum((x["var_p"][c] * (x["R"] / w) ** 2) for x in with_data)) * sc[c] ** 2
        else:
            mu, var = 0.0, None
        nat_sw[c], nat_var[c] = mu, var
    # candidate-margin national swing (NAT-LAB), general seats only
    pairs = [(x["sw_c"].get("NAT", 0) - x["sw_c"].get("LAB", 0), x["R"]) for x in with_data if x["kind"] == "general"]
    if pairs:
        mu, w = wmean(pairs)
        n_eff = w ** 2 / sum(n ** 2 for _, n in pairs)
        nat_sw_m, nat_var_m = mu, L["elec_sd_margin"] ** 2 / n_eff
    else:
        nat_sw_m, nat_var_m = 0.0, None
    # growth factor: reported votes vs 2023 ordinary, from electorates with every place in
    done = [(x["R"] / x["ordinary23"], x["ordinary23"]) for x in with_data if x["vp_total"] and x["vp_counted"] >= x["vp_total"] and x["ordinary23"]]
    if done:
        g, w = wmean(done)
        g_var = 0.03 ** 2 + L["growth_sd"] ** 2 / (1 + w / 300000)
        g = (g / g_var + L["growth_mean"] / L["growth_sd"] ** 2) / (1 / g_var + 1 / L["growth_sd"] ** 2)
    else:
        g = L["growth_mean"]
    # pass 3: project each electorate
    nat_proj, nat_proj_var = Counter(), Counter()
    total_proj = 0.0
    for seat, x in elecs.items():
        T = x["ordinary23"] * g
        R = x["R"]
        if x["vp_total"] and x["vp_counted"] >= x["vp_total"] and R > 0:
            U = 0.0
        elif x["vp_total"] and x["vp_counted"] > 0:
            # outstanding places by count, election-day places about half the size of advance places
            frac_out = (x["vp_total"] - x["vp_counted"]) / x["vp_total"]
            U = max(T - R, 0.0)   # places are cumulative (tranches land in one file), so places left say little about votes left
            U = min(max(U, 0.0), max(T * 1.3 - R, 0.0))
        else:
            U = max(T - R, 0.0) if R else T
        n_out = max((x["vp_total"] - x["vp_counted"]) if x["vp_total"] else 20, 1)
        adv_left = max(x["adv_share"] * T - x["n_adv_votes"], 0.0)
        f_adv = min(adv_left / U, 1.0) if U > 0 else 0.0
        f_adv_rep = x["n_adv_votes"] / R if R else f_adv
        lean_var = (L["adv_lean_sd"] * (f_adv - f_adv_rep)) ** 2   # the 2026 differential only matters across a type mismatch
        proj, pvar = {}, {}
        for c in CODES:
            if x["rows"]:
                v_e, v_n = x["var_p"][c], nat_var[c]
                post = (x["sw_p"][c] / v_e + nat_sw[c] / (L["elec_sd"] ** 2)) / (1 / v_e + 1 / L["elec_sd"] ** 2)
                pvar_sw = 1 / (1 / v_e + 1 / L["elec_sd"] ** 2) + (v_n or 0) * (L["elec_sd"] ** 2 / (v_e + L["elec_sd"] ** 2)) ** 2
            elif nat_var[c] is not None:
                post, pvar_sw = nat_sw[c], nat_var[c] + L["elec_sd"] ** 2
            else:
                post, pvar_sw = 0.0, None
            base_un = f_adv * x["p_adv"][c] + (1 - f_adv) * x["p_eday"][c]
            rep = 100.0 * x["R_party"].get(c, 0) / R if R else 0.0
            if pvar_sw is None:
                proj[c], pvar[c] = None, None
                continue
            tot = R + U
            val = (R * rep + U * (base_un + post)) / tot if tot else base_un + post
            var = (U / tot) ** 2 * (pvar_sw + L["booth_sd_unmatched"] ** 2 / n_out + lean_var + L["sys_sd_elec"] ** 2) * sc[c] ** 2 if tot else pvar_sw
            proj[c], pvar[c] = val, max(var, L["min_var"]) if U > 0 else L["min_var"]
        # candidate shares
        cproj, cvar = {}, {}
        Rc = sum(x["R_cand"].values())
        for c in set(x["c_ord"]) | set(x["R_cand"]):
            if x["rows"]:
                v_e = x["var_c"].get(c) or (L["booth_sd_unmatched"] * 1.3) ** 2
                prior_sw = (nat_sw_m / 2 if c == "NAT" else -nat_sw_m / 2 if c == "LAB" else nat_sw.get(c, 0.0)) if nat_var_m is not None else 0.0
                post = (x["sw_c"].get(c, 0) / v_e + prior_sw / L["elec_sd_margin"] ** 2) / (1 / v_e + 1 / L["elec_sd_margin"] ** 2)
                pv_sw = 1 / (1 / v_e + 1 / L["elec_sd_margin"] ** 2)
            else:
                cproj[c], cvar[c] = None, None
                continue
            base_un = f_adv * x["c_adv"].get(c, 0) + (1 - f_adv) * x["c_eday"].get(c, 0)
            rep = 100.0 * x["R_cand"].get(c, 0) / Rc if Rc else 0.0
            tot = Rc + U * (Rc / R if R else 1)
            Uc = tot - Rc
            val = (Rc * rep + Uc * (base_un + post)) / tot if tot else base_un + post
            var = (Uc / tot) ** 2 * (pv_sw + (L["booth_sd_unmatched"] * 1.3) ** 2 / n_out + lean_var * L["cand_lean_scale"] ** 2 + (L["sys_sd_elec"] * 1.3) ** 2) if tot else pv_sw
            cproj[c], cvar[c] = val, max(var, L["min_var"]) if Uc > 0 else L["min_var"]
        x.update(T=T, U=U, f_adv=f_adv, proj=proj, pvar=pvar, cproj=cproj, cvar=cvar, pct_votes=100.0 * R / (R + U) if R + U else 0.0)
        for c in CODES:
            if proj[c] is not None:
                nat_proj[c] += proj[c] * (R + U)
                nat_proj_var[c] += pvar[c] * (R + U) ** 2
        total_proj += (R + U)
    national = {}
    if with_data:
        for c in CODES:
            national[c] = dict(mean=nat_proj[c] / total_proj, var=nat_proj_var[c] / total_proj ** 2)
        # the national swing's own uncertainty and the systematic difference between early and late places are common to
        # every electorate: add them once, scaled by the share of the vote still out
        out_share = 1 - sum(x["R"] for x in with_data) / total_proj
        for c in CODES:
            if nat_var[c] is not None:
                national[c]["var"] += (nat_var[c] + (L["sys_sd_nat"] * sc[c]) ** 2) * out_share ** 2
    pct_votes = 100.0 * sum(x["R"] for x in elecs.values()) / total_proj if total_proj else 0.0
    out_frac = 1 - sum(x["R"] for x in with_data) / total_proj if with_data and total_proj else 1.0
    return dict(electorates=elecs, national=national, out_share=out_frac, nat_swing=nat_sw, nat_swing_var=nat_var, nat_swing_margin=nat_sw_m,
                growth=g, pct_votes=pct_votes, n_with_data=len(with_data), total_proj=total_proj)


def venue_key(addr):
    """'All Saints Anglican Church, 284 Ponsonby Road, Ponsonby' -> 'all saints anglican church|284': the venue and its street
    number, which is what the 2023 place names and the 2026 feed addresses share."""
    parts = [p.strip() for p in FEED_plain(addr).split(",")]
    venue = re.sub(r"[^a-z0-9 ]", "", parts[0]) if parts else ""
    num = next((m.group(0) for p in parts[1:] for m in [re.match(r"\d+", p)] if m), "")
    return f"{venue}|{num}"


def FEED_plain(s):
    import unicodedata
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(ch for ch in s if not unicodedata.combining(ch)).lower().strip()


# ---------------------------------------------------------------- 2. conditioning
def solve(A, b):
    """Gaussian elimination for a small dense system."""
    n = len(A)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(M[r][i]))
        M[i], M[p] = M[p], M[i]
        piv = M[i][i]
        for j in range(i, n + 1):
            M[i][j] /= piv
        for r in range(n):
            if r != i and M[r][i]:
                f = M[r][i]
                for j in range(i, n + 1):
                    M[r][j] -= f * M[i][j]
    return [M[i][n] for i in range(n)]


def inverse(A):
    n = len(A)
    cols = [solve(A, [1.0 if i == j else 0.0 for i in range(n)]) for j in range(n)]
    return [[cols[j][i] for j in range(n)] for i in range(n)]


def update_party_vote(lats, data, cfg, C, Sc, rng):
    """Condition the ensemble's official party vote V on the projected national preliminary vote."""
    obs = {c: data["national"][c] for c in OBS_CODES if c in data["national"] and data["national"][c]["mean"] is not None}
    if not obs:
        return
    keys = list(obs)
    y = [obs[c]["mean"] for c in keys]
    Rv = [obs[c]["var"] for c in keys]
    n = len(lats)
    Vp = [S.derived(cfg, C, lat, Sc)["Vp"] for lat in lats]
    mV = {p: sum(l["V"][p] for l in lats) / n for p in S.PARTIES}
    mP = {c: sum(v[c] for v in Vp) / n for c in keys}
    Pxy = [[sum((l["V"][p] - mV[p]) * (v[c] - mP[c]) for l, v in zip(lats, Vp)) / (n - 1) for c in keys] for p in S.PARTIES]
    Pyy = [[sum((v[a] - mP[a]) * (v[b] - mP[b]) for v in Vp) / (n - 1) + (Rv[i] if i == j else 0.0) for j, b in enumerate(keys)] for i, a in enumerate(keys)]
    Pinv = inverse(Pyy)
    K = [[sum(Pxy[r][k] * Pinv[k][j] for k in range(len(keys))) for j in range(len(keys))] for r in range(len(S.PARTIES))]
    for l, v in zip(lats, Vp):
        innov = [y[j] + rng.gauss(0, 1) * math.sqrt(Rv[j]) - v[keys[j]] for j in range(len(keys))]
        newV = {}
        for r, p in enumerate(S.PARTIES):
            newV[p] = max(l["V"][p] + sum(K[r][j] * innov[j] for j in range(len(keys))), cfg["vote_error"]["floor"].get(p, 0.05))
        t = sum(newV.values())
        l["V"] = {p: x * 100.0 / t for p, x in newV.items()}


def update_seats(lats, data, cfg, C, Sc, general, region, rng):
    """Condition S, the region effects and per-seat noise on projected candidate margins; special and Maori seats by share."""
    CS = cfg["candidate_swing"]
    obs = []   # general seats with data: (seat, base, region, var_eps, z (projected prelim margin), v)
    gen_by = {nm: (base, rg, xsd) for nm, base, rg, xsd in general}
    for seat, x in data["electorates"].items():
        if not x["rows"] or x["kind"] != "general":
            continue
        cp = x["cproj"]
        if cp.get("NAT") is None or cp.get("LAB") is None:
            continue
        base, rg, xsd = gen_by[seat]
        z = cp["NAT"] - cp["LAB"]
        v = x["cvar"]["NAT"] + x["cvar"]["LAB"]
        obs.append((seat, base, rg, CS["seat_sd"] ** 2 + xsd ** 2, z, v))
    regs = "AWCR"
    if obs:
        n = len(lats)
        Ss = [S.derived(cfg, C, l, Sc)["S"] for l in lats]
        mS = sum(Ss) / n
        varS = max(sum((s - mS) ** 2 for s in Ss) / (n - 1), 0.05)
        # state 6 is the error every seat's early projection shares (late places voting unlike early ones), on the NAT-LAB margin;
        # it fades with the share still out, so S cannot be pinned by seats that all lean the same way
        sd_common = max(math.sqrt(2) * cfg["live"]["sys_sd_nat"] * data.get("out_share", 1.0), 0.05)
        prior_prec = [1 / varS] + [1 / CS["region_sd"] ** 2] * 4 + [1 / sd_common ** 2]
        H = []
        for seat, base, rg, ve, z, v in obs:
            H.append([-1.0] + [1.0 if r == rg else 0.0 for r in regs] + [1.0])
        Lam = [[(prior_prec[i] if i == j else 0.0) + sum(H[k][i] * H[k][j] / (obs[k][3] + obs[k][5]) for k in range(len(obs))) for j in range(6)] for i in range(6)]
        Linv = inverse(Lam)
        for l, s0 in zip(lats, Ss):
            spm = cfg["specials"]["nat_margin"] * l["s"]
            x0 = [s0] + [l["reg"][r] for r in regs] + [rng.gauss(0, sd_common)]
            rhs = [prior_prec[i] * x0[i] for i in range(6)]
            zs = []
            for k, (seat, base, rg, ve, z, v) in enumerate(obs):
                zk = z - spm - base
                zs.append(zk)
                pert = zk + rng.gauss(0, 1) * math.sqrt(ve + v)
                for i in range(6):
                    rhs[i] += H[k][i] * pert / (ve + v)
            xp = [sum(Linv[i][j] * rhs[j] for j in range(6)) for i in range(6)]
            # write back: S is derived from k and zS; move zS so that S equals the posterior
            l["zS"] += (xp[0] - s0) / CS["labc_sd"]
            l["reg"] = {r: xp[1 + i] for i, r in enumerate(regs)}
            for k, (seat, base, rg, ve, z, v) in enumerate(obs):
                mean_eps = zs[k] + xp[0] - xp[1 + regs.index(rg)] - xp[5]
                g = ve / (ve + v)
                l["eps"][seat] = g * mean_eps + math.sqrt(g * v) * rng.gauss(0, 1)
    # special and Maori seats: scalar updates of the idiosyncratic noise per candidate
    SP, SS, MS = cfg["specials"], cfg["special_seats"], cfg["maori_seats"]
    for seat, x in data["electorates"].items():
        if not x["rows"] or x["kind"] == "general":
            continue
        cp, cv = x["cproj"], x["cvar"]
        for l in lats:
            der = S.derived(cfg, C, l, Sc)
            d, dS, spm, s = der["d"], der["dS"], der["spm"], l["s"]
            if x["kind"] == "maori":
                f = l["zf"] + 1.5 * d["TPM"]
                sh = S.maori_shares(cfg, MS["seats"][seat], d, f, l["zm"][seat])
                for p in MS["seats"][seat]:
                    if cp.get(p) is None:
                        continue
                    prelim_shift = SP["tpm_share_maori"] * s if p == "TPM" else SP["grn_share"] * s if p == "GRN" else 0.0
                    z, v, sd2 = cp[p] - prelim_shift, cv[p], MS["sd"] ** 2
                    g = sd2 / (sd2 + v)
                    l["zm"][seat][p] += g * (z - sh[p] + rng.gauss(0, 1) * math.sqrt(v))
            else:
                c = SS[seat]
                rg = l["reg"][region[seat]]
                xo = S.special_shares(cfg, seat, c, d, dS, rg, l["zsp"][seat])
                if c["type"] == "GRN_v_NAT":
                    if cp.get("GRN") is None or cp.get("NAT") is None:
                        continue
                    z = cp["GRN"] - cp["NAT"] - (-0.5 * spm + SP["grn_share"] * s)
                    v, sd2 = cv["GRN"] + cv["NAT"], c["sd"] ** 2
                    g = sd2 / (sd2 + v)
                    l["zsp"][seat]["_"] += g * (z - xo + rng.gauss(0, 1) * math.sqrt(v))
                elif c["type"] == "GRN_v_LAB":
                    if cp.get("GRN") is None or cp.get("LAB") is None:
                        continue
                    z = cp["GRN"] - cp["LAB"] - SP["grn_share"] * s
                    v, sd2 = cv["GRN"] + cv["LAB"], c["sd"] ** 2
                    g = sd2 / (sd2 + v)
                    l["zsp"][seat]["_"] += g * (z - xo + rng.gauss(0, 1) * math.sqrt(v))
                elif c["type"] == "ACT_v_NAT":
                    if cp.get("ACT") is None or cp.get("NAT") is None:
                        continue
                    z = cp["ACT"] - cp["NAT"]
                    v, sd2 = cv["ACT"] + cv["NAT"], c["sd"] ** 2
                    g = sd2 / (sd2 + v)
                    l["zsp"][seat]["_"] += g * (z - xo + rng.gauss(0, 1) * math.sqrt(v))
                else:
                    for p in c["cands"]:
                        if cp.get(p) is None:
                            continue
                        shift = spm / 2 if p == "NAT" else -spm / 2 if p == "LAB" else 0.0
                        z, v, sd2 = cp[p] - shift, cv[p], c["sd"] ** 2
                        g = sd2 / (sd2 + v)
                        l["zsp"][seat][p] += g * (z - xo[p] + rng.gauss(0, 1) * math.sqrt(v))


def estimate(data, cfg, C, notional, n=20000, seed=1):
    rng = random.Random(seed)
    region = {r["seat"]: r["region"] for r in notional}
    km, Sc = S.central_swing(cfg, C)
    general = S.build_general(cfg, notional, Sc)
    lats = [S.draw_latent(rng, cfg, C, general, km) for _ in range(n)]
    if data and data["n_with_data"]:
        update_party_vote(lats, data, cfg, C, Sc, rng)
        update_seats(lats, data, cfg, C, Sc, general, region, rng)
    return [S.seats_from(cfg, C, general, region, l, Sc) for l in lats]


# ---------------------------------------------------------------- 3. outputs
NAT_LADDER = [("<25", 0, 24), ("25-29", 25, 29), ("30-34", 30, 34), ("35-39", 35, 39), ("40-44", 40, 44), ("45-49", 45, 49), ("50+", 50, 999)]
LAB_LADDER = [("<30", 0, 29), ("30-34", 30, 34), ("35-39", 35, 39), ("40-44", 40, 44), ("45-49", 45, 49), ("50-54", 50, 54), ("55+", 55, 999)]
TOP_LADDER = [("<4", 0, 3), ("4-6", 4, 6), ("7-9", 7, 9), ("10-12", 10, 12), ("13+", 13, 999)]
MARGIN_LADDER = [("Labour 15%+", "LAB", 15, 999), ("Labour 10-15%", "LAB", 10, 15), ("Labour 5-10%", "LAB", 5, 10), ("Labour 0-5%", "LAB", 0, 5),
                 ("National 0-5%", "NAT", 0, 5), ("National 5-10%", "NAT", 5, 10), ("National 10%+", "NAT", 10, 999)]
PARTY_LEG = {"NAT": "National Party", "LAB": "Labour Party", "GRN": "Green Party", "ACT": "ACT New Zealand", "NZF": "New Zealand First Party", "TPM": "Te Pāti Māori"}


def anchored(model_pct, pair):
    """Apply the Nov 4 run's forecaster adjustment to a PM leg as a fixed log-odds offset: pair = (pooled fair, model) in
    percent from that run. The adjustment is judgment about formation that the count does not resolve, so it stays."""
    if not pair:
        return model_pct
    pooled, model = pair
    lo = lambda x: math.log(min(max(x, 0.05), 99.95) / (100 - min(max(x, 0.05), 99.95)))
    z = lo(model_pct) + lo(pooled) - lo(model)
    return 100 / (1 + math.exp(-z))


def ladder(vals, rungs):
    n = len(vals)
    return {lab: sum(1 for v in vals if lo <= v <= hi) / n for lab, lo, hi in rungs}


def rank_party(seats, V, place):
    order = sorted(LISTP, key=lambda p: (-seats[p], -V[p]))
    return order[place]


def outputs(draws, cfg, data, notional):
    n = len(draws)
    k = cfg["formation"]
    p_state_o, _ = F.state_probs(draws)
    pm_o, who_o = F.price(p_state_o, k)
    prelim = [dict(so=d["sp"], ho=d["hp"]) for d in draws]
    p_state_p, _ = F.state_probs(prelim)
    pm_p, who_p = F.price(p_state_p, k)
    blend = cfg["settlement"]["p_prelim_seats"]
    anchor = cfg["live"].get("pm_anchor", {})
    pm_fair = {l: round(anchored(v, anchor.get(l)), 2) for l, v in pm_o.items()}
    out = dict(n=n, pm_official={l: round(v, 2) for l, v in pm_o.items()}, pm_night={l: round(v, 2) for l, v in pm_p.items()}, pm_fair=pm_fair,
               who_forms_official=who_o, who_forms_night=who_p, states_official={s: round(100 * v, 2) for s, v in p_state_o.items()},
               states_night={s: round(100 * v, 2) for s, v in p_state_p.items()})
    bo = Counter()
    bp = Counter()
    for d in draws:
        for key, v in S.bloc_tests(d["so"], d["ho"]).items():
            bo[key] += v
        for key, v in S.bloc_tests(d["sp"], d["hp"]).items():
            bp[key] += v
    out["bloc_official"] = {key: round(100 * v / n, 2) for key, v in bo.items()}
    out["bloc_night"] = {key: round(100 * v / n, 2) for key, v in bp.items()}
    seats_o = {p: [d["so"][p] for d in draws] for p in LISTP}
    seats_p = {p: [d["sp"][p] for d in draws] for p in LISTP}
    out["seat_ladders"] = {
        "national": {lab: round(100 * ((1 - blend) * a + blend * b), 2) for (lab, a), (_, b) in zip(ladder(seats_o["NAT"], NAT_LADDER).items(), ladder(seats_p["NAT"], NAT_LADDER).items())},
        "labour": {lab: round(100 * ((1 - blend) * a + blend * b), 2) for (lab, a), (_, b) in zip(ladder(seats_o["LAB"], LAB_LADDER).items(), ladder(seats_p["LAB"], LAB_LADDER).items())},
        "top": {lab: round(100 * ((1 - blend) * a + blend * b), 2) for (lab, a), (_, b) in zip(ladder(seats_o["TOP"], TOP_LADDER).items(), ladder(seats_p["TOP"], TOP_LADDER).items())},
    }
    out["seat_ladders_official_only"] = {"national": {lab: round(100 * v, 2) for lab, v in ladder(seats_o["NAT"], NAT_LADDER).items()},
                                         "labour": {lab: round(100 * v, 2) for lab, v in ladder(seats_o["LAB"], LAB_LADDER).items()}}
    ranks = {place: Counter() for place in (0, 1, 2)}
    ranks_p = {place: Counter() for place in (0, 1, 2)}
    for d in draws:
        for place in (0, 1, 2):
            ranks[place][rank_party(d["so"], d["V"], place)] += 1
            ranks_p[place][rank_party(d["sp"], d["Vp"], place)] += 1
    out["rank"] = {name: {PARTY_LEG.get(p, p): round(100 * ((1 - blend) * ranks[i][p] + blend * ranks_p[i][p]) / n, 2) for p in LISTP if ranks[i][p] or ranks_p[i][p]}
                   for i, name in enumerate(("winner", "second", "third"))}
    out["any_bloc_majority"] = {"official": out["bloc_official"]["any_bloc"], "night": out["bloc_night"]["any_bloc"],
                                "blend": round((1 - blend) * out["bloc_official"]["any_bloc"] + blend * out["bloc_night"]["any_bloc"], 2)}
    # party-vote legs (official count is primary)
    mg = Counter()
    for d in draws:
        V = d["V"]
        m = V["NAT"] - V["LAB"]
        lead = "NAT" if m > 0 else "LAB"
        for lab, p, lo, hi in MARGIN_LADDER:
            if p == lead and lo <= abs(m) < hi:
                mg[lab] += 1
    out["margin_ladder"] = {lab: round(100 * mg[lab] / n, 2) for lab, *_ in MARGIN_LADDER}
    out["labour_more_party_votes"] = round(100 * sum(1 for d in draws if d["V"]["LAB"] > d["V"]["NAT"]) / n, 2)
    # coalition legs and parties in government
    co, _who = CO.price(p_state_o, cfg)
    out["coalition"] = {lab: round(v, 2) for lab, v in co.items()}
    gov = Counter()
    for lab, v in co.items():
        for party, tag in (("National Party", "National"), ("Labour Party", "Labour"), ("Green Party", "Green"), ("ACT New Zealand", "ACT"),
                           ("New Zealand First Party", "NZF"), ("Te Pāti Māori", "Maori")):
            if tag in lab.replace("National + Labour", "National + Labour"):
                gov[party] += v
    out["parties_in_government"] = {p: round(v, 2) for p, v in gov.items()}
    # bands
    out["bands"] = {
        **{f"seats_{p}": q(seats_o[p]) for p in LISTP},
        **{f"night_seats_{p}": q(seats_p[p]) for p in ("NAT", "LAB", "GRN", "ACT", "NZF", "TOP", "TPM")},
        "house": q([d["ho"] for d in draws]), "house_night": q([d["hp"] for d in draws]),
        "right_bloc": q([sum(d["so"][p] for p in S.RIGHT) for d in draws]), "left_bloc": q([sum(d["so"][p] for p in S.LEFT) for d in draws]),
        "right_bloc_night": q([sum(d["sp"][p] for p in S.RIGHT) for d in draws]),
        "nat_electorates": q([d["eo"].get("NAT", 0) for d in draws]), "nat_overhang": q([max(0, d["eo"].get("NAT", 0) - d["ent"].get("NAT", 0)) for d in draws]),
        **{f"vote_{p}": [round(v, 2) for v in q([d["V"][p] for d in draws])] for p in ("NAT", "LAB", "GRN", "ACT", "NZF", "TOP", "TPM")},
        **{f"night_vote_{p}": [round(v, 2) for v in q([d["Vp"][p] for d in draws])] for p in ("NAT", "LAB", "GRN", "ACT", "NZF", "TOP", "TPM")},
        "nat_minus_lab": [round(v, 2) for v in q([d["V"]["NAT"] - d["V"]["LAB"] for d in draws])],
    }
    out["p_nat_overhang"] = round(100 * sum(1 for d in draws if d["eo"].get("NAT", 0) > d["ent"].get("NAT", 0)) / n, 2)
    out["p_top_below_5"] = round(100 * sum(1 for d in draws if d["V"]["TOP"] < 5) / n, 2)
    out["p_nzf_below_5"] = round(100 * sum(1 for d in draws if d["V"]["NZF"] < 5) / n, 2)
    # per-electorate table
    seats = {}
    notional_by = {r["seat"]: r for r in notional}
    holder_code = {"National": "NAT", "Labour": "LAB", "Green": "GRN", "ACT": "ACT", "Te": "TPM"}
    for seat in sorted(d0 := draws[0]["win"]):
        wins = Counter(d["win"][seat] for d in draws)
        margins = [d["m"][seat] for d in draws]
        row = dict(p_win={p: round(100 * v / n, 1) for p, v in wins.most_common()})
        if isinstance(margins[0], (int, float)):
            row["margin_band"] = [round(v, 1) for v in q(margins)]
        x = (data or {}).get("electorates", {}).get(seat, {})
        holder = holder_code.get(notional_by[seat]["first"], notional_by[seat]["first"])
        row["holder_2023"] = holder
        row["p_flip_from_2023"] = round(100 - row["p_win"].get(holder, 0.0), 1)
        if x:
            row.update(pct_places=round(100.0 * x["vp_counted"] / x["vp_total"], 1) if x["vp_total"] else None, places=f"{x['vp_counted']}/{x['vp_total']}",
                       votes=x["R"], pct_votes=round(x.get("pct_votes", 0), 1), final=x["final"])
            rc = x["R_cand"]
            if rc:
                top = sorted(rc.items(), key=lambda kv: -kv[1])
                row["leader"] = top[0][0]
                row["lead"] = top[0][1] - (top[1][1] if len(top) > 1 else 0)
                row["lead_pct"] = round(100.0 * row["lead"] / sum(rc.values()), 2)
                row["p_leader_loses"] = round(100 - row["p_win"].get(top[0][0], 0.0), 1)
            if x.get("cproj"):
                cp = x["cproj"]
                if cp.get("NAT") is not None and cp.get("LAB") is not None:
                    row["proj_margin_nat_lab"] = round(cp["NAT"] - cp["LAB"], 2)
                    row["proj_margin_sd"] = round(math.sqrt(x["cvar"]["NAT"] + x["cvar"]["LAB"]), 2)
                row["proj_cand"] = {c: round(v, 1) for c, v in cp.items() if v is not None}
            if x.get("proj"):
                row["proj_party"] = {c: round(v, 1) for c, v in x["proj"].items() if v is not None}
        seats[seat] = row
    out["electorates"] = seats
    if data:
        out["data"] = dict(pct_votes=round(data["pct_votes"], 1), n_with_data=data["n_with_data"], growth=round(data["growth"], 3),
                           nat_swing={c: round(v, 2) for c, v in data["nat_swing"].items()},
                           nat_swing_sd={c: (round(math.sqrt(v), 2) if v else None) for c, v in data["nat_swing_var"].items()},
                           national_proj={c: dict(mean=round(v["mean"], 2), sd=round(math.sqrt(v["var"]), 2)) for c, v in data["national"].items()})
    return out


def report(out):
    pm, pn, pf = out["pm_official"], out["pm_night"], out["pm_fair"]
    print(f"FAIR Luxon {pf['Christopher Luxon']:.1f}  Hipkins {pf['Chris Hipkins']:.1f}  Other {pf['Other']:.1f}   (model: Luxon {pm['Christopher Luxon']:.1f}, night-count seats {pn['Christopher Luxon']:.1f}; Hipkins {pm['Chris Hipkins']:.1f} / {pn['Chris Hipkins']:.1f})   "
          f"right majority official {out['bloc_official']['right_NAT_ACT_NZF']:.1f} / night {out['bloc_night']['right_NAT_ACT_NZF']:.1f}   "
          f"left majority {out['bloc_official']['left_LAB_GRN_TPM']:.1f} / {out['bloc_night']['left_LAB_GRN_TPM']:.1f}   any bloc {out['any_bloc_majority']['official']:.1f}")
    b = out["bands"]
    print(f"seats p10/p50/p90 official: NAT {b['seats_NAT']} LAB {b['seats_LAB']} GRN {b['seats_GRN']} ACT {b['seats_ACT']} NZF {b['seats_NZF']} TOP {b['seats_TOP']} TPM {b['seats_TPM']} house {b['house']}; "
          f"night NAT {b['night_seats_NAT']} LAB {b['night_seats_LAB']}; Nat electorates {b['nat_electorates']} overhang {b['nat_overhang']} P(overhang) {out['p_nat_overhang']}")
    print(f"vote official NAT {b['vote_NAT']} LAB {b['vote_LAB']} GRN {b['vote_GRN']} ACT {b['vote_ACT']} NZF {b['vote_NZF']} TOP {b['vote_TOP']} (P<5 {out['p_top_below_5']}) TPM {b['vote_TPM']}")
    print("national ladder", out["seat_ladders"]["national"], "\nlabour ladder", out["seat_ladders"]["labour"], "\nTOP ladder", out["seat_ladders"]["top"])
    print("winner", out["rank"]["winner"], "\n2nd", out["rank"]["second"], "\n3rd", out["rank"]["third"])
    print("margin ladder", out["margin_ladder"], " P(Labour > National party vote)", out["labour_more_party_votes"])
    print("coalition", {k_: v for k_, v in out["coalition"].items() if v >= 0.5})
    if "data" in out:
        d = out["data"]
        print(f"count: {d['pct_votes']}% of projected ordinary votes in, {d['n_with_data']} electorates reporting, growth {d['growth']}, national swing vs 2023 {d['nat_swing']}")
        print("projected night party vote:", {c: f"{v['mean']:.1f}±{v['sd']:.1f}" for c, v in d["national_proj"].items()})
    close = {s: r for s, r in out["electorates"].items() if max(r["p_win"].values()) < 90}
    for s, r in sorted(close.items(), key=lambda kv: -min(kv[1]["p_win"].values()) if kv[1]["p_win"] else 0)[:30]:
        print(f"  {s:24} {r['p_win']}  places {r.get('places', '-')}  lead {r.get('leader', '')} {r.get('lead_pct', '')}  proj NAT-LAB {r.get('proj_margin_nat_lab', '')}±{r.get('proj_margin_sd', '')}")


def run(state=None, n=20000, seed=1, cfg=None, centres=None, log=print):
    cfg = cfg or load_cfg()
    notional = json.load(open(os.path.join(HERE, "notional_2023_on_2025.json"), encoding="utf-8"))
    base = json.load(open(os.path.join(DATA, "baseline_2026.json"), encoding="utf-8"))
    run_path = prior_run(cfg)
    C_run, mf = centres_from_run(run_path)
    C = centres or C_run
    ref = FEED.load_ref()
    data = project(state, base, cfg, ref) if state else None
    draws = estimate(data, cfg, C, notional, n=n, seed=seed)
    out = outputs(draws, cfg, data, notional)
    out["prior_run"] = os.path.relpath(run_path, ROOT)
    out["pm_precount"] = precount_fair(cfg, mf)
    if not centres and not (data and data["n_with_data"]):
        out["pm_fair"] = dict(out["pm_precount"])
    out["centres"] = C
    out["feed_updated"] = (state or {}).get("updated")
    out["pulled_at"] = (state or {}).get("pulled_at")
    return out, data, draws


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", help="feed-shaped state json; default data/elections/nz2026/feed_state.json; 'none' for the pre-count prior")
    ap.add_argument("--n", type=int, default=20000)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", default=os.path.join(DATA, "live.json"))
    a = ap.parse_args()
    state = None
    if a.state != "none":
        path = a.state or FEED.STATE
        if os.path.exists(path):
            state = json.load(open(path, encoding="utf-8"))
    out, data, draws = run(state, n=a.n, seed=a.seed)
    out["generated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    json.dump(out, open(a.out, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    report(out)


if __name__ == "__main__":
    main()
