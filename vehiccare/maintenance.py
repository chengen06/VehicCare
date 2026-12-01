"""保養提醒（Q29、C-5、D-1～D-8）：里程或時間先到者，每個保養週期主動推播一次。

shortcut: 一台車只存目前的週期、不留歷史進廠紀錄；沒有月報與背景排程（每日檢查由後台按鈕代替）；試點版補上。
"""
import calendar
import math
import re
import sqlite3
from datetime import date, datetime, timedelta

from vehiccare.channels import Channel
from vehiccare.diagnosis import NEUTRAL, NotFound, now
from vehiccare.reports import _call_button, _text, owner_card

MONTHS = 6
MAX_KM = 9_999_999
CLOCK_TOLERANCE = timedelta(days=1)  # 裝置時間最多可以快這麼多，否則一筆錯誤的未來資料會擋住之後所有里程
OFFLINE_AFTER = timedelta(hours=48)  # 和離線清單同一個標準（docs/系統設計.md 第 7 節）


def today() -> date:
    return datetime.now().astimezone().date()


def add_months(start: date, months: int) -> date:
    """往後推幾個曆月；那個月沒有同一天就取最後一天（8/31 → 2/28）。"""
    year, month = divmod(start.year * 12 + start.month - 1 + months, 12)
    return date(year, month + 1, min(start.day, calendar.monthrange(year, month + 1)[1]))


def parse_km(text: str) -> int | None:
    """登記的里程：1～9999999 的整數。"""
    return int(text) if re.fullmatch(r"[1-9][0-9]{0,6}", text) else None


def parse_threshold(text: str) -> int | None:
    return int(text) if re.fullmatch(r"[1-9][0-9]{0,4}", text) else None


def parse_date(text: str) -> str | None:
    """保養日期：YYYY-MM-DD，不能晚於今天。fromisoformat 也收其他寫法，所以先比對格式。"""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return None
    try:
        return text if date.fromisoformat(text) <= today() else None
    except ValueError:
        return None


def list_cars(conn: sqlite3.Connection, device_id: str | None = None) -> list[dict]:
    """shortcut: 不依維修中心篩選（MVP 只有一家店）；做資料隔離時加上 shop_id 條件。"""
    where, args = ("WHERE m.device_id = ?", (device_id,)) if device_id is not None else ("", ())
    return [describe(dict(r)) for r in conn.execute(
        f"SELECT m.*, d.plate FROM maintenance m JOIN devices d ON d.device_id = m.device_id {where} ORDER BY d.plate", args)]


def find_car(conn: sqlite3.Connection, device_id: str) -> dict:
    found = list_cars(conn, device_id)
    if not found:
        raise NotFound
    return found[0]


def describe(car: dict) -> dict:
    """加上已行駛里程與狀態。最近一筆里程早於上次保養日時不能拿來比，已行駛是 None。"""
    driven = None
    if car["current_km"] is not None and car["last_km"] is not None and (
            car["last_date"] is None or car["current_at"][:10] >= car["last_date"]):
        driven = car["current_km"] - car["last_km"]
    abnormal = driven is not None and driven < 0
    missing = car["last_date"] is None or car["last_km"] is None
    if car["due_at"]:
        status = ["已提醒" if car["sent_at"] else "已到期但提醒關閉"]
    else:
        status = ["未到期"] if car["last_date"] or car["last_km"] is not None else []
    status += ["補資料"] * missing + ["里程異常"] * abnormal
    return car | {"enabled": bool(car["enabled"]), "driven_km": None if abnormal else driven, "status": "、".join(status)}


def update_odometer(conn: sqlite3.Connection, device_id: str, occurred_at: str, km, channel: Channel) -> None:
    """車況快照的里程。壞的里程或時間只捨棄，不影響故障處理。呼叫端已確認發動中、讀取正常。"""
    if type(km) not in (int, float) or not 0 < km <= MAX_KM or not math.isfinite(km):
        return
    try:
        measured = datetime.fromisoformat(occurred_at)
        if measured.tzinfo is None or measured > datetime.now().astimezone() + CLOCK_TOLERANCE:
            return
        local = measured.astimezone().isoformat()  # 存成本地時間，日期才能和保養日期比
    except (ValueError, OverflowError):  # 極端的時間換算時區會溢位
        return
    car = find_car(conn, device_id)
    if car["current_at"] and measured < datetime.fromisoformat(car["current_at"]):
        return  # 舊快照重送，里程不能倒退
    conn.execute("UPDATE maintenance SET current_km = ?, current_at = ? WHERE device_id = ?", (km, local, device_id))
    check(conn, device_id, channel)


