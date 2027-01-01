"""Poll aggregation for NZ party vote with pollster house effects and historical calibration.

Inputs
  polls CSV: end_date,start_date,pollster,client,n,NAT,LAB,GRN,ACT,NZF,TOP,TPM,OTH,...  (percent of decided voters)
  calibration CSV (optional): election,pollster,end_date,NAT,LAB,GRN,NZF,ACT,...,result_NAT,result_LAB,result_GRN,result_NZF,result_ACT

Method, per party
  y_i = a + b * (t_i - T) / 30 + h[pollster_i] + e_i      (t_i = fieldwork midpoint, T = as_of)
  weighted ridge least squares: weight = sqrt(n_i / 1000) * 0.5 ** (age_i / half_life); ridge on h (shrinks house
  effects toward zero, i.e. toward the all-pollster mean); centre = a (trend evaluated at as_of, never extrapolated
  past it). Rows are renormalised to 100 over the modelled parties first.
  A plain recency-weighted average with each pollster counted about once is reported alongside as a check.

Calibration
  For each past election, error = (mean of pollsters' final polls) - result, per party. Reports mean (bias) and RMS
  across elections. The suggested adjustment is -shrink * bias (default shrink 0.5), applied by the caller.

Usage: python3 polls.py --polls p.csv [--calib c.csv] [--as-of 2026-10-31] [--half-life 14] [--ridge 2.0]
"""
import argparse
import csv
import json
import math
from collections import defaultdict
from datetime import date

PARTIES = ["NAT", "LAB", "GRN", "ACT", "NZF", "TOP", "TPM", "OTH"]


def _num(x):
    try:
        return float(str(x).replace("%", "").strip())
    except (TypeError, ValueError):
        return None


ALIASES = {"anacta (formerly talbot mills)": "Anacta", "talbot mills": "Anacta", "reid research": "Reid", "freshwater strategy": "Freshwater",
           "roy morgan": "RoyMorgan", "taxpayers' union-curia": "Curia", "curia (taxpayers union)": "Curia"}


def norm_pollster(name):
    n = name.strip()
    return ALIASES.get(n.lower(), n)


def load_polls(path, since=None):
    rows = []
    for r in csv.DictReader(open(path, encoding="utf-8")):
        end = r.get("end_date", "").strip()
        if not end:
            continue
        if since and end < since:
            continue
        start = (r.get("start_date") or "").strip() or None
        sh = {p: _num(r.get(p)) for p in PARTIES}
        if sh["NAT"] is None or sh["LAB"] is None:
            continue
        sh = {p: (v if v is not None else 0.0) for p, v in sh.items()}
        tot = sum(sh.values())
        if tot <= 0:
            continue
        sh = {p: v * 100.0 / tot for p, v in sh.items()}
        n = _num(r.get("n")) or 1000.0
        d_end = date.fromisoformat(end)
        d_start = date.fromisoformat(start) if start else None
        mid = d_start + (d_end - d_start) / 2 if d_start else d_end
        rows.append(dict(end=d_end, start=d_start, mid=mid, pollster=norm_pollster(r["pollster"]), n=n, shares=sh,
                         client=(r.get("client") or "").strip(), raw_total=tot))
    rows.sort(key=lambda r: r["end"])
    return rows


def _solve(A, b):
    """Gaussian elimination with partial pivoting; A square list of lists, b list."""
    n = len(A)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[piv][c]) < 1e-12:
            continue
        M[c], M[piv] = M[piv], M[c]
        for r in range(n):
            if r != c and M[r][c] != 0.0:
                f = M[r][c] / M[c][c]
                for k in range(c, n + 1):
                    M[r][k] -= f * M[c][k]
    return [M[i][n] / M[i][i] if abs(M[i][i]) > 1e-12 else 0.0 for i in range(n)]


def fit(rows, as_of, half_life=14.0, ridge=2.0, min_polls_for_trend=6):
    """Returns dict with centres, house effects, slopes, weights, simple average."""
    pollsters = sorted({r["pollster"] for r in rows})
    idx = {p: i for i, p in enumerate(pollsters)}
    W = []
    for r in rows:
        age = (as_of - r["end"]).days
        W.append(math.sqrt(r["n"] / 1000.0) * 0.5 ** (max(age, 0) / half_life))
    out = {"centres": {}, "slope_per_month": {}, "house": {p: {} for p in pollsters}, "resid_sd": {}}
    use_trend = len(rows) >= min_polls_for_trend
    for party in PARTIES:
        # unknowns: a, b, h_1..h_P  (P pollsters); ridge on h; sum-to-zero on h via penalty on their weighted sum
        P = len(pollsters)
        k = 2 + P
        A = [[0.0] * k for _ in range(k)]
        bvec = [0.0] * k
        for r, w in zip(rows, W):
            t = (r["mid"] - as_of).days / 30.0
            x = [1.0, t if use_trend else 0.0] + [0.0] * P
            x[2 + idx[r["pollster"]]] = 1.0
            y = r["shares"][party]
            for i in range(k):
                if x[i] == 0.0:
                    continue
                bvec[i] += w * x[i] * y
                for j in range(k):
                    if x[j] != 0.0:
                        A[i][j] += w * x[i] * x[j]
        for i in range(P):
            A[2 + i][2 + i] += ridge
        # weighted sum of house effects = 0 (anchor to the all-pollster mean), as a stiff penalty
        wsum = defaultdict(float)
        for r, w in zip(rows, W):
            wsum[r["pollster"]] += w
        lam = 1e4
        for i in range(P):
            for j in range(P):
                A[2 + i][2 + j] += lam * wsum[pollsters[i]] * wsum[pollsters[j]]
        if not use_trend:
            A[1][1] += 1e6
        sol = _solve(A, bvec)
        a, bslope = sol[0], sol[1]
        out["centres"][party] = a
        out["slope_per_month"][party] = bslope
        res = []
        for r, w in zip(rows, W):
            t = (r["mid"] - as_of).days / 30.0
            pred = a + (bslope * t if use_trend else 0.0) + sol[2 + idx[r["pollster"]]]
            res.append((r["shares"][party] - pred, w))
        sw = sum(w for _, w in res)
        out["resid_sd"][party] = math.sqrt(sum(w * e * e for e, w in res) / sw) if sw > 0 else 0.0
        for p in pollsters:
            out["house"][p][party] = sol[2 + idx[p]]
    tot = sum(out["centres"].values())
    out["centres"] = {p: v * 100.0 / tot for p, v in out["centres"].items()}
    out["weights"] = {f"{r['end'].isoformat()} {r['pollster']}": round(w, 3) for r, w in zip(rows, W)}
    out["simple_average"] = simple_average(rows, as_of, half_life)
    out["n_polls"] = len(rows)
    out["pollsters"] = pollsters
    out["as_of"] = as_of.isoformat()
    out["half_life_days"] = half_life
    out["ridge"] = ridge
    return out


