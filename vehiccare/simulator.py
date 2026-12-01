"""OBD 模擬器：代替車載裝置，送 VehicCare 事件到事件 API。

用法（專案根目錄，後端要先啟動）：
  uv run python -m vehiccare.simulator                      # 情境選單（Demo 用，逐步按 Enter）
  uv run python -m vehiccare.simulator --list               # 列出所有情境
  uv run python -m vehiccare.simulator --scenario 一般故障    # 直接重播一個情境，不逐步暫停
  uv run python -m vehiccare.simulator P0420                # 手動送一筆：發動中，目前故障碼 P0420
  uv run python -m vehiccare.simulator --clear              # 手動送一筆：發動中，沒有故障碼
  uv run python -m vehiccare.simulator --off --no-data      # 手動送一筆：熄火時讀不到資料
  uv run python -m vehiccare.simulator P0420 --snapshot --device DEV-0007  # 手動送一筆車況快照（診斷請求的讀取）
  uv run python -m vehiccare.simulator --snapshot --odometer 35050 --device DEV-0008  # 快照帶里程（保養提醒）
"""
import argparse
import json
import os
import sys
import unicodedata
import urllib.error
import urllib.request
import uuid
from datetime import date, datetime, timedelta

from vehiccare.db import DEMO_DEVICE, DEMO_DEVICES

try:
    import msvcrt
except ImportError:  # shortcut: 方向鍵只支援 Windows，其他系統改成輸入數字；要在別的系統 Demo 時再補 termios
    msvcrt = None

DEFAULT_URL = "http://127.0.0.1:8000"


class ApiError(Exception):
    """後端回了錯誤狀態碼。"""


def make_event(dtcs: list[str], ignition: bool = True, no_data: bool = False,
               device: dict = DEMO_DEVICE, event_id: str | None = None,
               data: dict | None = None, kind: str = "dtc_change") -> dict:
    return {"event_id": event_id or uuid.uuid4().hex[:12], "device_id": device["device_id"],
            "vin": device["vin"] if ignition else None,
            "occurred_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "type": kind, "dtcs": [] if no_data else dtcs, "mil": bool(dtcs) and not no_data,
            "ignition": ignition, "read": "no_data" if no_data else "ok"} | (data or {})


def sensors(trigger: str, coolant_c: int, rpm: int, speed_kmh: int, load_pct: int, voltage: float) -> dict:
    """模擬的凍結資料與電瓶電壓，數值是示意。真實裝置拿得到哪些欄位，待樣品機確認。"""
    return {"voltage": voltage, "freeze_frame": {"trigger_code": trigger, "coolant_c": coolant_c, "rpm": rpm,
                                                  "speed_kmh": speed_kmh, "load_pct": load_pct}}


def step(say: str, dtcs: list[str], ignition: bool = True, no_data: bool = False, event_id: str | None = None,
         data: dict | None = None, kind: str = "dtc_change",
         driven: int | None = None) -> dict:
    return {"say": say, "dtcs": dtcs, "ignition": ignition, "no_data": no_data, "event_id": event_id, "data": data, "kind": kind,
            "driven": driven}


