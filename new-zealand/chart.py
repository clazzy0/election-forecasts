"""Draw chart.png from the saved logs. Usage: python3 new-zealand/chart.py  (needs matplotlib)"""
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


def new_zealand():
    r = [x for x in rows("forecast_log.csv") if x["ask_luxon"] and "2026-11-07T06:05" <= x["at"] <= "2026-11-07T11:30"]
    t = [datetime.fromisoformat(x["at"][:19]) - timedelta(hours=5) for x in r]
    ask, model = [100 * float(x["ask_luxon"]) for x in r], [float(x["luxon"]) for x in r]
    gap = [m - a for m, a in zip(model, ask)]
    fig, (a, b) = plt.subplots(2, 1, figsize=(8.5, 6.6), sharex=True, gridspec_kw={"height_ratios": [3, 2], "hspace": 0.28})
    a.plot(t, ask, color=ORANGE, lw=2, label="Polymarket price")
    a.plot(t, model, color=BLUE, lw=2, label="Model")
    a.set_ylim(0, 103)
    a.yaxis.set_major_formatter(lambda v, _: f"{v:.0f}%")
    a.legend(frameon=False, loc="lower right")
    i = next(k for k, x in enumerate(r) if x["at"][11:16] == "08:52")
    a.plot([t[i], t[i]], [ask[i], model[i]], color=INK, lw=1.2, marker="o", ms=4)
    a.annotate("3:52 AM: model 83%, market 55%", xy=(t[i], ask[i]), xytext=(t[i], 30), ha="center", fontsize=9, color=INK,
               arrowprops={"arrowstyle": "-", "color": INK2, "lw": 0.8, "shrinkB": 4})
    style(a, "Chance that Christopher Luxon stays prime minister")
    b.fill_between(t, 0, gap, color=BLUE, alpha=0.25, lw=0)
    b.plot(t, gap, color=BLUE, lw=1.5)
    b.axhline(0, color=AXIS, lw=1)
    b.set_ylim(-35, 35)
    b.yaxis.set_major_formatter(lambda v, _: f"{v:+.0f}" if v else "0")
    style(b, "Edge: model minus market, in points")
    b.set_xlabel("November 7, 2026, New York time", color=INK2)
    fig.savefig(os.path.join(HERE, "chart.png"), dpi=160, bbox_inches="tight")


new_zealand()
