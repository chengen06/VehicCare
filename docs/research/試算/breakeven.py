"""第一期試點財務試算（損益兩平法）。

輸出三件事：
1. 試點 6 個月的總成本（一次性投資＋營運）。
2. 長期每台車每年成本，以及回廠率至少要提高幾個百分點才划算（考慮客戶留下後的平均留存年數）。
3. 試點樣本能量測到多小的差異。
"""
import math
import sys

sys.stdout.reconfigure(encoding="utf-8")

CARS, SHOPS = 300, 2
MONTHS = 15       # Q32、Q44：安裝 3 個月＋每台觀察 12 個月；共用費用（LINE、雲端）付滿 15 個月
CAR_MONTHS = 13.5 # 每台平均連線月數：安裝期平均晚 1.5 個月上線
MARGIN = 0.42                     # 財政部同業利潤標準 951199 其他汽車維修毛利率（稅務基準）
SPEND = {"保守": 17242, "基準": 24821, "樂觀": 32400}   # 每位客戶每年保養維修花費（暫定）
RETENTION = (0.70, 0.80)          # 目前回廠率（實務推估）
REPAIRS_PER_CAR = 1.65            # 每位客戶每年維修次數（Q10 換算）
REPAIR_TICKET = 14625             # 維修平均客單價（Q10 加權中間值）

# 低／基準／高
DEVICE = (2070, 2981, 3975)       # Q29：Alibaba 批發 US$62.5（不含 NCC，下限）；US$90 零售；US$120 零售（×33.126）
CONN = (55, 55, 95)               # SIM（LTE-M 40 元；高＝M1-C 80 元）＋連線管理平台 15 元，每台每月
LINE = (0, 1000, 1000)            # 2026-11-01 新方案（未稅）：低＝輕用量 200 則（不可加購，額度用完當月推不出去）；基準、高＝中用量 3,000 則
CLOUD = (2000, 3000, 5000)        # 雲端主機每月（假設，未查證）
DEV = (1054080, 1368000, 1368000) # 2 名工程師 × 6 個月
WARRANTY_RATE = (0.01, 0.02, 0.03)  # 保固期內回修率（實務推估）
RECOVERY = 0.70                   # Q39：流失客戶的裝置回收率（保守假設，範圍 0.5～0.9）
CHURN = 0.25                      # 每年流失率＝1−回廠率中間值
RESIDUAL = 0.5                    # 未歸還裝置的平均殘值比例（假設）
DEVICE_LIFE = 3                   # 裝置攤提年數（假設）


def pilot(i):
    device = CARS * DEVICE[i]  # 試點一次買足；未歸還的損失算在長期每台成本
    running = CAR_MONTHS * CARS * CONN[i] + MONTHS * (SHOPS * LINE[i] + CLOUD[i]) + 1000
    return device, running, DEV[i]


def per_car_year(i):
    device = DEVICE[i] / DEVICE_LIFE + DEVICE[i] * RESIDUAL * CHURN * (1 - RECOVERY)
    conn = CONN[i] * 12
    shared = (SHOPS * LINE[i] + CLOUD[i]) * 12 / CARS
    warranty = REPAIRS_PER_CAR * WARRANTY_RATE[i] * REPAIR_TICKET * (1 - MARGIN)  # 延保第二年的回修成本
    return device + conn + shared + warranty


def need_pp(cost, spend, r):
    life = 1 / (1 - r)  # 多留住的客戶之後依目前回廠率繼續回來的平均年數（不折現）
    return cost / (spend * MARGIN * life) * 100


def ci_halfwidth(p, n1, n2):
    return 1.96 * math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2)) * 100


if __name__ == "__main__":
    print(f"== 試點 {MONTHS} 個月成本 ==")
    for name, i in (("低", 0), ("基準", 1), ("高", 2)):
        d, r, dev = pilot(i)
        print(f"{name}: 裝置 {d:,.0f}　營運 {r:,.0f}　開發 {dev:,.0f}　合計 {d + r + dev:,.0f}")

    print("\n== 長期：每台車每年成本與損益兩平所需提高幅度（pp）==")
    for name, i in (("低", 0), ("基準", 1), ("高", 2)):
        c = per_car_year(i)
        cells = []
        for s_name, s in SPEND.items():
            lo, hi = need_pp(c, s, RETENTION[1]), need_pp(c, s, RETENTION[0])
            cells.append(f"{s_name} {lo:.1f}～{hi:.1f}")
        print(f"{name}成本 每台每年 {c:,.0f} 元：" + "　".join(cells))

    print("\n== 試點能量到多小的差異（回廠率 75%，95% 信賴區間半寬；80% 檢定力約 ×1.43）==")
    for n2 in (300, 600, 900):
        h = ci_halfwidth(0.75, 300, n2)
        print(f"實驗組 300 台 vs 對照組 {n2}：±{h:.1f} pp；最小可偵測差異約 {h / 1.96 * 2.8:.1f} pp")

    # 自我檢查
    assert pilot(1)[0] == 300 * 2981
    assert pilot(1)[1] == 13.5 * 300 * 55 + 15 * (2 * 1000 + 3000) + 1000
    assert abs(need_pp(10, 10 / MARGIN, 0.0) - 100) < 1e-9
    assert abs(ci_halfwidth(0.5, 1, 1) - 1.96 * math.sqrt(0.5) * 100) < 1e-9