# 雛型的 6 個情境加診斷請求、保養提醒，依 Demo 順序，依序使用 DEMO_DEVICES 的 8 台車。
# owner：車主依序收到的結論；spec 的測試案例對照 tests/test_06_scenarios.py。
SCENARIOS = {
    "一般故障": {
        "brief": "可以繼續開",
        "show": "車還沒進廠，後台已經有技師報告與建議備料，可以先叫料；LINE 預覽是綠色卡片。",
        "owner": ["可繼續開"],
        "steps": [step("發動中出現 P0420", ["P0420"], data=sensors("P0420", 88, 2100, 65, 38, 14.1))]},
    "小寫與未知碼": {
        "brief": "立即停車＋保守處理",
        "show": "小寫的 p0217 照樣判成「立即停車」；規則表沒有的 P1234 不會被忽略，一律保守處理。",
        "owner": ["立即停車", "盡快回廠，請來電"],
        "steps": [step("裝置把故障碼回報成小寫：p0217", ["p0217"], data=sensors("p0217", 118, 2400, 60, 72, 13.9)),
                  step("又出現規則表沒有的 P1234", ["p0217", "P1234"], data=sensors("P1234", 119, 2200, 55, 70, 13.9))]},
    "同時兩個故障": {
        "brief": "合併成一則",
        "show": "兩個碼合併成一則車主報告，取最嚴重的「立即停車」；技師報告逐碼列出 P0420 與 P0524。",
        "owner": ["立即停車"],
        "steps": [step("熄火中讀到 P0420", ["P0420"], ignition=False, data={"voltage": 12.5}),
                  step("熄火中又累積 P0524", ["P0420", "P0524"], ignition=False, data={"voltage": 12.4}),
                  step("發動，兩個碼一起回報", ["P0420", "P0524"], data=sensors("P0524", 85, 800, 0, 25, 14.0))]},
    "熄火讀不到資料": {
        "brief": "不誤報已排除",
        "show": "車主只收到一則「立即停車」，熄火讀不到資料沒有被當成「故障已排除」。",
        "owner": ["立即停車"],
        "steps": [step("發動中出現 P0217", ["P0217"]),
                  step("熄火", ["P0217"], ignition=False),
                  step("熄火時裝置讀不到資料（NO DATA）", [], ignition=False, no_data=True),
                  step("再發動，P0217 還在", ["P0217"])]},
    "斷電重送": {
        "brief": "不重複通知",
        "show": "技師修好後裝置重送舊事件，系統認出是同一筆，故障沒有復活，車主只收到一則。",
        "owner": ["可繼續開"],
        "steps": [step("發動中出現 P0128", ["P0128"], event_id="resend"),
                  step("技師修好：發動中讀到空清單", []),
                  step("裝置斷電重開，重送舊的故障事件", ["P0128"], event_id="resend")]},
    "修好後又壞": {
        "brief": "間歇性故障",
        "show": "P0128 消失時只把技師報告標「已消失」、不推播車主；再出現時算新的故障，車主再收到一則。",
        "owner": ["可繼續開", "可繼續開"],
        "steps": [step("發動中出現 P0128", ["P0128"]),
                  step("技師修好：發動中讀到空清單", []),
                  step("又出現 P0128", ["P0128"])]},
    "診斷請求": {
        "brief": "收費後讀取（模擬）",
        "show": "先在畫面上完成提出、確認費用、同意與收費；讀到資料後由服務顧問送出結果。沒有故障碼也不寫「沒問題」。",
        "owner": [],  # 這個情境只送快照，費用確認與結果由示範者在畫面上操作
        "steps": [step("發動，裝置回傳車況快照：沒有故障碼", [], kind="snapshot")]},
    "保養提醒": {
        "brief": "滿 5,000 公里提醒一次",
        "show": "滿 5,000 公里只推播一次，重送與繼續行駛都不再推播，之後併入月報（MVP 未實作）。里程是模擬數據。",
        "owner": ["保養提醒"], "reports": 0,
        "steps": [step("行駛 4,900 公里", [], kind="snapshot", driven=4900),
                  step("行駛 5,050 公里", [], kind="snapshot", driven=5050, event_id="due"),
                  step("裝置重送同一筆快照", [], kind="snapshot", driven=5050, event_id="due"),
                  step("行駛 5,300 公里", [], kind="snapshot", driven=5300)]},
}
BASE_KM = 30000  # 保養提醒情境第一次執行時的上次保養里程（模擬數據）


def baseline_date() -> str:
    """保養提醒情境的上次保養日：90 天前，還不到半年，所以只會依里程觸發。"""
    return (date.today() - timedelta(days=90)).isoformat()


def scenario_device(name: str) -> dict:
    return DEMO_DEVICES[list(SCENARIOS).index(name)]


def scenario_events(name: str, base_km: int = BASE_KM) -> list[tuple[str, dict]]:
    """情境的每一步與要送的事件。每次執行的事件編號都不同；同一次執行內，重送的步驟用同一個編號。"""
    run = uuid.uuid4().hex[:8]
    return [(s["say"], make_event(s["dtcs"], s["ignition"], s["no_data"], scenario_device(name),
                                  f"{name}-{run}-{s['event_id'] or i}", 
                             s["data"] if s["driven"] is None else {"odometer_km": base_km + s["driven"]}, s["kind"]))
            for i, s in enumerate(SCENARIOS[name]["steps"], 1)]


