"""Monte Carlo of a New Zealand general election under MMP, pure Python.

Per draw:
  1. Official party vote: centres + correlated factor errors (bloc swing b, National<->ACT/NZF transfer w,
     Labour<->Green transfer v, party noise e); the bloc swing is Student-t.
  2. Candidate swing S against National, linked to the party vote; 71 electorates:
     - National-v-Labour general seats: notional 2023 margin on 2025 boundaries - S + region effect + seat noise;
       polled seats use an expectation from the electorate poll (cfg.general_overrides).
     - named special seats (Green, ACT, multi-candidate): own models in cfg.special_seats.
     - 7 Maori seats: multi-candidate shares from electorate polls + TPM common factor.
  3. Qualifying parties share 120 seats by Sainte-Laguë (119 if an independent wins); electorates above the
     entitlement stay as overhang.
  4. Preliminary (election-night) count = official minus a special-vote vector scaled by s ~ N(mean, sd).

The draw is split in two so live.py can condition it on the count:
  draw_latent(rng, cfg, C, general, km, Sc)  -> every random quantity of one draw (party vote, s, k, S, region effects,
                                                per-seat noise), nothing derived
  seats_from(cfg, general, region, lat)     -> margins, winners and the two seat allocations for a latent dict
simulate() = draw_latent + seats_from, with the random stream in the original order (the Nov 4, 2026 draws reproduce).

API: simulate(cfg, notional, centres, n, seed, **shifts) -> (draws, centres_used, Sc); summarize(draws, cfg).
"""
import math
import random
from collections import Counter, defaultdict

from seats import allocate, LISTP

PARTIES = ["NAT", "LAB", "GRN", "ACT", "NZF", "TOP", "TPM", "TTT", "OTH"]
RIGHT = ("NAT", "ACT", "NZF")
LEFT = ("LAB", "GRN", "TPM")
NAMES = {"NAT": "National Party", "LAB": "Labour Party", "GRN": "Green Party", "ACT": "ACT New Zealand",
         "NZF": "New Zealand First Party", "TPM": "Te Pāti Māori", "TOP": "Opportunity Party",
         "TTT": "Te Tai Tokerau Party", "OTH": "Other"}


def apply_shifts(centres, nat_lab_shift=0.0, top_shift=0.0, nat_partner_shift=0.0):
    c = dict(centres)
    c["NAT"] += nat_lab_shift / 2
    c["LAB"] -= nat_lab_shift / 2
    c["TOP"] += top_shift
    c["NAT"] -= nat_partner_shift
    c["ACT"] += nat_partner_shift / 2
    c["NZF"] += nat_partner_shift / 2
    tot = sum(c.values())
    return {p: v * 100.0 / tot for p, v in c.items()}


def tdraw(rng, df):
    z = rng.gauss(0, 1)
    c = sum(rng.gauss(0, 1) ** 2 for _ in range(df))
    return z / math.sqrt(c / df) * math.sqrt((df - 2) / df)


def build_general(cfg, notional, Sc):
    """National-v-Labour general seats: list of (name, base margin, region, extra_sd)."""
    ov = cfg["general_overrides"]
    special = cfg["special_seats"]
    maori = cfg["maori_seats"]["seats"]
    out = []
    for r in notional:
        nm = r["seat"]
        if nm in special or nm in maori:
            continue
        if r["first"] == "National":
            m0 = r["first_pct"] - r["second_pct"]
        elif r["first"] == "Labour":
            m0 = -(r["first_pct"] - r["second_pct"])
        else:
            raise ValueError(nm)
        o = ov.get(nm, {})
        base = o["exp"] + Sc if "exp" in o else m0
        base += o.get("shift", 0.0)
        out.append((nm, base, r["region"], o.get("extra_sd", 0.0)))
    return out


def central_swing(cfg, C, k_mean=None):
    CS = cfg["candidate_swing"]
    km = CS["k_mean"] if k_mean is None else k_mean
    return km, km * (CS["nat_2023"] - C["NAT"]) + CS["labc_mean"]


