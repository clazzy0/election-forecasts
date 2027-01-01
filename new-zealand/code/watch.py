#!/usr/bin/env python3
"""NZ election night watcher: feed -> estimator -> page -> ledger, one cycle per call.

  python3 lib/elections/nz/watch.py                 one cycle: pull the feed, estimate, fetch books, write the page, log, alert
  python3 lib/elections/nz/watch.py --no-feed       skip the pull (use the last state; pre-count page)
  python3 lib/elections/nz/watch.py --no-ledger     do not log to the ledger
  python3 lib/elections/nz/watch.py --n 20000       draws

A cycle is skipped when another is still running (lock file). The page is data/elections/nz2026/index.html.
Alerts go to the log when any PM fair moves more than 5 points since the last cycle, or any leg's fee-adjusted edge
crosses 6 points net. The ledger gets one row per leg per cycle in which the page changed (calib.py log --supersede).
"""
import argparse
import csv
import faulthandler
import fcntl
import json
import math
import os
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
DATA = os.path.join(ROOT, "data", "elections", "nz2026")
sys.path.insert(0, HERE)
import feed as FEED  # noqa: E402
import live as LIVE  # noqa: E402

CALIB = os.path.join(ROOT, "skill", "market-fair-value", "scripts", "calib.py")
GAMMA = os.path.join(DATA, "markets_gamma.json")
HIST = os.path.join(DATA, "history.csv")
LAST = os.path.join(DATA, "last_cycle.json")
PAGE = os.path.join(DATA, "index.html")
LOCK = os.path.join(DATA, "watch.lock")
LEDGER_MARK = os.path.join(DATA, "ledger_mark.json")
BOOK = "https://clob.polymarket.com/book?token_id="
UA = {"User-Agent": "election-forecasts/1.0"}
FEE = 0.04
CAP = 200.0
ET = ZoneInfo("America/New_York")
NZ = ZoneInfo("Pacific/Auckland")
DESK_HOLDS = {"will-christopher-luxon-be-the-next-prime-minister-of-new-zealand-after-the-2026-elections-718": ("YES", 1316, 0.564)}

# market slug -> (leg key in live output, label mapping). Legs resolve to (fair_pct, note).
EVENTS = {
    "next-prime-minister-of-new-zealand-174": ("pm", None),
    "new-zealand-legislative-election-winner": ("rank", "winner"),
    "new-zealand-election-2nd-place-393": ("rank", "second"),
    "new-zealand-election-3rd-place": ("rank", "third"),
    "nz-election-national-party-of-seats": ("ladder", "national"),
    "nz-election-labour-party-of-seats": ("ladder", "labour"),
    "nz-election-opportunity-party-of-seats": ("ladder", "top"),
    "which-coalition-will-form-the-next-new-zealand-government": ("coalition", None),
    "which-parties-will-be-part-of-the-next-government-of-new-zealand": ("gov", None),
    "new-zealand-election-any-bloc-wins-a-majority": ("anybloc", None),
    "nz-election-popular-vote-margin-of-victory": ("margin", None),
    "nz-election-labour-v-national-of-party-list-vote": ("labnat", None),
}


def clock(dt=None):
    dt = dt or datetime.now(timezone.utc)
    return dt.astimezone(ET).strftime("%b %-d %-I:%M %p ET")


def nz_clock(dt=None):
    dt = dt or datetime.now(timezone.utc)
    return dt.astimezone(NZ).strftime("%-I:%M %p NZDT")


def log(msg):
    print(f"{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')} {msg}", flush=True)


# ---------------------------------------------------------------- markets
def fair_for(out, kind, sub, label):
    if kind == "pm":
        return out["pm_fair"].get(label if label in out["pm_fair"] else "Other", None) if label in out["pm_fair"] or label == "Other" else None
    if kind == "rank":
        return out["rank"][sub].get(label, 0.0) if label != "Other" else max(0.0, 100 - sum(out["rank"][sub].values()))
    if kind == "ladder":
        return out["seat_ladders"][sub].get(label)
    if kind == "coalition":
        return out["coalition"].get(label)
    if kind == "gov":
        return out["parties_in_government"].get(label)
    if kind == "anybloc":
        return out["any_bloc_majority"]["blend"]
    if kind == "margin":
        if label == "Another Party Wins":
            return 0.05
        return out["margin_ladder"].get(label)
    if kind == "labnat":
        return out["labour_more_party_votes"]
    return None


