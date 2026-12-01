"""Q31：多年期現金流與回收期（只算本公司 2 家店，不含第二期對外販售的營收）。

第 1 年＝試點 300 台；第 2 年起推廣到 2 家店的過保客戶 × 安裝率，之後台數不變。
效益分兩層：
- 回廠率：提高 u，代表每年多留住 u×安裝台數 位客戶；留下的人之後依目前回廠率繼續回來。
- 在廠時間（上行情境，Q37）：預先叫料省下的工位日毛利，依台數比例放大。
"""
import sys
import breakeven as b
from pilot_design import bay_upside

sys.stdout.reconfigure(encoding="utf-8")

BASE = 1050        # 2 家店過保客戶：每家 600～800 位 × 2 × 過保 75%，取中間值
R = 0.75           # 目前回廠率中間值
I = 1              # 基準成本情境
BAY = {"不計": None, "省 2 天": (0.10, 0.9, 2), "省 4 天": (0.10, 0.9, 4)}  # (故障燈率, 叫對率, 省幾天)；叫對率 9 成是技師實務估計


def running_per_car():
    """每台每年現金支出（不含買裝置）：連線、延保回修、未歸還裝置的補購。"""
    warranty = b.REPAIRS_PER_CAR * b.WARRANTY_RATE[I] * b.REPAIR_TICKET * (1 - b.MARGIN)
    replace = b.DEVICE[I] * b.CHURN * (1 - b.RECOVERY)
    return b.CONN[I] * 12 + warranty + replace


def cashflow(u, install, years=3, dev=True, bay=None, spend=b.SPEND["基準"]):
    """回傳每年年底的累計現金流。"""
    n = [b.CARS] + [install * BASE] * (years - 1)
    shared = (b.SHOPS * b.LINE[I] + b.CLOUD[I]) * 12
    bought = [0.0] * years  # 每年買進的裝置台數；滿 DEVICE_LIFE 年那批要汰換
    cum, out = 0.0, []
    for t in range(years):
        if t == 0:
            cost = sum(b.pilot(I)) - (0 if dev else b.DEV[I])
            bought[0] = b.CARS
        else:
            bought[t] = max(n[t] - n[t - 1], 0) + (bought[t - b.DEVICE_LIFE] if t >= b.DEVICE_LIFE else 0)
            cost = bought[t] * b.DEVICE[I] + n[t] * running_per_car() + shared
        extra = sum(u * n[s] * R ** (t - s) for s in range(t + 1))  # 累計多留住、仍在回廠的客戶
        gain = extra * spend * b.MARGIN + (bay_upside(*bay) * n[t] / b.CARS if bay else 0)
        cum += gain - cost
        out.append(cum)
    return out


def payback(flows):
    return next((t + 1 for t, v in enumerate(flows) if v >= 0), None)


if __name__ == "__main__":
    for dev in (True, False):
        print("== 含開發費 ==" if dev else "\n== 不含開發費（由第二期對外販售分攤）==")
        for bay_name, bay in BAY.items():
            print(f"在廠時間效益：{bay_name}")
            for u in (0.05, 0.08, 0.10):
                f = cashflow(u, 0.5, years=7, dev=dev, bay=bay)
                p = payback(f)
                print(f"  安裝率 50%、回廠率提高 {u * 100:.0f}pp：Y3 {f[2] / 1e4:,.0f}萬　Y5 {f[4] / 1e4:,.0f}萬　Y7 {f[6] / 1e4:,.0f}萬"
                      f"　→ {'第 %d 年回本' % p if p else '7 年內回不了本'}")

    print("\n== 第二期要多少台車·年才能攤完開發費 ==")
    for m in (50, 100, 200):
        print(f"每台每月毛利 {m} 元：{b.DEV[I] / (m * 12):,.0f} 台·年")

    print("\n== 攤到每張工單 ==")
    for visits, cust in ((150, 800), (175, 700), (200, 600)):
        per = visits * 12 / cust
        print(f"每家每月 {visits} 台、{cust} 位客戶：每人每年 {per:.2f} 次，每張工單 {b.per_car_year(I) / per:,.0f} 元")

    # 自我檢查
    f0 = cashflow(0, 0.5)
    assert f0[0] == -sum(b.pilot(I))
    assert f0[2] < f0[1] < f0[0] < 0
    assert cashflow(0.1, 0.5, dev=False)[0] - cashflow(0.1, 0.5)[0] == b.DEV[I]
    print("\nself-checks passed")
