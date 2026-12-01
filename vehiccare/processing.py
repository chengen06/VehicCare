"""事件處理：比對裝置目前的故障碼，新出現的碼做檢傷並產生報告（docs/系統設計.md 第 2、4 節）。"""
import json
import math
import sqlite3
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

from vehiccare import diagnosis, maintenance
from vehiccare.channels import Channel
from vehiccare.reports import advisor_reminder, mark_gone, owner_message, save_tech_report
from vehiccare.triage import most_severe, triage


class VehicCareEvent(BaseModel):
    """VehicCare 事件格式（docs/系統設計.md 第 2 節）。轉接層把各家裝置的資料轉成這個格式。"""
    event_id: str
    device_id: str
    vin: str | None = None
    occurred_at: str
    type: Literal["dtc_change", "snapshot", "battery", "heartbeat"]
    dtcs: list[str] | None = None  # 目前的故障碼清單；沒帶就是這筆事件沒讀故障碼，不能當成空清單
    mil: Any = None  # mil、freeze_frame、voltage 只供顯示，格式錯誤不能擋下故障通知，由 vehicle_data() 檢查
    ignition: bool  # 發動中或熄火
    read: Literal["ok", "no_data"] = "ok"  # no_data：裝置讀不到 OBD 資料
    freeze_frame: Any = None  # trigger_code（觸發碼）、coolant_c、rpm、speed_kmh、load_pct
    voltage: Any = None
    odometer_km: Any = None  # 總里程，格式錯誤只捨棄里程，由 maintenance.update_odometer() 檢查


class UnknownDevice(Exception):
    pass


def adapt(raw: dict) -> VehicCareEvent:
    """裝置轉接層（ADR 0001）。MVP 模擬器直接送標準格式，所以直通。"""
    return VehicCareEvent.model_validate(raw)


def _is_number(value) -> bool:
    if type(value) not in (int, float):  # bool 是 int 的子類別，也不算數值
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # 大到轉不成 float 的整數
        return False


def vehicle_data(ev: VehicCareEvent, added: list[str]) -> dict:
    """技師報告的相關數據：只收格式正確的欄位，其餘捨棄。只供顯示，不參與檢傷。"""
    data = {}
    frame = ev.freeze_frame if isinstance(ev.freeze_frame, dict) else {}
    trigger = frame.get("trigger_code")
    trigger = trigger.strip().upper() if isinstance(trigger, str) else None
    if trigger in added:  # 凍結資料是觸發碼出現當下的數據，不能掛到別的碼的報告
        data["trigger_code"] = trigger
        data |= {k: frame[k] for k in ("coolant_c", "rpm", "speed_kmh", "load_pct") if _is_number(frame.get(k))}
    if _is_number(ev.voltage):
        data["voltage"] = ev.voltage
    if isinstance(ev.mil, bool):
        data["mil"] = ev.mil
    try:
        datetime.fromisoformat(ev.occurred_at)
        data["measured_at"] = ev.occurred_at
    except ValueError:
        pass  # 時間格式錯誤：捨棄，畫面顯示「裝置未提供」
    return data


def handle(conn: sqlite3.Connection, ev: VehicCareEvent, rules: dict, channel: Channel) -> str:
    """處理一筆事件，回傳 accepted 或 duplicate。"""
    device = conn.execute("SELECT * FROM devices WHERE device_id = ?", (ev.device_id,)).fetchone()
    if device is None:
        raise UnknownDevice(ev.device_id)
    # 規則 1：同一個事件編號只處理一次（擋住修好後舊事件重送讓故障「復活」）
    dup = conn.execute("INSERT INTO processed_events (shop_id, device_id, event_id) VALUES (?, ?, ?) "
                       "ON CONFLICT DO NOTHING", (device["shop_id"], ev.device_id, ev.event_id)).rowcount == 0
    if dup:
        return "duplicate"
    shop = conn.execute("SELECT * FROM shops WHERE shop_id = ?", (device["shop_id"],)).fetchone()
    row = conn.execute("SELECT dtcs FROM device_state WHERE device_id = ?", (ev.device_id,)).fetchone()
    known = json.loads(row["dtcs"]) if row else []

    if ev.read == "no_data" or ev.dtcs is None or not ev.ignition:
        # 規則 2：讀不到資料（熄火或發動中讀取失敗）不算排除；沒帶清單的事件與熄火中的讀取也不處理，
        # 等發動後的讀取再判斷（熄火中累積的多個碼，發動後合併成一則通知）
        current = known
    else:
        current = list(dict.fromkeys(c.strip().upper() for c in ev.dtcs))  # 規則 3：一律轉大寫再比對
        if ev.type == "snapshot":
            diagnosis.complete_read(conn, ev.device_id, ev.occurred_at, current, rules)
    added = [c for c in current if c not in known]
    gone = [c for c in known if c not in current]  # 消失後再出現的碼，下次會被當成新的碼
    conn.execute(
        "INSERT INTO device_state (shop_id, device_id, dtcs, engine_on) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (device_id) DO UPDATE SET dtcs = excluded.dtcs, engine_on = excluded.engine_on",
        (device["shop_id"], ev.device_id, json.dumps(current), ev.ignition))
    if gone:
        mark_gone(conn, ev.device_id, gone)
    if added:
        results = triage(added, rules)
        save_tech_report(conn, device, ev.event_id, results, rules["version"], vehicle_data(ev, added))
        channel.send(owner_message(shop, device, results))
        if most_severe(results) == "立即停車":
            channel.send(advisor_reminder(shop, device, results))
    if ev.type == "snapshot" and ev.read == "ok" and ev.ignition:
        maintenance.update_odometer(conn, ev.device_id, ev.occurred_at, ev.odometer_km, channel)
    conn.commit()
    return "accepted"