def simple_average(rows, as_of, half_life):
    """Recency-weighted average; each pollster's weights rescaled so its total equals its largest single weight."""
    by = defaultdict(list)
    for r in rows:
        age = (as_of - r["end"]).days
        by[r["pollster"]].append((0.5 ** (max(age, 0) / half_life), r["shares"]))
    avg = defaultdict(float)
    wsum = 0.0
    for lst in by.values():
        tot = sum(w for w, _ in lst)
        mx = max(w for w, _ in lst)
        for w, sh in lst:
            ww = w * mx / tot
            wsum += ww
            for p, v in sh.items():
                avg[p] += ww * v
    return {p: v / wsum for p, v in avg.items()}


def load_calibration(path):
    """Per election: mean of pollsters' final polls minus result, per party. Returns stats and per-election rows."""
    parties = ["NAT", "LAB", "GRN", "NZF", "ACT"]
    by_el = defaultdict(list)
    results = {}
    for r in csv.DictReader(open(path, encoding="utf-8")):
        el = r["election"].strip()
        if "exclude" in (r.get("OTHER_named") or "").lower():
            continue
        sh = {p: _num(r.get(p)) for p in parties}
        if sh["NAT"] is None:
            continue
        by_el[el].append((r["pollster"].strip(), sh))
        res = {p: _num(r.get("result_" + p)) for p in parties}
        if res["NAT"] is not None:
            results[el] = res
    errs = defaultdict(list)
    per_el = {}
    for el, lst in sorted(by_el.items()):
        if el not in results:
            continue
        mean = {}
        for p in parties:
            vals = [sh[p] for _, sh in lst if sh[p] is not None]
            if vals:
                mean[p] = sum(vals) / len(vals)
        e = {p: mean[p] - results[el][p] for p in mean if results[el][p] is not None}
        per_el[el] = {"n_pollsters": len(lst), "poll_mean": mean, "result": results[el], "error": e}
        for p, v in e.items():
            errs[p].append(v)
    stats = {}
    for p, v in errs.items():
        m = sum(v) / len(v)
        rms = math.sqrt(sum(x * x for x in v) / len(v))
        stats[p] = {"n": len(v), "bias": m, "rms": rms, "errors": v}
    # pollster-level bias (final poll minus result), pooled across elections
    pb = defaultdict(lambda: defaultdict(list))
    for el, lst in by_el.items():
        if el not in results:
            continue
        for pr, sh in lst:
            for p in parties:
                if sh[p] is not None and results[el][p] is not None:
                    pb[pr][p].append(sh[p] - results[el][p])
    pollster_bias = {pr: {p: {"n": len(v), "mean": sum(v) / len(v)} for p, v in d.items()} for pr, d in pb.items()}
    return {"per_election": per_el, "stats": stats, "pollster_bias": pollster_bias}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--polls", required=True)
    ap.add_argument("--calib")
    ap.add_argument("--as-of", default=date.today().isoformat())
    ap.add_argument("--since", default="2026-08-01")
    ap.add_argument("--half-life", type=float, default=14.0)
    ap.add_argument("--ridge", type=float, default=2.0)
    ap.add_argument("--out")
    a = ap.parse_args()
    rows = load_polls(a.polls, a.since)
    res = fit(rows, date.fromisoformat(a.as_of), a.half_life, a.ridge)
    if a.calib:
        res["calibration"] = load_calibration(a.calib)
    txt = json.dumps(res, indent=1, ensure_ascii=False)
    if a.out:
        open(a.out, "w").write(txt)
    print(json.dumps({k: {p: round(v, 2) for p, v in res[k].items()} for k in ("centres", "simple_average", "slope_per_month", "resid_sd")}, indent=1))
    print("house effects (points vs all-pollster mean):")
    for p, h in res["house"].items():
        print(f"  {p:14s}", {q: round(v, 1) for q, v in h.items()})
    if a.calib:
        print("final-poll-average error by election (poll mean - result):")
        for el, d in res["calibration"]["per_election"].items():
            print(f"  {el}", {p: round(v, 1) for p, v in d["error"].items()})
        print("bias / rms:", {p: (round(s["bias"], 2), round(s["rms"], 2)) for p, s in res["calibration"]["stats"].items()})


if __name__ == "__main__":
    main()
