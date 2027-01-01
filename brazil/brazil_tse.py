"""Live Brazil 2026 runoff projection from TSE per-municipality files.

Usage: python3 lib/elections/brazil_tse.py [--refresh-r1]
R1 (election 6257) municipality results are cached in data/elections/brazil2026/r1_mun.json.
Each run pulls every R2 (6258) municipality file and projects the uncounted remainder
with R1 two-way share plus a shrunk local/state/national swing.
"""
import json, os, sys, time, urllib.request, concurrent.futures as cf

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(ROOT, "data/elections/brazil2026")
BASE = "https://resultados.tse.jus.br/oficial/ele2026"
L, F = "LULA", "FLAVIO BOLSONARO"


def fetch(url, tries=4):
    for i in range(tries):
        try:
            r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache"})
            return json.loads(urllib.request.urlopen(r, timeout=20).read().decode("utf-8", "replace"))
        except Exception:
            time.sleep(0.5 * (i + 1))
    return None


def walk(d, out):
    if isinstance(d, dict):
        if "nmu" in d and "vap" in d:
            out[d["nmu"]] = int(d["vap"])
        for v in d.values():
            walk(v, out)
    elif isinstance(d, list):
        for v in d:
            walk(v, out)


def num(x):
    return float(str(x).replace(",", ".")) if x not in (None, "") else 0.0


def munis():
    p = os.path.join(DATA, "mun_config.json")
    if not os.path.exists(p):
        json.dump(fetch(f"{BASE}/6258/config/mun-e006258-cm.json"), open(p, "w"))
    cfg = json.load(open(p))
    return [(a["cd"], m["cd"], m["nm"]) for a in cfg["abr"] for m in a["mu"]]


def pull(ele, uf, mu):
    d = fetch(f"{BASE}/{ele}/dados/{uf}/{uf}{mu}-c0001-e00{ele}-u.json")
    if not d:
        return None
    c = {}
    walk(d.get("carg", []), c)
    s, e = d.get("s", {}), d.get("e", {})
    return {"uf": uf, "mu": mu, "L": c.get(L, 0), "F": c.get(F, 0),
            "ts": int(s.get("ts", 0) or 0), "st": int(s.get("st", 0) or 0),
            "te": int(e.get("te", 0) or 0), "est": int(e.get("est", 0) or 0), "hg": d.get("hg")}


def pull_all(ele, ms, workers=16, rounds=5):
    out, todo = {}, list(ms)
    for _ in range(rounds):
        with cf.ThreadPoolExecutor(workers) as ex:
            res = list(ex.map(lambda t: pull(ele, t[0], t[1]), todo))
        out.update({f"{r['uf']}{r['mu']}": r for r in res if r})
        todo = [t for t in ms if f"{t[0]}{t[1]}" not in out]
        if not todo:
            break
    return out