def book(token):
    try:
        b = json.load(urllib.request.urlopen(urllib.request.Request(BOOK + token, headers=UA), timeout=15))
        asks = sorted((float(a["price"]), float(a["size"])) for a in b.get("asks", []))
        bids = sorted(((float(a["price"]), float(a["size"])) for a in b.get("bids", [])), reverse=True)
        return dict(ask=asks[0][0] if asks else None, ask_sz=asks[0][1] if asks else 0, bid=bids[0][0] if bids else None,
                    depth5=sum(sz for p, sz in asks if asks and p <= asks[0][0] + 0.05))
    except Exception as e:
        return dict(ask=None, bid=None, ask_sz=0, depth5=0, err=str(e)[:80])


def net_edge(p, ask):
    """Fee-adjusted edge in points for buying at ask: p - ask - fee*ask*(1-ask), as pool.py."""
    if ask is None:
        return None
    return 100 * (p / 100 - ask - FEE * ask * (1 - ask))


def size_for(p, ask, depth_sh, bankroll=10000, kelly=0.25, cap=CAP):
    """Quarter-Kelly dollars, capped at CAP and at the depth within 5c."""
    if ask is None or ask <= 0 or ask >= 1:
        return 0
    q = p / 100
    b = (1 - ask) / ask
    f = (q * b - (1 - q)) / b
    usd = max(0.0, min(f * kelly * bankroll, cap, depth_sh * ask))
    return int(round(usd))


def legs_from_gamma():
    g = json.load(open(GAMMA, encoding="utf-8"))
    legs = []
    for slug, (kind, sub) in EVENTS.items():
        ev = g.get(slug)
        if not ev:
            continue
        for m in ev["markets"]:
            label = m["group"] or m["question"]
            if kind == "labnat":
                label = "Labour"
            if kind == "anybloc":
                label = "Yes"
            if label.startswith(("Person ", "Party ")):
                continue
            legs.append(dict(event=slug, kind=kind, sub=sub, label=label, slug=m["slug"], cid=m["cid"], tokens=m["tokens"]))
    return legs


def market_layer(out, legs):
    with ThreadPoolExecutor(12) as ex:
        yes_books = list(ex.map(lambda l: book(l["tokens"][0]), legs))
        no_books = list(ex.map(lambda l: book(l["tokens"][1]), legs))
    rows = []
    for l, yb, nb in zip(legs, yes_books, no_books):
        p = fair_for(out, l["kind"], l["sub"], l["label"])
        if p is None:
            continue
        ey = net_edge(p, yb["ask"])
        en = net_edge(100 - p, nb["ask"])
        best = None
        if ey is not None and (en is None or ey >= en):
            best = ("YES", yb["ask"], ey, size_for(p, yb["ask"], yb["depth5"]))
        elif en is not None:
            best = ("NO", nb["ask"], en, size_for(100 - p, nb["ask"], nb["depth5"]))
        rows.append(dict(**l, fair=round(p, 2), yes_ask=yb["ask"], yes_bid=yb["bid"], no_ask=nb["ask"], no_bid=nb["bid"],
                         edge_yes=None if ey is None else round(ey, 1), edge_no=None if en is None else round(en, 1),
                         side=best[0] if best else None, ask=best[1] if best else None, edge=round(best[2], 1) if best else None,
                         size=best[3] if best else 0, depth_yes=yb["depth5"], depth_no=nb["depth5"],
                         holds=DESK_HOLDS.get(l["slug"])))
    return rows


# ---------------------------------------------------------------- ledger
def run_dir():
    p = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "skill", "market-fair-value", "scripts", "run_dir.py"), "elections", "nz-live"],
                       capture_output=True, text=True)
    return p.stdout.strip()