def request_api(url: str, path: str, body: dict | None = None) -> tuple[int, str]:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url + path, data=data, method="GET" if body is None else "POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def call(url: str, path: str, body: dict | None = None):
    status, text = request_api(url, path, body)
    if status != 200:
        raise ApiError(f"{path} 回 {status}：{text}")
    return json.loads(text)


# ---- 情境輸出 ----

COLORS = {"立即停車": "31;1", "盡快回廠": "33", "可繼續開": "32"}


def paint(text: str, level: str) -> str:
    return f"\x1b[{COLORS[level]}m{text}\x1b[0m" if level in COLORS and sys.stdout.isatty() else text


def system_lines(ev: dict, status: str, report: dict | None, gone: list[str]) -> list[str]:
    """系統判斷了什麼：依後端實際產生的報告與狀態變化。"""
    if status == "duplicate":
        return ["這筆事件已經處理過（duplicate），不重複處理"]
    lines = [f"{c} 消失 → 技師報告標「已消失」，不推播車主" for c in gone]
    if report:
        lines += [f"新故障 {l['code']} {l['description']} → " + paint(l["level"], l["level"]) for l in report["lines"]]
        if len(report["lines"]) > 1:
            lines.append("合併成一份報告，取最嚴重：" + paint(report["level"], report["level"]))
    if lines:
        return lines
    if ev["read"] == "no_data":
        return ["讀不到資料不算故障已排除，故障碼維持不變"]
    return ["沒有新故障" if ev["ignition"] else "熄火中的讀取先不處理，等發動後再判斷"]


def notice_lines(messages: list[dict]) -> list[str]:
    lines = []
    for m in messages:
        if m["channel"] == "line":
            title = m["payload"]["messages"][0]["altText"].split("】")[1]
            lines.append("車主 LINE：" + paint(title, title[:4]))
        else:
            lines.append("電話提醒服務顧問：" + m["payload"]["text"])
    return lines or ["無"]


def request_lines(ev: dict, before: str | None, after: str | None) -> list[str]:
    """車況快照對診斷請求的影響：送出前後的請求狀態。"""
    if ev["type"] != "snapshot" or (before != "待讀取" and "odometer_km" in ev):
        return []
    if before != "待讀取":
        return ["這台車沒有待讀取的診斷請求：先在後台完成收費，再跑一次"]
    return ["診斷請求已讀到資料，等待服務顧問回覆" if after == "待回覆" else "診斷請求還在等待有效的讀取"]


def maintenance_lines(ev: dict, car: dict) -> list[str]:
    if "odometer_km" not in ev:
        return []
    driven = "沒有可比較的里程" if car["driven_km"] is None else f"已行駛 {int(car['driven_km']):,} 公里"
    lines = [f"保養提醒：{driven}，{car['status']}（里程是模擬數據）"]
    if not car["enabled"]:
        lines.append("車主已關閉提醒：要看推播，先在 LINE 預覽開啟保養提醒，再跑一次")
    return lines


def show(label: str, lines: list[str]) -> None:
    for i, line in enumerate(lines):
        print(f"  {label if i == 0 else '    '}  {line}")


