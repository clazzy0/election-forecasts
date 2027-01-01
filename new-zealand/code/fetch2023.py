#!/usr/bin/env python3
"""Download the 2023 official results by voting place from the Wayback Machine.

The files come from the Internet Archive's copy of electionresults.govt.nz, with one request every few seconds and a long
pause on 429. Files land in data/elections/nz2026/raw2023/ and are never re-fetched once present.

  python3 lib/elections/nz/fetch2023.py            party + candidate votes by voting place, electorates 1-72
  python3 lib/elections/nz/fetch2023.py --extra    the electorate-level files too
"""
import os, sys, time, urllib.request, urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
RAW = os.path.join(ROOT, "data", "elections", "nz2026", "raw2023")
SITE = "https://electionresults.govt.nz/electionresults_2023/"
WAYBACK = "http://web.archive.org/web/2026id_/"
EXTRA = ["statistics/csv/party-votes-and-turnout-by-electorate.csv", "statistics/csv/candidate-votes-and-turnout-by-electorate.csv",
         "statistics/csv/votes-for-registered-parties-by-electorate.csv", "statistics/csv/overall-results-summary.csv"]


def get(url, timeout=90):
    req = urllib.request.Request(url, headers={"User-Agent": "election-forecasts/1.0 (one request every few seconds)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch(path, gap=6.0):
    out = os.path.join(RAW, path.replace("statistics/csv/", ""))
    if os.path.exists(out) and os.path.getsize(out) > 200:
        return "have"
    wait = 120
    for attempt in range(8):
        try:
            body = get(WAYBACK + SITE + path)
            if body[:1] == b"<" and b"Too Many" in body[:300]:
                raise urllib.error.HTTPError(path, 429, "429 in body", {}, None)
            open(out, "wb").write(body)
            time.sleep(gap)
            return f"ok {len(body)}"
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return "404"
            print(f"  {path}: HTTP {e.code}, sleeping {wait}s", flush=True)
            time.sleep(wait)
            wait = min(wait * 2, 900)
        except Exception as e:
            print(f"  {path}: {e!r}, sleeping 30s", flush=True)
            time.sleep(30)
    return "failed"


def main():
    os.makedirs(RAW, exist_ok=True)
    paths = []
    if "--extra" in sys.argv:
        paths += EXTRA
    for n in range(1, 73):
        paths += [f"statistics/csv/party-votes-by-voting-place-{n}.csv", f"statistics/csv/candidate-votes-by-voting-place-{n}.csv"]
    for p in paths:
        r = fetch(p)
        if r != "have":
            print(time.strftime("%H:%M:%S"), p, r, flush=True)


if __name__ == "__main__":
    main()