def draw_latent(rng, cfg, C, general, km):
    """Every random quantity of one draw, in the original stream order."""
    VE, SP, CS, SS, MS = cfg["vote_error"], cfg["specials"], cfg["candidate_swing"], cfg["special_seats"], cfg["maori_seats"]
    b = tdraw(rng, VE["df"])
    w = rng.gauss(0, 1)
    v = rng.gauss(0, 1)
    V = {}
    for p in PARTIES:
        x = C[p] + VE["b"].get(p, 0) * b + VE["w"].get(p, 0) * w + VE["v"].get(p, 0) * v \
            + VE["e"].get(p, 0) * rng.gauss(0, 1)
        V[p] = max(x, VE["floor"].get(p, 0.1))
    t = sum(V.values())
    V = {p: x * 100.0 / t for p, x in V.items()}
    s = max(SP["s_mean"] + SP["s_sd"] * rng.gauss(0, 1), 0.0)
    k = min(max(km + CS["k_sd"] * rng.gauss(0, 1), CS["k_min"]), CS["k_max"])
    zS = rng.gauss(0, 1)
    reg = {r: CS["region_sd"] * rng.gauss(0, 1) for r in "AWCR"}
    eps = {}
    for nm, base, rg, xsd in general:
        e = CS["seat_sd"] * rng.gauss(0, 1)
        if xsd:
            e += xsd * rng.gauss(0, 1)
        eps[nm] = e
    zsp = {}
    for nm, c in SS.items():
        if c["type"] in ("GRN_v_NAT", "GRN_v_LAB", "ACT_v_NAT"):
            zsp[nm] = {"_": c["sd"] * rng.gauss(0, 1)}
        else:
            zsp[nm] = {p: c["sd"] * rng.gauss(0, 1) for p in c["cands"]}
    zf = MS["tpm_common_sd"] * rng.gauss(0, 1)
    zm = {nm: {p: MS["sd"] * rng.gauss(0, 1) for p in cands} for nm, cands in MS["seats"].items()}
    return dict(V=V, s=s, k=k, zS=zS, reg=reg, eps=eps, zsp=zsp, zf=zf, zm=zm)


def derived(cfg, C, lat, Sc):
    """Prelim party vote, candidate swing S and specials margin shift for a latent dict (deterministic)."""
    SP, CS = cfg["specials"], cfg["candidate_swing"]
    V = lat["V"]
    d = {p: V[p] - C[p] for p in PARTIES}
    s = lat["s"]
    Vp = {p: max(V[p] + SP["party"].get(p, 0) * s, 0.01) for p in PARTIES}
    t = sum(Vp.values())
    Vp = {p: x * 100.0 / t for p, x in Vp.items()}
    S = lat["k"] * (CS["nat_2023"] - V["NAT"]) + CS["labc_mean"] + CS["labc_lab"] * d["LAB"] + CS["labc_sd"] * lat["zS"]
    return dict(d=d, Vp=Vp, S=S, dS=S - Sc, spm=SP["nat_margin"] * s)


def special_shares(cfg, nm, c, d, dS, rg, z):
    """Candidate shares (or signed margin) of a named special seat before specials; the random part z is given."""
    if c["type"] == "GRN_v_NAT":
        return c["exp"] + 0.5 * dS + 0.4 * d["GRN"] - rg + z["_"]
    if c["type"] == "GRN_v_LAB":
        return c["exp"] + 0.5 * (d["GRN"] - d["LAB"]) + z["_"]
    if c["type"] == "ACT_v_NAT":
        return c["exp"] + 0.5 * d["ACT"] - 0.3 * d["NAT"] + z["_"]
    sh = {}
    for p, base in c["cands"].items():
        x = base + z[p]
        if p == "NAT":
            x += 0.4 * d["NAT"] - 0.3 * dS + rg / 2
        elif p == "LAB":
            x += 0.4 * dS - rg / 2
        elif p == "ACT":
            x += 0.5 * d["ACT"]
        elif p == "NZF":
            x += 0.7 * d["NZF"]
        elif p == "GRN":
            x += 0.5 * d["GRN"]
        sh[p] = x
    return sh


def maori_shares(cfg, cands, d, f, z):
    sh = {}
    for p, base in cands.items():
        x = base + z[p]
        if p == "TPM":
            x += f
        elif p == "LAB":
            x -= 0.5 * f
        elif p == "GRN":
            x += 0.5 * d["GRN"]
        sh[p] = x
    return sh