def replay(name: str, url: str, pause: bool = False) -> None:
    device = scenario_device(name)

    def snapshot() -> tuple[list[dict], list[dict]]:
        return ([r for r in call(url, "/api/reports") if r["device_id"] == device["device_id"]],
                call(url, "/api/outbox")[::-1])

    def request_status() -> str | None:
        return next((q["status"] for q in call(url, "/api/diagnosis-requests") if q["device_id"] == device["device_id"]), None)

    def present(reports: list[dict]) -> set[tuple]:
        return {(r["id"], l["code"]) for r in reports for l in r["lines"] if l["status"] == "現存"}

    print(f"════ 情境 {list(SCENARIOS).index(name) + 1}：{name} ════  車輛 {device['plate']}\n")
    reports, outbox = snapshot()
    if present(reports):
        call(url, "/api/events", make_event([], device=device))
        print("準備  這台車上次的故障已修好（舊報告標「已消失」）\n")
        reports, outbox = snapshot()

    def maintenance() -> dict:
        return next(c for c in call(url, "/api/maintenance") if c["device_id"] == device["device_id"])

    base_km = BASE_KM
    if name == "保養提醒":  # 每次重播都先登記一次保養，從目前里程重新起算
        base_km = int(maintenance()["current_km"] or BASE_KM)
        call(url, f"/api/maintenance/{device['device_id']}", {"date": baseline_date(), "km": base_km})
        print(f"準備  登記保養當起點：{baseline_date()}，{base_km:,} 公里（模擬數據）\n")

    events, owner_count, report_count = scenario_events(name, base_km), 0, 0
    for i, (say, ev) in enumerate(events, 1):
        before = request_status()
        status = call(url, "/api/events", ev)["status"]
        new_reports, new_outbox = snapshot()
        seen_reports, seen_outbox = {r["id"] for r in reports}, {m["id"] for m in outbox}
        added = [r for r in new_reports if r["id"] not in seen_reports]
        # 寄件匣沒有車輛欄位：車主訊息用收件人認，給服務顧問的提醒用車牌認
        messages = [m for m in new_outbox if m["id"] not in seen_outbox and
                    (m["recipient"] == device["owner_line_id"] or device["plate"] in m["payload"].get("text", ""))]
        gone = sorted({code for _, code in present(reports) - present(new_reports)})
        state = "讀不到資料" if ev["read"] == "no_data" else "故障碼 " + ("、".join(ev["dtcs"]) or "無")
        print(f"步驟 {i}／{len(events)}  {say}")
        show("車輛", [("發動中，" if ev["ignition"] else "熄火，") + state])
        show("系統", system_lines(ev, status, added[0] if added else None, gone) + request_lines(ev, before, request_status())
             + (maintenance_lines(ev, maintenance()) if status != "duplicate" else []))
        show("通知", notice_lines(messages))
        print()
        owner_count += sum(m["channel"] == "line" for m in messages)
        report_count += len(added)
        reports, outbox = new_reports, new_outbox
        if pause and i < len(events):
            wait_enter()

    print("──── 結果 ────")
    print(f"車主收到 {owner_count} 則   技師報告 {report_count} 份")
    print(f"看點：{SCENARIOS[name]['show']}")


# ---- 選單 ----

def pad(text: str, width: int) -> str:
    """中文字佔兩格，補空白對齊。"""
    return text + " " * (width - sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text))


def read_key() -> str:
    """讀一個按鍵：'up'、'down'、'enter' 或字元本身。沒有鍵盤（非 Windows 或輸入被導向）時改讀一行。"""
    if not (msvcrt and sys.stdin.isatty()):
        return input("> ").strip() or "enter"
    key = msvcrt.getwch()
    if ord(key) in (0x00, 0xE0):  # 功能鍵分兩次讀
        return {"H": "up", "P": "down"}.get(msvcrt.getwch(), "")
    if ord(key) == 3:  # getwch 不會自己觸發 Ctrl+C
        raise KeyboardInterrupt
    return "enter" if key == "\r" else key


def wait_enter() -> None:
    print("[Enter 下一步]\n", flush=True)
    while read_key() != "enter":
        pass


def press(key: str, selected: int, keys: list[str]) -> tuple[int, bool]:
    """按鍵 → (新的選取位置, 是否執行)。上下鍵到頭會繞回，數字鍵直接執行。"""
    if key in keys:
        return keys.index(key), True
    if key in ("up", "down"):
        return (selected + (1 if key == "down" else -1)) % len(keys), False
    return selected, key == "enter"


def connected(url: str) -> bool:
    try:
        return request_api(url, "/api/reports")[0] == 200
    except OSError:
        return False


def clear_screen() -> None:
    if sys.stdout.isatty():
        print("\x1b[H\x1b[J", end="")  # 回左上角再清除；用 2J 會把每次重畫的選單都推進捲動紀錄


