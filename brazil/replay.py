"""Rerun the forecast on every vote snapshot saved on election night and compare it with what was logged at the time.

Usage: python3 brazil/replay.py      (Python 3.9+, no packages, no network)
Writes brazil/forecast_log.csv.
"""
import csv, gzip, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
sys.path.insert(0, HERE)
from brazil_tse import project

FINAL = 51.77   # Lula's reported share of valid votes


def load(name):
    with gzip.open(os.path.join(DATA, name), "rt") as fh:
        return json.load(fh)


def main():
    r1 = load("r1_mun.json.gz")
    stamps = [f[5:11] for f in os.listdir(DATA) if f.startswith("proj_")]
    stamps.sort(key=lambda s: (s < "120000", s))            # the last run is just after midnight UTC
    rows, same = [], 0
    print("UTC     counted   raw   logged  replayed  error vs final")
    for s in stamps:
        logged = json.load(open(os.path.join(DATA, f"proj_{s}.json")))
        now = project(r1, load(f"r2_mun_{s}.json.gz"))
        match = abs(now["proj_L"] - logged["proj_L"]) < 1e-9
        same += match
        day = "2026-10-26" if s < "120000" else "2026-10-25"
        t = f"{s[:2]}:{s[2:4]}:{s[4:]}"
        c, raw, pl, pr = (100 * x for x in (logged["counted_share_of_r1_votes"], logged["raw_L"], logged["proj_L"], now["proj_L"]))
        print(f"{t} {c:6.1f}% {raw:6.2f}  {pl:6.2f}  {pr:6.2f}{' ' if match else '*'}   {pl - FINAL:+.2f}")
        rows.append([f"{day}T{t}Z", f"{c:.2f}", f"{raw:.3f}", f"{pl:.3f}", f"{pr:.3f}", "yes" if match else "no"])
    with open(os.path.join(HERE, "forecast_log.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time_utc", "pct_counted", "raw_lula", "logged_forecast_lula", "replayed_forecast_lula", "replay_matches_log"])
        w.writerows(rows)
    print(f"{same} of {len(rows)} runs reproduce the logged forecast exactly; * marks the others")


if __name__ == "__main__":
    main()
