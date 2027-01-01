"""Compare the New Zealand forecast with Polymarket's price on count night.

Usage: python3 new-zealand/edge.py      (no packages, no network)
Uses the chance that Christopher Luxon stays prime minister and Polymarket's ask for it, both logged live about every 2 minutes.
"""
import csv, os
from datetime import datetime, timedelta

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "forecast_log.csv")
ET = timedelta(hours=5)   # the log is in UTC


def at(h, m):
    return datetime(2026, 11, 7, h, m)


with open(LOG) as fh:
    rows = [(datetime.fromisoformat(r["at"][:19]) - ET, float(r["luxon"]), 100 * float(r["ask_luxon"]))
            for r in csv.DictReader(fh) if r["ask_luxon"]]
rows = [r for r in rows if at(1, 5) <= r[0] <= at(10, 0)]

gap = [(t, m, a) for t, m, a in rows if at(2, 27) <= t < at(3, 53)]
print(f"{gap[0][0]:%H:%M} to {gap[-1][0]:%H:%M} ET, {len(gap)} readings: forecast averaged "
      f"{sum(m - a for _, m, a in gap) / len(gap):.1f} points above the ask, never less than {min(m - a for _, m, a in gap):.1f}")
after = next(r for r in rows if r[0] >= at(4, 18))
print(f"ask went from {gap[-1][2]:.0f} at {gap[-1][0]:%H:%M} to {after[2]:.0f} at {after[0]:%H:%M}")

print("\nWhole night, one check an hour: did the ask move toward the forecast over the next hour?")
for start in (5, 20, 35, 50):
    hits = []
    for hour in range(1, 6):
        t0 = at(hour, start)
        _, m, a = next(r for r in rows if r[0] >= t0)
        later = next(r[2] for r in rows if r[0] >= t0 + timedelta(hours=1))
        hits.append((later - a) * (m - a) > 0)
    print(f"  checks at :{start:02d} past the hour: {sum(hits)} of {len(hits)}")