def seats_from(cfg, C, general, region, lat, Sc):
    """Margins, winners and seat allocations for one latent dict. Returns the draw dict simulate() always returned,
    plus 'm' (official candidate margins/shares per seat, before specials) and 'lat'."""
    SP, SS, MS = cfg["specials"], cfg["special_seats"], cfg["maori_seats"]
    der = derived(cfg, C, lat, Sc)
    V, Vp, d, S, dS, spm, s = lat["V"], der["Vp"], der["d"], der["S"], der["dS"], der["spm"], lat["s"]
    reg = lat["reg"]
    eo, ep = Counter(), Counter()
    winners, margins = {}, {}
    for nm, base, rg, xsd in general:
        m = base - S + reg[rg] + lat["eps"][nm]
        wo = "NAT" if m > 0 else "LAB"
        wp = "NAT" if m + spm > 0 else "LAB"
        eo[wo] += 1
        ep[wp] += 1
        winners[nm] = wo
        margins[nm] = m
    for nm, c in SS.items():
        rg = reg[region[nm]]
        x = special_shares(cfg, nm, c, d, dS, rg, lat["zsp"][nm])
        margins[nm] = x
        if c["type"] == "GRN_v_NAT":
            gp = x - 0.5 * spm + SP["grn_share"] * s
            wo, wp = ("GRN" if x > 0 else "NAT"), ("GRN" if gp > 0 else "NAT")
        elif c["type"] == "GRN_v_LAB":
            gp = x + SP["grn_share"] * s
            wo, wp = ("GRN" if x > 0 else "LAB"), ("GRN" if gp > 0 else "LAB")
        elif c["type"] == "ACT_v_NAT":
            wo = wp = "ACT" if x > 0 else "NAT"
        else:
            wo = max(x, key=x.get)
            shp = dict(x)
            if "NAT" in shp:
                shp["NAT"] += spm / 2
            if "LAB" in shp:
                shp["LAB"] -= spm / 2
            wp = max(shp, key=shp.get)
        eo[wo] += 1
        ep[wp] += 1
        winners[nm] = wo
    f = lat["zf"] + 1.5 * d["TPM"]
    for nm, cands in MS["seats"].items():
        sh = maori_shares(cfg, cands, d, f, lat["zm"][nm])
        margins[nm] = sh
        wo = max(sh, key=sh.get)
        shp = dict(sh)
        if "TPM" in shp:
            shp["TPM"] += SP["tpm_share_maori"] * s
        if "GRN" in shp:
            shp["GRN"] += SP["grn_share"] * s
        wp = max(shp, key=shp.get)
        eo[wo] += 1
        ep[wp] += 1
        winners[nm] = wo
    ind_o, ind_p = eo.pop("IND", 0), ep.pop("IND", 0)
    so, ho, ento = allocate(V, eo, ind_o)
    spr, hp, _ = allocate(Vp, ep, ind_p)
    return dict(V=V, Vp=Vp, so=so, ho=ho, ind_o=ind_o, sp=spr, hp=hp, ind_p=ind_p,
                eo=dict(eo), ep=dict(ep), ent=ento, S=S, win=winners, m=margins, lat=lat)


def simulate(cfg, notional, centres, n=None, seed=None, k_mean=None, **shifts):
    n = n or cfg["n_draws"]
    rng = random.Random(seed if seed is not None else cfg["seed"])
    C = apply_shifts(centres, **shifts)
    region = {r["seat"]: r["region"] for r in notional}
    km, Sc = central_swing(cfg, C, k_mean)
    general = build_general(cfg, notional, Sc)
    draws = [seats_from(cfg, C, general, region, draw_latent(rng, cfg, C, general, km), Sc) for _ in range(n)]
    return draws, C, Sc


# ---------------------------------------------------------------- summaries
def pct(cnt, n):
    return round(100.0 * cnt / n, 2)


def bloc_tests(seats, house):
    half = house / 2.0
    S = lambda *ps: sum(seats[p] for p in ps)
    out = {
        "right_NAT_ACT_NZF": S("NAT", "ACT", "NZF") > half,
        "left_LAB_GRN_TPM": S("LAB", "GRN", "TPM") > half,
        "NAT_ACT": S("NAT", "ACT") > half,
        "NAT_ACT_TOP": S("NAT", "ACT", "TOP") > half,
        "NAT_ACT_NZF_TOP": S("NAT", "ACT", "NZF", "TOP") > half,
        "LAB_GRN": S("LAB", "GRN") > half,
        "LAB_GRN_TOP": S("LAB", "GRN", "TOP") > half,
        "LAB_GRN_TPM_TOP": S("LAB", "GRN", "TPM", "TOP") > half,
        "LAB_GRN_TPM_NZF": S("LAB", "GRN", "TPM", "NZF") > half,
    }
    out["any_bloc"] = out["right_NAT_ACT_NZF"] or out["left_LAB_GRN_TPM"]
    return out