def log_ledger(rows, out, rd):
    n_ok = fails = 0
    est = json.dumps({"nz_live": 1, "pct_votes": (out.get("data") or {}).get("pct_votes", 0), "feed": out.get("feed_updated")})
    for r in rows:
        price = f"YES{r['yes_ask']};NO{r['no_ask']}"
        rec = f"BUY {r['side']} <= {r['ask']}" if r["edge"] is not None and r["edge"] >= 6 and r["size"] > 0 else ("WATCH" if r["edge"] is not None and r["edge"] >= 4 else "PASS")
        cmd = [sys.executable, "-I", CALIB, "log", "--market", r["slug"], "--leg", r["label"], "--family", "elections", "--mode", "model",
               "--fair", f"{r['fair'] / 100:.4f}", "--estimators", est, "--confidence", "MED", "--price", price,
               "--edge", "" if r["edge"] is None else f"{r['edge']}", "--rec", rec, "--size", str(r["size"] if rec.startswith("BUY") else ""),
               "--run-dir", rd, "--supersede"]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
            err = "" if p.returncode == 0 else (p.stderr.strip().splitlines() or ["no error text"])[-1][:300]
        except subprocess.TimeoutExpired:
            err = "calib.py log timed out after 90 s"
        if not err:
            n_ok += 1
            fails = 0
            continue
        fails += 1
        log(f"ledger failed {r['slug']}: {err}")
        if fails >= 2:   # e.g. another job holds the ledger lock: give up, the next cycle tries again
            log(f"ledger: stopping after {fails} failures in a row, {len(rows) - n_ok} legs not logged")
            break
    return n_ok


# ---------------------------------------------------------------- history and alerts
def history(out, rows):
    fields = ["at", "feed", "pct_votes", "luxon", "hipkins", "right_maj", "right_maj_night", "nat_seats_p50", "lab_seats_p50", "house_p50", "ask_luxon", "ask_hipkins"]
    hist = list(csv.DictReader(open(HIST))) if os.path.exists(HIST) else []
    asks = {r["label"]: r["yes_ask"] for r in rows if r["kind"] == "pm"}
    b = out["bands"]
    row = dict(at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), feed=out.get("feed_updated"), pct_votes=(out.get("data") or {}).get("pct_votes", 0),
               luxon=out["pm_fair"]["Christopher Luxon"], hipkins=out["pm_fair"]["Chris Hipkins"], right_maj=out["bloc_official"]["right_NAT_ACT_NZF"],
               right_maj_night=out["bloc_night"]["right_NAT_ACT_NZF"], nat_seats_p50=b["seats_NAT"][1], lab_seats_p50=b["seats_LAB"][1], house_p50=b["house"][1],
               ask_luxon=asks.get("Christopher Luxon"), ask_hipkins=asks.get("Chris Hipkins"))
    hist.append(row)
    with open(HIST, "w", newline="") as f:
        w = csv.DictWriter(f, fields)
        w.writeheader()
        w.writerows(hist)
    return hist


def alerts(out, rows):
    last = json.load(open(LAST)) if os.path.exists(LAST) else {}
    msgs = []
    for leg, v in out["pm_fair"].items():
        prev = (last.get("pm_fair") or {}).get(leg)
        if prev is not None and abs(v - prev) > 5:
            msgs.append(f"ALERT fair moved: {leg} {prev:.1f} -> {v:.1f}")
    prev_edges = last.get("edges") or {}
    edges = {}
    for r in rows:
        key = f"{r['slug']}|{r['side']}"
        if r["edge"] is None:
            continue
        edges[key] = r["edge"]
        pe = prev_edges.get(key)
        if (pe is None or pe < 6) and r["edge"] >= 6:
            msgs.append(f"ALERT edge: {r['event'][:40]} {r['label']} BUY {r['side']} <= {r['ask']} fair {r['fair']} edge {r['edge']} size ${r['size']}")
        if pe is not None and pe >= 6 and r["edge"] < 6:
            msgs.append(f"alert cleared: {r['event'][:40]} {r['label']} {r['side']} edge {r['edge']}")
    json.dump(dict(pm_fair=out["pm_fair"], edges=edges, at=datetime.now(timezone.utc).isoformat()), open(LAST, "w"))
    return msgs