def check(conn: sqlite3.Connection, device_id: str, channel: Channel) -> None:
    """到期就記下來並推播。關閉提醒時也記，所以重新開啟不會補推。"""
    car = find_car(conn, device_id)
    if car["due_at"]:
        return
    if car["driven_km"] is not None and car["driven_km"] >= car["threshold_km"]:
        reason = "里程"
    elif car["last_date"] and today() >= add_months(date.fromisoformat(car["last_date"]), MONTHS):
        reason = "時間"
    else:
        return
    conn.execute("UPDATE maintenance SET due_at = ?, due_reason = ?, sent_at = ? WHERE device_id = ?",
                 (now(), reason, now() if car["enabled"] else None, device_id))
    if car["enabled"]:
        shop = conn.execute("SELECT * FROM shops WHERE shop_id = ?", (car["shop_id"],)).fetchone()
        device = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
        channel.send(reminder_message(shop, device, car, reason))


def daily_check(conn: sqlite3.Connection, channel: Channel) -> None:
    for car in list_cars(conn):
        check(conn, car["device_id"], channel)


def register(conn: sqlite3.Connection, device_id: str, day: str, km: int | None) -> None:
    """登記保養，開始新的保養週期。當天讀得到 OBD 里程就用 OBD 值，避免和工單的數字混算。"""
    car = find_car(conn, device_id)
    source = "工單" if km is not None else None
    if car["current_at"] and car["current_at"][:10] == day:
        km, source = car["current_km"], "OBD"
    conn.execute("UPDATE maintenance SET last_date = ?, last_km = ?, last_source = ?, due_at = NULL, due_reason = NULL, "
                 "sent_at = NULL WHERE device_id = ?", (day, km, source, device_id))


def set_threshold(conn: sqlite3.Connection, device_id: str, km: int) -> None:
    """只改之後的判斷：已觸發的不重算，也不馬上推播。"""
    find_car(conn, device_id)
    conn.execute("UPDATE maintenance SET threshold_km = ? WHERE device_id = ?", (km, device_id))


def set_enabled(conn: sqlite3.Connection, device_id: str, enabled: bool, channel: Channel) -> None:
    if enabled and not find_car(conn, device_id)["enabled"]:
        check(conn, device_id, channel)  # 關閉期間已到期的先記下來（此時還是關閉，不推播），開啟後才不會補推
    find_car(conn, device_id)
    conn.execute("UPDATE maintenance SET enabled = ? WHERE device_id = ?", (enabled, device_id))


def reminder_message(shop: sqlite3.Row, device: sqlite3.Row, car: dict, reason: str) -> dict:
    """只寫保養狀態與聯絡方式，不放價格與優惠。"""
    fresh = car["current_at"] and datetime.now().astimezone() - datetime.fromisoformat(car["current_at"]) <= OFFLINE_AFTER
    estimated = reason == "時間" and (car["driven_km"] is None or not fresh)
    if reason == "里程":
        distance = f"已行駛 {int(car['driven_km']):,} 公里"
    else:
        distance = "已滿半年" + ("（依時間估計）" if estimated else "")
    contents = [_text(f"您的愛車（{device['plate']}）距上次保養{distance}，建議安排回廠保養。", weight="bold")]
    if estimated:
        contents.append(_text("車況里程沒有更新。", size="sm"))
    if car["last_date"]:
        contents.append(_text(f"上次保養：{car['last_date']}", size="sm", color="#555555"))
    contents += [{"type": "separator"},
                 _text("不想收到保養提醒，可以在聊天室下方關閉，故障通知不受影響。", size="xs", color="#888888")]
    return owner_card(shop, device, "保養提醒", f"距上次保養{distance}，建議安排回廠保養", contents,
                      [_call_button(f"撥打 {shop['name']}", shop["phone"], NEUTRAL)], NEUTRAL)
