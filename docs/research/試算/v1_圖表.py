"""產生企劃書 v1 第 7 章的兩張數據圖，輸出到 docs/圖/。數字全部來自 v1_門市帳.py。
執行：uv run --no-project --with matplotlib python v1_圖表.py
"""
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402

import v1_門市帳 as v1  # noqa: E402

OUT = Path(__file__).resolve().parents[2] / "圖"
font_manager.fontManager.addfont(r"C:\Windows\Fonts\msjh.ttc")  # shortcut: 只在 Windows 找得到字型，換平台時改路徑
plt.rcParams.update({"font.family": "Microsoft JhengHei", "axes.unicode_minus": False, "font.size": 11})
SURF, INK, INK2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
COLORS = ("#2a78d6", "#eb6834", "#1baf7a", "#eda100")


def style(ax, xgrid=False):
    ax.set_facecolor(SURF)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=INK2, length=0)
    ax.grid(axis="x" if xgrid else "y", color=GRID, linewidth=1)
    ax.set_axisbelow(True)


def save(fig, name):
    OUT.mkdir(exist_ok=True)
    fig.savefig(OUT / name, dpi=200, facecolor=SURF, bbox_inches="tight")
    plt.close(fig)
    print("wrote", OUT / name)


def fig_budget():
    """圖 5：試點預算，依帳別堆疊（萬元）。"""
    rows = [("維運 0.25 名", v1.budget(fte=0.25)), ("維運 0.5 名", v1.budget(fte=0.5))]
    labels = ["裝置（門市帳）", "營運（門市帳）", "開發（產品線帳）", "試點期維運（產品線帳）"]
    fig, ax = plt.subplots(figsize=(9, 2.8), facecolor=SURF)
    style(ax, xgrid=True)
    totals = []
    for y, (_, vals) in enumerate(rows):
        left = 0
        for v, col, lab in zip(vals, COLORS, labels):
            w = v / 1e4
            ax.barh(y, w, left=left, color=col, edgecolor=SURF, linewidth=2, height=0.55, label=lab if y == 0 else None)
            if w >= 20:
                ax.text(left + w / 2, y, f"{w:.0f}", ha="center", va="center", color=INK, fontsize=10)
            left += w
        ax.text(left + 4, y, f"合計 {left:.0f} 萬", va="center", color=INK, fontsize=11)
        totals.append(round(left))
    ax.set_yticks(range(len(rows)), [r[0] for r in rows], color=INK)
    ax.invert_yaxis()
    ax.set_xlim(0, 400)
    ax.set_xlabel("萬元（律師費、教育訓練工時與工程師設備待估，未列）", color=INK2)
    ax.legend(frameon=False, labelcolor=INK, ncol=4, loc="upper left", bbox_to_anchor=(0, 1.3), fontsize=10)
    ax.set_title("試點預算約 308～351 萬：門市帳約 128 萬，其餘是產品線帳", loc="left", color=INK, pad=40, fontsize=13)
    save(fig, "圖5-試點預算.png")
    return totals


def fig_threshold():
    """圖 6：門市帳 5 年內回本，回廠率需提高的幅度。"""
    names = list(v1.BAY)
    vals = [v1.need_pp(bay) for bay in v1.BAY.values()]
    fig, ax = plt.subplots(figsize=(8, 4), facecolor=SURF)
    style(ax)
    xs = range(len(vals))
    ax.bar(xs, vals, color=COLORS[0], width=0.5, edgecolor=SURF, linewidth=2)
    for x, v in zip(xs, vals):
        ax.text(x, v + 0.3, f"{v:.1f}", ha="center", color=INK, fontsize=12)
    ax.axhline(5, color=INK2, linewidth=1.5, linestyle=(0, (4, 3)), label="提高 5 個百分點：5 年回不了本")
    ax.legend(frameon=False, labelcolor=INK2, loc="upper right", fontsize=10)
    ax.set_xticks(list(xs), ["不計預先叫料", "預先叫料每次省 2 天", "每次省 4 天"], color=INK)
    ax.set_ylim(0, 14)
    ax.set_ylabel("回廠率需提高（百分點）", color=INK2)
    ax.set_title("門市帳要在 5 年內回本，回廠率需提高的幅度", loc="left", color=INK, fontsize=13)
    save(fig, "圖6-回本門檻.png")
    return [round(v, 1) for v in vals]


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    assert fig_budget() == [308, 351]
    assert fig_threshold() == [11.6, 9.3, 7.0]
    print("self-checks passed")