# ---------------------------------------------------------------- page
def write_page(out, rows, hist, state, data):
    tpl = open(os.path.join(HERE, "page_template.html"), encoding="utf-8").read()
    elec_rows = []
    for seat, r in out["electorates"].items():
        x = (data or {}).get("electorates", {}).get(seat, {})
        elec_rows.append(dict(seat=seat, e_no=x.get("e_no"), kind=x.get("kind"), **r))
    blob = dict(built=clock(), built_nz=nz_clock(), feed=out.get("feed_updated"), pulled=out.get("pulled_at"), out=out, rows=rows, hist=hist[-400:],
                electorates=elec_rows, holds=DESK_HOLDS, cap=CAP,
                national=(state or {}).get("national", {}), data=(out.get("data") or {}))
    html = tpl.replace('"/*DATA*/"', json.dumps(blob, ensure_ascii=False).replace("</", "<\\/"))
    tmp = PAGE + ".tmp"
    open(tmp, "w", encoding="utf-8").write(html)
    os.replace(tmp, PAGE)


# ---------------------------------------------------------------- main
def cycle(pull=True, ledger=True, n=20000, full=False):
    t0 = time.time()
    state = None
    if pull:
        try:
            state = FEED.pull(full=full, places=True, log=log)
        except Exception as e:
            log(f"feed pull failed: {e!r}; using the last state")
    if state is None:
        state = FEED.load_state() if os.path.exists(FEED.STATE) else None
    out, data, _ = LIVE.run(state, n=n)
    out["generated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    json.dump(out, open(os.path.join(DATA, "live.json"), "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    legs = legs_from_gamma()
    rows = market_layer(out, legs)
    hist = history(out, rows)
    write_page(out, rows, hist, state, data)
    for m in alerts(out, rows):
        log(m)
    pf = out["pm_fair"]
    d = out.get("data") or {}
    log(f"cycle {time.time() - t0:.0f}s  votes in {d.get('pct_votes', 0)}%  Luxon {pf['Christopher Luxon']:.1f} Hipkins {pf['Chris Hipkins']:.1f}  "
        f"right maj {out['bloc_official']['right_NAT_ACT_NZF']:.1f}/{out['bloc_night']['right_NAT_ACT_NZF']:.1f}  NAT seats {out['bands']['seats_NAT']}  "
        + "  ".join(f"{r['label'][:14]} {r['fair']:.0f}/{r['yes_ask']}" for r in rows if r["kind"] == "pm" and r["fair"] >= 1))
    best = sorted((r for r in rows if r["edge"] is not None and r["edge"] >= 4), key=lambda r: -r["edge"])[:6]
    for r in best:
        log(f"  edge {r['edge']:+.1f} {r['event'][:38]} {r['label'][:28]} {r['side']} ask {r['ask']} fair {r['fair']} size ${r['size']}")
    if ledger and ledger_due(out):
        rd = run_dir()
        n_ok = log_ledger(rows, out, rd)
        if n_ok == len(rows):   # a partial write leaves the mark alone so the next cycle logs again (--supersede replaces the rows)
            json.dump(dict(at=time.time(), pm_fair=out["pm_fair"]), open(LEDGER_MARK, "w"))
        log(f"ledger: {n_ok}/{len(rows)} legs logged to {rd}")
    return out, rows


def ledger_due(out):
    """Log when a PM fair has moved a point or more since the last ledger write (the count, or a new model.py run before
    it), or when 30 minutes have passed during the count / 6 hours before it."""
    if not os.path.exists(LEDGER_MARK):
        return True
    m = json.load(open(LEDGER_MARK))
    counting = (out.get("data") or {}).get("pct_votes", 0) > 0
    if time.time() - m["at"] > (1800 if counting else 6 * 3600):
        return True
    return any(abs(out["pm_fair"][k] - m["pm_fair"].get(k, 0)) >= 1.0 for k in ("Christopher Luxon", "Chris Hipkins"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-feed", action="store_true")
    ap.add_argument("--no-ledger", action="store_true")
    ap.add_argument("--full", action="store_true", help="fetch every voting-place file")
    ap.add_argument("--n", type=int, default=20000)
    a = ap.parse_args()
    faulthandler.dump_traceback_later(420, exit=True)   # a hung cycle holds the lock and stops every later one: dump its stack to stderr and die
    os.makedirs(DATA, exist_ok=True)
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("previous cycle still running, skipping")
        return
    cycle(pull=not a.no_feed, ledger=not a.no_ledger, n=a.n, full=a.full)


if __name__ == "__main__":
    main()
