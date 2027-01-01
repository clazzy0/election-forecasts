#!/usr/bin/env python3
"""Fetch and parse the Electoral Commission media feed for the 2026 NZ general election.

Feed: https://media.election.net.nz/xml/ (verified Nov 4, 2026; schema in data/elections/nz2026/feed_notes.md).
Every pull stores the raw files it fetched under data/elections/nz2026/feed/<UTC stamp>/ (never overwritten) and
merges them into data/elections/nz2026/feed_state.json, the one file live.py reads.

  python3 lib/elections/nz/feed.py pull               election.xml + 71 electorate files, then the voting-place files
                                                      of every electorate whose counted-places figure changed
  python3 lib/elections/nz/feed.py pull --full        every voting-place file (first run of the night, or a repair)
  python3 lib/elections/nz/feed.py pull --no-places   electorate level only (cheap heartbeat)
  python3 lib/elections/nz/feed.py ref                refresh the reference tables (parties, electorates, candidates, places)
  python3 lib/elections/nz/feed.py status             print the merged state

State shape (feed_state.json):
  updated, pulled_at, national{counted, total, pct_places, votes_cast, pct_votes, electorates_final, specials, party{code: {votes, pct, seats...}}}
  electorates{e_no: {name, final, updated, vp_total, vp_counted, votes_cast, party{code: votes}, cand{c_no: votes},
                     places{key: {vp_id, host_e, received, issued, party{code: votes}, cand{c_no: votes}, lastmod}}}}
Party codes: NAT LAB GRN ACT NZF TOP TPM TTT, every other party by its feed abbreviation.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
DATA = os.path.join(ROOT, "data", "elections", "nz2026")
REF = os.path.join(DATA, "ref")
SNAPS = os.path.join(DATA, "feed")
STATE = os.path.join(DATA, "feed_state.json")
BASE = "https://media.election.net.nz/xml/"
UA = {"User-Agent": "election-forecasts/1.0"}
CODE = {"NAT": "NAT", "LAB": "LAB", "GP": "GRN", "ACT": "ACT", "NZF": "NZF", "OPP": "TOP", "TPMAO": "TPM", "TTTP": "TTT"}
THREADS = 24
TIMEOUT = 10


class FeedError(Exception):
    pass


def get(path, tries=3, timeout=TIMEOUT):
    """Whole file as bytes, or FeedError after `tries` attempts. 404 is final."""
    err = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(BASE + path, headers=UA), timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code}"
            if e.code == 404:
                break
        except Exception as e:  # timeouts, resets
            err = repr(e)[:120]
        time.sleep(1 + i)
    raise FeedError(f"{path}: {err}")


def utc_stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def save_raw(snapdir, path, body):
    out = os.path.join(snapdir, path)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "wb") as f:
        f.write(body)


def atomic_json(obj, path):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


# ---------------------------------------------------------------- reference tables
def parse_lenient(body):
    """ElementTree root; a truncated file (the server cuts votingplaces.xml at 236,828 bytes, Nov 4 2026) is closed
    after its last complete child element so the rows before the cut are still usable."""
    try:
        return ET.fromstring(body)
    except ET.ParseError:
        text = body.decode("utf-8", "replace")
        root = re.match(r"\s*(?:<\?xml[^>]*>\s*)?<(\w+)", text).group(1)
        cut = text.rfind(f"</{child_tag(text, root)}>")
        fixed = text[:cut] + f"</{child_tag(text, root)}>\n</{root}>"
        return ET.fromstring(fixed.encode("utf-8"))


def child_tag(text, root):
    m = re.search(rf"<{root}[^>]*>\s*<(\w+)", text)
    return m.group(1)


def load_ref(refresh=False):
    """parties, electorates, candidates, places. Cached in data/elections/nz2026/ref/."""
    os.makedirs(REF, exist_ok=True)
    out = {}
    for name in ("parties", "electorates", "candidates", "votingplaces"):
        p = os.path.join(REF, name + ".xml")
        if refresh or not os.path.exists(p):
            body = get(name + ".xml", timeout=60)
            with open(p, "wb") as f:
                f.write(body)
        out[name] = parse_lenient(open(p, "rb").read())
    parties = {}
    for p in out["parties"]:
        ab = p.findtext("abbrev")
        parties[p.get("p_no")] = dict(abbrev=ab, code=CODE.get(ab, ab), short=p.findtext("short_name"), name=p.findtext("party_name"),
                                      registered=p.findtext("registered") == "yes")
    electorates = {e.get("e_no"): e.findtext("electorate_name") for e in out["electorates"]}
    candidates = {}
    for c in out["candidates"]:
        p_no = c.findtext("party")
        candidates[c.get("c_no")] = dict(name=c.findtext("candidate_name"), e_no=c.findtext("electorate"), p_no=p_no,
                                         code=parties[p_no]["code"] if p_no in parties else "IND", list_no=c.findtext("list_no"))
    places = {}
    for v in out["votingplaces"]:
        places[v.get("vp_id")] = dict(address=v.findtext("vp_address"), lat=v.findtext("vp_lat"), lon=v.findtext("vp_lon"), host_e=v.get("vp_e_no"))
    return dict(parties=parties, electorates=electorates, candidates=candidates, places=places)


# ---------------------------------------------------------------- parsers
def _int(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return 0


def _float(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def parse_election(body, parties):
    r = ET.fromstring(body)
    s = r.find("statistics")
    nat = dict(updated=r.get("updated"),
               counted=_int(s.findtext("total_voting_places_counted")), pct_places=_float(s.findtext("percent_voting_places_counted")),
               votes_cast=_int(s.findtext("total_votes_cast")), pct_votes=_float(s.findtext("percent_votes_cast")),
               electorates_final=_int(s.findtext("total_electorates_final")), minimal=_int(s.findtext("total_minimal_votes")),
               specials=_int(s.findtext("total_special_votes")), party={})
    for p in r.find("partystatus"):
        code = parties.get(p.get("p_no"), {}).get("code", p.get("p_no"))
        nat["party"][code] = dict(votes=_int(p.findtext("votes")), pct=_float(p.findtext("percent_votes")),
                                  party_seats=_int(p.findtext("party_seats")), cand_seats=_int(p.findtext("candidate_seats")),
                                  total_seats=_int(p.findtext("total_seats")))
    return nat


def _votes(node, parties, tag, idattr):
    out = {}
    if node is None:
        return out
    for x in node:
        k = x.get(idattr)
        if tag == "party":
            k = parties.get(k, {}).get("code", k)
        out[k] = out.get(k, 0) + _int(x.findtext("votes"))
    return out


def parse_electorate(body, parties):
    r = ET.fromstring(body)
    s = r.find("statistics")
    return dict(final=r.get("final") == "true", updated=r.get("updated"),
                vp_total=_int(s.findtext("total_voting_places")), vp_counted=_int(s.findtext("total_voting_places_counted")),
                pct_places=_float(s.findtext("percent_voting_places_counted")), votes_cast=_int(s.findtext("total_votes_cast")),
                pct_votes=_float(s.findtext("percent_votes_cast")), party_informal=_int(s.findtext("total_party_informals")),
                cand_informal=_int(s.findtext("total_candidate_informals")),
                party=_votes(r.find("partyvotes"), parties, "party", "p_no"),
                cand=_votes(r.find("candidatevotes"), parties, "cand", "c_no"))


def parse_place(body, parties):
    r = ET.fromstring(body)
    s = r.find("statistics")
    return dict(vp_id=r.get("vp_id"), host_e=r.get("vp_e_no"), e_no=r.get("e_no"), vp_no=r.get("vp_no"), updated=r.get("updated"),
                received=r.findtext("time_received") or "", issued=_int(s.findtext("total_issued_ballot_papers")),
                party_informal=_int(s.findtext("total_party_informals")), cand_informal=_int(s.findtext("total_candidate_informals")),
                party=_votes(r.find("partyvotes"), parties, "party", "p_no"),
                cand=_votes(r.find("candidatevotes"), parties, "cand", "c_no"))


LISTING = re.compile(r'href="(\d\d-\d{5}\.xml)"[^\n]*?(\d{4}-\d\d-\d\d \d\d:\d\d)')


def parse_listing(html):
    """Apache directory index -> {filename: last-modified string}."""
    return {m.group(1): m.group(2) for m in LISTING.finditer(html)}


# ---------------------------------------------------------------- state
def load_state():
    if os.path.exists(STATE):
        return json.load(open(STATE, encoding="utf-8"))
    return dict(updated=None, pulled_at=None, national={}, electorates={})


def empty_electorate(name):
    return dict(name=name, final=False, updated=None, vp_total=0, vp_counted=0, votes_cast=0, party={}, cand={}, places={})


def pull(full=False, places=True, verbose=True, log=print):
    """One sweep of the feed. Returns the merged state (also written to feed_state.json)."""
    ref = load_ref()
    parties = ref["parties"]
    state = load_state()
    stamp = utc_stamp()
    snapdir = os.path.join(SNAPS, stamp)
    body = get("election.xml")
    save_raw(snapdir, "election.xml", body)
    nat = parse_election(body, parties)
    prev_counted = {e: state["electorates"].get(e, {}).get("vp_counted", -1) for e in ref["electorates"]}

    def fetch_e(e_no):
        path = f"e{int(e_no):02d}/e{int(e_no):02d}.xml"
        b = get(path)
        save_raw(snapdir, path, b)
        return e_no, parse_electorate(b, parties)

    with ThreadPoolExecutor(THREADS) as ex:
        results = list(ex.map(fetch_e, sorted(ref["electorates"], key=int)))
    changed = []
    for e_no, parsed in results:
        cur = state["electorates"].setdefault(e_no, empty_electorate(ref["electorates"][e_no]))
        cur.update(parsed)
        cur["name"] = ref["electorates"][e_no]
        reported = sum(1 for x in cur["places"].values() if x.get("received"))
        if full or parsed["vp_counted"] != prev_counted[e_no] or (places and reported < parsed["vp_counted"]):
            changed.append(e_no)   # a place file that failed last time is picked up on the next sweep

    fetched = 0
    if places and changed:
        def listing(e_no):
            d = f"e{int(e_no):02d}/votingplaces/"
            try:
                return e_no, parse_listing(get(d).decode("utf-8", "replace"))
            except FeedError as e:
                log(f"listing failed {e}")
                return e_no, {}

        with ThreadPoolExecutor(THREADS) as ex:
            lists = dict(ex.map(listing, changed))
        todo = []
        for e_no, files in lists.items():
            have = state["electorates"][e_no]["places"]
            for fn, mod in files.items():
                key = fn[:-4]
                if full or key not in have or have[key].get("lastmod") != mod:
                    todo.append((e_no, fn, mod))

        def fetch_vp(item):
            e_no, fn, mod = item
            path = f"e{int(e_no):02d}/votingplaces/{fn}"
            try:
                b = get(path)
            except FeedError as e:
                log(f"place failed {e}")
                return None
            save_raw(snapdir, path, b)
            p = parse_place(b, parties)
            p["lastmod"] = mod
            return e_no, fn[:-4], p

        with ThreadPoolExecutor(THREADS) as ex:
            for r in ex.map(fetch_vp, todo):
                if r:
                    e_no, key, p = r
                    state["electorates"][e_no]["places"][key] = p
                    fetched += 1

    state["updated"] = nat["updated"]
    state["pulled_at"] = stamp
    state["national"] = nat
    atomic_json(state, STATE)
    if verbose:
        log(f"{stamp} feed updated {nat['updated']}: {nat['counted']} places ({nat['pct_places']}%), {nat['votes_cast']:,} votes, "
            f"{nat['electorates_final']} electorates final; {len(changed)} electorates changed, {fetched} place files fetched")
    return state


def status(state):
    n = state.get("national") or {}
    print(f"pulled {state.get('pulled_at')}  feed updated {state.get('updated')}  places {n.get('counted')} ({n.get('pct_places')}%)  votes {n.get('votes_cast', 0):,}")
    tot = sum(v["votes"] for v in n.get("party", {}).values()) or 1
    print("  " + "  ".join(f"{c} {v['votes'] * 100 / tot:.1f}" for c, v in sorted(n.get("party", {}).items(), key=lambda x: -x[1]["votes"])[:9]))
    for e_no, e in sorted(state["electorates"].items(), key=lambda x: int(x[0])):
        ct = sum(e["cand"].values())
        top = sorted(e["cand"].items(), key=lambda x: -x[1])[:2]
        print(f"  {e_no:>2} {e['name']:24} {e['vp_counted']:>3}/{e['vp_total']:<3} places {len(e['places']):>3} files  cand votes {ct:>7,}  "
              + (f"lead {top[0][0]} +{top[0][1] - top[1][1]}" if len(top) == 2 and ct else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["pull", "ref", "status"])
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--no-places", action="store_true")
    a = ap.parse_args()
    os.makedirs(DATA, exist_ok=True)
    if a.cmd == "ref":
        ref = load_ref(refresh=True)
        print(f"{len(ref['parties'])} parties, {len(ref['electorates'])} electorates, {len(ref['candidates'])} candidates, {len(ref['places'])} places")
    elif a.cmd == "pull":
        pull(full=a.full, places=not a.no_places)
    else:
        status(load_state())


if __name__ == "__main__":
    main()