def quantiles(xs, qs=(0.1, 0.5, 0.9)):
    xs = sorted(xs)
    return [round(xs[int(q * (len(xs) - 1))], 2) for q in qs]


def summarize(draws):
    n = len(draws)
    c = defaultdict(Counter)
    for dr in draws:
        so, ho, V = dr["so"], dr["ho"], dr["V"]
        for k_, v_ in bloc_tests(so, ho).items():
            c["bloc_official"][k_] += v_
        for k_, v_ in bloc_tests(dr["sp"], dr["hp"]).items():
            c["bloc_prelim"][k_] += v_
        c["house"][ho] += 1
        c["nat_elec"][dr["eo"].get("NAT", 0)] += 1
        c["nat_overhang"][max(0, dr["eo"].get("NAT", 0) - dr["ent"].get("NAT", 0))] += 1
        c["lab_elec"][dr["eo"].get("LAB", 0)] += 1
        c["tpm_elec"][dr["eo"].get("TPM", 0)] += 1
        c["grn_elec"][dr["eo"].get("GRN", 0)] += 1
        for nm, wv in dr["win"].items():
            c["seat_" + nm][wv] += 1
        maj = ho // 2 + 1
        c["right_surplus"][max(-8, min(8, sum(so[p] for p in RIGHT) - maj))] += 1
        c["flags"]["TOP_below_5"] += V["TOP"] < 5
        c["flags"]["NZF_below_5"] += V["NZF"] < 5
        c["flags"]["ACT_below_5"] += V["ACT"] < 5
        c["flags"]["NAT_overhang"] += dr["eo"].get("NAT", 0) > dr["ent"].get("NAT", 0)
        c["flags"]["TPM_overhang"] += dr["eo"].get("TPM", 0) > dr["ent"].get("TPM", 0)
        c["flags"]["LAB_more_party_votes"] += V["LAB"] > V["NAT"]
        c["flags"]["NAT_more_seats_than_LAB"] += so["NAT"] > so["LAB"]
        c["flags"]["NZF_wins_electorate"] += dr["eo"].get("NZF", 0) > 0
        c["flags"]["TTT_wins_seat"] += dr["eo"].get("TTT", 0) > 0
        c["flags"]["independent_elected"] += dr["ind_o"] > 0
        for p in LISTP:
            c["mean_seats"][p] += so[p]
            c["mean_vote"][p] += V[p]
    dist = lambda key: {str(k_): pct(v_, n) for k_, v_ in sorted(c[key].items())}
    return {
        "n": n,
        "bloc_official": {k_: pct(v_, n) for k_, v_ in sorted(c["bloc_official"].items())},
        "bloc_prelim": {k_: pct(v_, n) for k_, v_ in sorted(c["bloc_prelim"].items())},
        "flags_pct": {k_: pct(v_, n) for k_, v_ in c["flags"].items()},
        "mean_seats": {p: round(c["mean_seats"][p] / n, 2) for p in LISTP},
        "mean_vote": {p: round(c["mean_vote"][p] / n, 2) for p in LISTP},
        "house": dist("house"),
        "nat_electorates": dist("nat_elec"),
        "nat_overhang": dist("nat_overhang"),
        "lab_electorates": dist("lab_elec"),
        "tpm_electorates": dist("tpm_elec"),
        "grn_electorates": dist("grn_elec"),
        "right_surplus_vs_majority": dist("right_surplus"),
        "seat_winners": {k_[5:]: {p: pct(v_, n) for p, v_ in c[k_].most_common()} for k_ in sorted(c) if k_.startswith("seat_")},
        "quantiles_p10_p50_p90": {
            **{f"seats_{p}": quantiles([d["so"][p] for d in draws]) for p in LISTP},
            "house": quantiles([d["ho"] for d in draws]),
            "right_bloc": quantiles([sum(d["so"][p] for p in RIGHT) for d in draws]),
            "left_bloc": quantiles([sum(d["so"][p] for p in LEFT) for d in draws]),
            "nat_electorates": quantiles([d["eo"].get("NAT", 0) for d in draws]),
            "S": quantiles([d["S"] for d in draws]),
            **{f"vote_{p}": quantiles([d["V"][p] for d in draws]) for p in ("NAT", "LAB", "GRN", "ACT", "NZF", "TOP", "TPM")},
            "nat_minus_lab": quantiles([d["V"]["NAT"] - d["V"]["LAB"] for d in draws]),
        },
    }
