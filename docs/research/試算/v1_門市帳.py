"""企劃書 v1 財務試算：3 家店、分兩本帳（2026-11-28 決議）。

沿用 breakeven.py、cashflow.py、pilot_design.py 的參數（那三支是 v0 兩家店的試算，保留不改），改動：
- 3 家店：過保客戶約 1,575 位，推廣期安裝率 50% 約 788 台；每家一個 LINE 官方帳號。
- 延保是門市政策，移出 VehicCare，不算延保回修成本。
- 加入裝置故障免費換新（VehicCare 保固，年故障率 3%，假設）與一次性安裝獎金（每台 150 元，上線滿 30 天才發）。
- 門市帳：每台車的現金成本，對比回廠率與預先叫料的效益。產品線帳：開發與系統維運，由第二期回收。
執行：python v1_門市帳.py
"""
import sys

import breakeven as b
from pilot_design import bay_upside

I = 1                      # 基準成本情境
SHOPS = 3
BASE = 1575                # 3 家店過保客戶：每家 600～800 位 × 3 × 過保 75%，取中間值
INSTALL = 0.5              # 推廣期安裝率（試點後用實測值）
R = 0.75                   # 目前回廠率中間值
COMM = 150                 # 安裝獎金：服務顧問 100 元＋技師 50 元（建議值，沒有公開依據）
FAIL = 0.03                # 裝置年故障率（假設，待供應商確認）
FTE_MONTH = 114000         # 工程師含獎金的雇主成本（財務試算參數.md 第 2 節）
FTE_MONTH_LOW = 87840      # 不含獎金
BAY = {"不計": None, "省 2 天": (0.10, 0.9, 2), "省 4 天": (0.10, 0.9, 4)}  # (故障燈率, 叫對率, 省幾天)


def shared(i=I):
    """LINE 與雲端，每年。"""
    return (SHOPS * b.LINE[i] + b.CLOUD[i]) * 12


def per_car_year(i=I):
    """門市帳每台每年成本：裝置攤提與未歸還、故障換新、連線、LINE 與雲端（攤到推廣期台數）。"""
    d = b.DEVICE[i]
    device = d / b.DEVICE_LIFE + d * b.RESIDUAL * b.CHURN * (1 - b.RECOVERY) + FAIL * d
    return device + b.CONN[i] * 12 + shared(i) / (INSTALL * BASE)


def pilot_shop(i=I):
    """試點 15 個月的門市帳：裝置、營運（含第 3 家店的 LINE、安裝獎金、故障換新）。"""
    device = b.CARS * b.DEVICE[i]
    running = b.CAR_MONTHS * b.CARS * b.CONN[i] + b.MONTHS * (SHOPS * b.LINE[i] + b.CLOUD[i]) + 1000
    running += b.CARS * COMM + b.CARS * FAIL * b.CAR_MONTHS / 12 * b.DEVICE[i]
    return device, running


def maintenance(fte, months, cost=FTE_MONTH):
    return fte * cost * months


def budget(i=I, fte=0.25, cost=FTE_MONTH):
    """試點預算四列：裝置、營運（門市帳）、開發、試點期維運（產品線帳）。"""
    d, r = pilot_shop(i)
    return d, r, b.DEV[i], maintenance(fte, b.MONTHS, cost)


def shop_flows(u, bay=None, years=5):
    """門市帳每年年底的累計現金流。第 1 年＝試點；之後推廣到 3 家店過保客戶 × 安裝率，裝置每 3 年汰換，不折現。"""
    n = [b.CARS] + [INSTALL * BASE] * (years - 1)
    run = b.CONN[I] * 12 + b.DEVICE[I] * b.CHURN * (1 - b.RECOVERY) + FAIL * b.DEVICE[I]
    bought, cum, out = [0.0] * years, 0.0, []
    for t in range(years):
        if t == 0:
            cost, bought[0] = sum(pilot_shop()), b.CARS
        else:
            new = max(n[t] - n[t - 1], 0)
            bought[t] = new + (bought[t - b.DEVICE_LIFE] if t >= b.DEVICE_LIFE else 0)
            cost = bought[t] * b.DEVICE[I] + new * COMM + n[t] * run + shared()
        kept = sum(u * n[s] * R ** (t - s) for s in range(t + 1))  # 累計多留住、仍在回廠的客戶
        cum += kept * b.SPEND["基準"] * b.MARGIN + (bay_upside(*bay) * n[t] / b.CARS if bay else 0) - cost
        out.append(cum)
    return out