def project(r1, r2, k_local=0.5):
    # state and national observed swing (two-way Lula share, vote weighted on counted part)
    def agg(rows):
        l2 = sum(r["L"] for r in rows); f2 = sum(r["F"] for r in rows)
        l1 = sum(r["l1e"] for r in rows); f1 = sum(r["f1e"] for r in rows)
        if l2 + f2 == 0 or l1 + f1 == 0:
            return None
        return l2 / (l2 + f2) - l1 / (l1 + f1)
    rows = []
    for k, b in r2.items():
        a = r1.get(k)
        if not a or a["L"] + a["F"] == 0:
            continue
        frac = b["est"] / b["te"] if b["te"] else 0  # electorate share of totalized sections
        b = dict(b, frac=frac, s1=a["L"] / (a["L"] + a["F"]), w1=a["L"] + a["F"], te1=a["te"])
        # R1 votes in the comparable (counted) part, scaled by electorate fraction
        b["l1e"], b["f1e"] = a["L"] * frac, a["F"] * frac
        rows.append(b)
    counted = [r for r in rows if r["L"] + r["F"] > 0]
    nat = agg(counted) or 0.0
    by_uf = {}
    for r in counted:
        by_uf.setdefault(r["uf"], []).append(r)
    uf_sw = {}
    for uf, rs in by_uf.items():
        sw = agg(rs); n = sum(r["L"] + r["F"] for r in rs)
        tot = sum(r["w1"] for r in rows if r["uf"] == uf)
        wt = min(1.0, (n / tot) / 0.10) if tot else 0  # full weight once 10% of state counted
        uf_sw[uf] = wt * sw + (1 - wt) * nat
    # two-way votes per elector in R2, by state (R1 third-party voters now split between the two)
    def rate(rs):
        e = sum(r["est"] for r in rs)
        return sum(r["L"] + r["F"] for r in rs) / e if e > 20000 else None
    dom = [r for r in counted if r["uf"] != "zz"]
    nat_rate = rate(dom) or 0.78
    r1_rate = sum(r["w1"] for r in rows if r["uf"] != "zz") / sum(r["te1"] for r in rows if r["uf"] != "zz")
    uf_rate = {uf: rate([r for r in rs]) for uf, rs in by_uf.items()}
    Lp = Fp = 0.0
    for r in rows:
        base_sw = uf_sw.get(r["uf"], nat)
        if r["L"] + r["F"] > 0 and r["frac"] > 0:
            loc = r["L"] / (r["L"] + r["F"]) - r["s1"]
            sw = k_local * r["frac"] * loc + (1 - k_local * r["frac"]) * base_sw
        else:
            sw = base_sw
        ufr = uf_rate.get(r["uf"])
        if ufr is None:  # scale this muni's R1 two-way turnout by the national R2/R1 ratio
            ufr = (r["w1"] / r["te1"]) * nat_rate / r1_rate if r["te1"] else nat_rate
        rem = r["te"] * (1 - r["frac"]) * ufr
        sh = min(max(r["s1"] + sw, 0), 1)
        Lp += r["L"] + rem * sh
        Fp += r["F"] + rem * (1 - sh)
    l2 = sum(r["L"] for r in rows); f2 = sum(r["F"] for r in rows)
    w1 = sum(r["w1"] for r in rows)
    cnt = sum(r["w1"] * r["frac"] for r in rows) / w1
    return {"counted_share_of_r1_votes": cnt, "raw_L": l2 / (l2 + f2) if l2 + f2 else None,
            "nat_swing": nat, "proj_L": Lp / (Lp + Fp), "uf_swing": uf_sw,
            "votes_counted": l2 + f2}


def main():
    os.makedirs(DATA, exist_ok=True)
    p1 = os.path.join(DATA, "r1_mun.json")
    ms = munis()
    if "--refresh-r1" in sys.argv or not os.path.exists(p1):
        json.dump(pull_all(6257, ms), open(p1, "w"))
    r1 = json.load(open(p1))
    r2 = pull_all(6258, ms)
    stamp = time.strftime("%H%M%S", time.gmtime())
    json.dump(r2, open(os.path.join(DATA, f"r2_mun_{stamp}.json"), "w"))
    out = project(r1, r2)
    hg = max((v["hg"] or "") for v in r2.values())
    print(f"{time.strftime('%H:%M:%SZ', time.gmtime())} tse_hg={hg} munis={len(r2)}/{len(ms)} "
          f"counted~{100*out['counted_share_of_r1_votes']:.1f}% raw_L={100*(out['raw_L'] or 0):.2f} "
          f"nat_swing={100*out['nat_swing']:+.2f} proj_L={100*out['proj_L']:.2f}")
    for uf, sw in sorted(out["uf_swing"].items(), key=lambda x: x[0]):
        print(f"  {uf} {100*sw:+.2f}", end="")
    print()
    json.dump(out, open(os.path.join(DATA, f"proj_{stamp}.json"), "w"))


if __name__ == "__main__":
    main()