def menu(url: str) -> None:
    names = list(SCENARIOS)
    keys = [str(i) for i in range(1, len(names) + 1)] + ["9", "0"]
    labels = [pad(n, 20) + SCENARIOS[n]["brief"] for n in names] + ["清空資料", "離開"]
    selected = 0
    while True:
        online, run = connected(url), False
        while not run:
            clear_screen()
            print(f"VehicCare 情境展示    後端：{'已連線' if online else '連不到，請先啟動後端'}\n")
            for i, (key, label) in enumerate(zip(keys, labels)):
                if i == len(names):
                    print("  " + "-" * 40)
                row = pad(f"{'>' if i == selected else ' '} {key}  {label}", 46)
                print(f"\x1b[7m{row}\x1b[0m" if i == selected and sys.stdout.isatty() else row.rstrip())  # 反白選取列
            print("\n↑↓ 選取、Enter 執行，或直接按數字", flush=True)
            selected, run = press(read_key(), selected, keys)
        if keys[selected] == "0":
            return
        clear_screen()
        try:
            if keys[selected] == "9":
                print("確定清空所有技師報告與寄件匣？按 y 清空，其他鍵取消", flush=True)
                if read_key().lower() == "y":
                    call(url, "/api/demo/reset", {})
                    print("已清空（店家與裝置清單保留）")
                else:
                    print("已取消，資料沒有變動")
            else:
                replay(names[selected], url, pause=True)
        except ApiError as e:
            print(f"後端回報錯誤，情境中止：{e}")
        except OSError as e:  # URLError 與連線逾時都是 OSError
            print(f"連不到後端 {url}（先啟動後端）：{e}")
        print("\n[按任意鍵回選單]", flush=True)
        read_key()


def main(argv=None):
    p = argparse.ArgumentParser(description="OBD 模擬器：情境選單、重播情境，或手動送一筆 VehicCare 事件")
    p.add_argument("dtcs", nargs="*", help="手動送一筆：目前的故障碼清單")
    p.add_argument("--list", action="store_true", help="列出所有情境")
    p.add_argument("--scenario", choices=list(SCENARIOS), help="重播一個情境，不逐步暫停")
    p.add_argument("--clear", action="store_true", help="手動送一筆：發動中，沒有故障碼（不是清空資料）")
    p.add_argument("--off", action="store_true", help="手動送一筆：熄火中")
    p.add_argument("--no-data", action="store_true", help="手動送一筆：讀不到 OBD 資料")
    p.add_argument("--snapshot", action="store_true", help="手動送一筆：車況快照（用來完成診斷請求的讀取）")
    p.add_argument("--odometer", type=float, help="車況快照帶的總里程，和 --snapshot 一起用（模擬數據）")
    p.add_argument("--device", default=DEMO_DEVICE["device_id"])
    p.add_argument("--event-id", help="指定事件編號（模擬重送）")
    p.add_argument("--url", default=DEFAULT_URL)
    args = p.parse_args(argv)
    if args.clear and args.dtcs:
        p.error("--clear 是沒有故障碼，不能同時給故障碼")
    if args.odometer is not None and not args.snapshot:
        p.error("--odometer 要和 --snapshot 一起用")
    if args.list:
        for i, (name, s) in enumerate(SCENARIOS.items(), 1):
            print(f"{i}  {name}（{scenario_device(name)['plate']}）：{s['show']}")
        return
    try:
        if args.scenario:
            replay(args.scenario, args.url)
        elif args.dtcs or args.clear or args.off or args.no_data or args.snapshot or args.event_id:
            device = next((d for d in DEMO_DEVICES if d["device_id"] == args.device),
                          DEMO_DEVICE | {"device_id": args.device})  # 不在清單的裝置用來示範拒收
            ev = make_event(args.dtcs, not args.off, args.no_data, device, args.event_id,
                            None if args.odometer is None else {"odometer_km": args.odometer},
                            kind="snapshot" if args.snapshot else "dtc_change")
            status, body = request_api(args.url, "/api/events", ev)
            print(f"送出 {ev['event_id']} 故障碼 {ev['dtcs']} → {status} {body}")
        else:
            menu(args.url)
    except ApiError as e:
        sys.exit(f"後端回報錯誤：{e}")
    except OSError as e:
        sys.exit(f"連不到後端 {args.url}（先啟動後端）：{e}")
    except (KeyboardInterrupt, EOFError):
        print("\n已離開")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    if os.name == "nt":
        os.system("")  # 讓舊版 Windows 主控台認得顏色控制碼
    main()