def need_pp(bay, years=5):
    """門市帳在 years 年內回本，回廠率至少要提高幾個百分點（二分搜尋）。"""
    lo, hi = 0.0, 0.5
    for _ in range(60):
        m = (lo + hi) / 2
        lo, hi = (lo, m) if shop_flows(m, bay, years)[-1] >= 0 else (m, hi)
    return hi * 100


def product_line(fte):
    """開發＋5 年維運。第 1 年＝開發 6 個月＋試點 15 個月，所以 5 年內維運 15＋48＝63 個月。"""
    return b.DEV[I] + maintenance(fte, 63)


def payback(flows):
    return next((t + 1 for t, v in enumerate(flows) if v >= 0), None)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print("== 試點預算（萬元）==")
    for name, i, fte, cost in (("低", 0, 0.25, FTE_MONTH_LOW), ("基準 0.25 名", 1, 0.25, FTE_MONTH),
                               ("基準 0.5 名", 1, 0.5, FTE_MONTH), ("高", 2, 0.5, FTE_MONTH)):
        rows = budget(i, fte, cost)
        print(f"{name}：裝置 {rows[0] / 1e4:.1f}　營運 {rows[1] / 1e4:.1f}　開發 {rows[2] / 1e4:.1f}"
              f"　維運 {rows[3] / 1e4:.1f}　合計 {sum(rows) / 1e4:.0f}（門市帳 {(rows[0] + rows[1]) / 1e4:.0f}）")

    print("\n== 門市帳每台成本 ==")
    for name, i in (("低", 0), ("基準", 1), ("高", 2)):
        print(f"{name}：每年 {per_car_year(i):,.0f} 元、每月 {per_car_year(i) / 12:,.0f} 元")
    print("長期打平（回廠率 80／75／70%）：",
          "／".join(f"{b.need_pp(per_car_year(), b.SPEND['基準'], r):.1f}" for r in (0.8, 0.75, 0.7)), "個百分點")

    print("\n== 門市帳 5 年內回本的門檻 ==")
    for k, bay in BAY.items():
        print(f"{k}：{need_pp(bay):.1f} 個百分點")
    for u in (0.05, 0.07, 0.10):
        cells = []
        for k, bay in BAY.items():
            f = shop_flows(u, bay)
            p = payback(f)
            cells.append(f"{k} Y5 {f[-1] / 1e4:+,.0f} 萬（{'第 %d 年' % p if p else '回不了本'}）")
        print(f"提高 {u * 100:.0f} 點：" + "　".join(cells))

    print("\n== 產品線帳：第二期要賣多少台·年 ==")
    for fte in (0.25, 0.5):
        tot = product_line(fte)
        cells = "　".join(f"毛利 {m} 元 {tot / (m * 12):,.0f}" for m in (50, 88, 100, 200))
        print(f"維運 {fte} 名：開發＋5 年維運 {tot / 1e4:.0f} 萬；{cells}")
    merged = [v - b.DEV[I] - maintenance(0.25, b.MONTHS) - maintenance(0.25, 12) * t
              for t, v in enumerate(shop_flows(0.10, BAY["省 4 天"]))]
    print(f"合併一本帳（10 點、省 4 天、維運 0.25 名）Y5：{merged[-1] / 1e4:+,.0f} 萬")
    print(f"轉介紹打平：300 台每年 {300 * per_car_year() / 41699:.1f} 位（一位新客戶留存期毛利 41,699 元，見 pilot_design.py）")

    # 自我檢查：企劃書 v1 引用的數字
    assert round(per_car_year()) == 1946 and round(per_car_year() / 12) == 162
    assert [round(per_car_year(i)) for i in (0, 2)] == [1520, 2855]
    assert round(sum(pilot_shop())) == 1283233
    assert [round(sum(budget(1, f)) / 1e4) for f in (0.25, 0.5)] == [308, 351]
    assert round(sum(budget(0, 0.25, FTE_MONTH_LOW)) / 1e4) == 232 and round(sum(budget(2, 0.5)) / 1e4) == 401
    assert [round(need_pp(bay), 1) for bay in BAY.values()] == [11.6, 9.3, 7.0]
    assert round(product_line(0.25) / (200 * 12)) == 1318 and round(product_line(0.5) / (50 * 12)) == 8265
    assert round(merged[-1] / 1e4) == -94
    assert payback(shop_flows(0.07, BAY["省 4 天"])) == 5 and payback(shop_flows(0.05, BAY["省 4 天"])) is None
    print("\nself-checks passed")
