"""試點設計試算：樣本數、轉介紹門檻、在廠時間上行情境。沿用 breakeven.py 的參數。"""
import sys
from breakeven import CARS, MARGIN, SPEND, per_car_year, REPAIR_TICKET

sys.stdout.reconfigure(encoding="utf-8")

P = 0.75
Z = 1.96 + 0.84  # 雙尾 5%、檢定力 80%
VAR = P * (1 - P)


MAINT_TICKET = 0.3 * 10000 + 0.7 * 4500        # Q10：保養客單，歐:日＝3:7，取區間中點
TICKET = 0.45 * MAINT_TICKET + 0.55 * REPAIR_TICKET  # 保養:維修＝45:55
OPEN_DAYS = 26                                  # 每月營業日（假設）
BAY_SHARE = 0.4                                 # Q37：等零件的車約 4 成卡在工位，6 成移到停等區


def gp_bayday(visits, bays):
    """每家每月來車數、工位數 → 每工位日毛利。"""
    return visits * TICKET / (bays * OPEN_DAYS) * MARGIN


def bay_upside(mil, hit, days, share=BAY_SHARE):
    """300 台一年因預先叫料省下的工位日毛利；只算卡在工位的那部分，停等區的場地成本另計。"""
    return CARS * mil * hit * share * days * gp_bayday(175, 4.5)


def n_equal(d_pp, var_factor=1.0):
    """兩組人數相同時，每組需要幾人才能偵測 d_pp 個百分點。"""
    d = d_pp / 100
    return Z**2 * 2 * VAR * var_factor / d**2


def n_treat(d_pp, n_ctrl, var_factor=1.0):
    """對照組人數固定時，實驗組需要幾人；做不到回傳 None。"""
    d = d_pp / 100
    room = d**2 / (Z**2 * VAR * var_factor) - 1 / n_ctrl
    return 1 / room if room > 0 else None


if __name__ == "__main__":
    print("== 偵測差異所需樣本（回廠率 75%，雙尾 5%，檢定力 80%）==")
    for d in (4.5, 5.0, 6.8, 10.0):
        line = f"差異 {d}pp：兩組各 {n_equal(d):,.0f}"
        for ctrl in (600, 900):
            t = n_treat(d, ctrl)
            line += f"；對照 {ctrl} 時實驗組 {t:,.0f}" if t else f"；對照 {ctrl} 時做不到"
        print(line)

    print("\n== 用歷史工單校正（變異數 ×(1−ρ²)）後，偵測 5pp 每組所需 ==")
    for rho in (0.3, 0.5, 0.7):
        print(f"ρ={rho}：每組 {n_equal(5.0, 1 - rho**2):,.0f}")

    cost = per_car_year(1) * CARS
    life = 1 / (1 - P)
    print(f"\n== 300 台每年成本 {cost:,.0f} 元（基準）==")
    for name, s in SPEND.items():
        value = s * MARGIN * life
        print(f"{name}：一位新客戶留存期毛利 {value:,.0f}，只靠轉介紹打平需每年 {cost / value:.1f} 位")

    # Q37 上行情境：店裡排不進車時，預先叫料省下的工位日可以接別的車。
    # Q37 實務：約 4 成卡在工位；叫對率 9 成是技師估計（與「故障碼不一定指向零件」有落差，試點量測）。
    print(f"\n平均客單 {TICKET:,.0f}；每工位日毛利 {gp_bayday(175, 4.5):,.0f}（範圍 {gp_bayday(150, 6):,.0f}～{gp_bayday(200, 3):,.0f}）")
    for mil, hit in ((0.05, 0.9), (0.10, 0.7), (0.10, 0.9), (0.20, 0.9)):
        row = []
        for d in (1, 2, 4, 7):
            v = bay_upside(mil, hit, d)
            row.append(f"{d}天 {v / 1e4:.0f}萬（{v / cost:.0%}）")
        print(f"故障燈 {mil:.0%}、叫對 {hit:.0%}：" + "　".join(row))

    # 自我檢查
    assert abs(n_equal(10) - Z**2 * 2 * VAR / 0.01) < 1e-9
    assert n_treat(5.0, 10) is None
    assert abs(bay_upside(1, 1, 1, share=1) - CARS * gp_bayday(175, 4.5)) < 1e-6
    assert abs(1 / n_treat(10, 10**12) - 0.01 / (Z**2 * VAR)) < 1e-6
    print("\nself-checks passed")
