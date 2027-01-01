"""Draw chart.png from the saved logs. Usage: python3 brazil/chart.py  (needs matplotlib)"""
import csv, os
from datetime import datetime, timedelta
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as md

HERE = os.path.dirname(os.path.abspath(__file__))
BLUE, ORANGE, INK, INK2, GRID, AXIS = "#257de0", "#f47230", "#191919", "#666666", "#e7e7e7", "#c2c2c2"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10, "text.color": INK, "axes.edgecolor": AXIS,
                     "xtick.color": INK2, "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False})


def rows(name):
    with open(os.path.join(HERE, name)) as fh:
        return list(csv.DictReader(fh))


def style(ax, title):
    ax.set_title(title, loc="left", fontsize=11, fontweight="bold")
    ax.grid(axis="y", color=GRID, lw=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(length=0, pad=7)
    ax.xaxis.set_major_formatter(md.DateFormatter("%-I:%M %p"))


def brazil():
    f = rows("forecast_log.csv")
    t = [datetime.fromisoformat(r["time_utc"][:19]) - timedelta(hours=4) for r in f]
    raw, fc = [float(r["raw_lula"]) for r in f], [float(r["logged_forecast_lula"]) for r in f]
    fc = [v if v < 56 else None for v in fc]
    ok = [(a, b) for a, b in zip(t, fc) if b is not None]
    fig, (a, b) = plt.subplots(2, 1, figsize=(8.5, 7), sharex=True, gridspec_kw={"height_ratios": [3, 2], "hspace": 0.28})
    a.axhline(51.77, color=INK2, lw=1, ls=(0, (4, 3)))
    a.axhline(50, color=AXIS, lw=1)
    a.plot(t, raw, color="#8f8f8f", lw=2, label="Raw count")
    a.plot(*zip(*ok), color=BLUE, lw=2, label="Model")
    a.set_ylim(48.5, 55.5)
    a.yaxis.set_major_formatter(lambda v, _: f"{v:.0f}%")
    a.text(t[-1], 51.95, "Final result 51.77%", ha="right", va="bottom", color=INK2, fontsize=9)
    a.legend(frameon=False, loc="upper right")
    a.text(t[0], 48.65, "Not shown: a 6:09 PM model run of 60.8%, from an incomplete download", color=INK2, fontsize=8.5)
    style(a, "Lula's share of the vote: raw count and model")
    m = rows("market_prices.csv")
    mt = [datetime.strptime(r["minute_utc"], "%Y-%m-%dT%H:%MZ") - timedelta(hours=4) for r in m]
    b.plot(mt, [100 * float(r["polymarket_lula_wins"]) for r in m], color=ORANGE, lw=2)
    b.set_ylim(0, 103)
    b.yaxis.set_major_formatter(lambda v, _: f"{v:.0f}¢")
    style(b, "Polymarket price of a Lula win, average per minute")
    b.set_xlabel("October 25, 2026, New York time", color=INK2)
    fig.savefig(os.path.join(HERE, "chart.png"), dpi=160, bbox_inches="tight")


brazil()
