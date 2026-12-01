"""診斷請求（模擬版，Q28-14～Q28-21）：車主提出 → 維修中心確認費用 → 車主同意 → 收費 → 讀取 → 送出結果。

shortcut: 沒有真的收費、沒有要求裝置讀取、沒有折抵，也不驗證按按鈕的是車主還是服務顧問；試點版做登入與 LIFF 時補上。
"""
import json
import re
import sqlite3
from datetime import datetime, timedelta

from vehiccare.channels import Channel
from vehiccare.reports import (LEVEL_COLORS, REMINDER_CONTENTS, _call_button, _text, advisor_reminder, display_time, owner_advice,
                               owner_card, owner_title, result_buttons, result_contents)
from vehiccare.triage import most_severe, triage

# 動作 → 可以執行的狀態、執行後的狀態、要記的時間欄位
STEPS = {
    "confirm": (("待確認",), "待車主同意", "confirmed_at"),
    "decline": (("待確認",), "已婉拒", "closed_at"),
    "agree": (("待車主同意",), "待收費", "agreed_at"),
    "cancel": (("待確認", "待車主同意", "待收費"), "已取消", "closed_at"),
    "paid": (("待收費",), "待讀取", "paid_at"),
    "reply": (("待回覆",), "已完成", "replied_at"),
}
OWNER_ACTIONS = {"agree", "cancel"}  # 車主在 LINE 預覽頁按的，其他都在後台
DISCOUNT_DAYS = 14
NEUTRAL = "#546E7A"  # 不代表任何檢傷等級的卡片顏色


class NotFound(Exception):
    pass


class Conflict(Exception):
    """目前的狀態不能做這個動作（跳步、重複送出、已有未結束的請求）。"""


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_fee(text: str) -> int | None:
    """診斷費：1～999999 的整數；上限只防輸入錯誤，不代表行情或法定上限。"""
    return int(text) if re.fullmatch(r"[1-9][0-9]{0,5}", text) else None  # 不用 isdigit()：會收全形數字與 ²


def discount_until(replied_at: str) -> str:
    """折抵期限：送出結果日加 14 天，當天仍有效。只顯示，不判斷回廠、不做折抵。"""
    return (datetime.fromisoformat(replied_at).date() + timedelta(days=DISCOUNT_DAYS)).isoformat()


def list_requests(conn: sqlite3.Connection, request_id: int | None = None) -> list[dict]:
    """新的在前。shortcut: 不依維修中心篩選（MVP 只有一家店）；做資料隔離時加上 shop_id 條件。"""
    where, args = ("WHERE q.id = ?", (request_id,)) if request_id is not None else ("", ())
    return [dict(r) | {"results": json.loads(r["results"]) if r["results"] else None,
                       "discount_until": discount_until(r["replied_at"]) if r["replied_at"] else None}
            for r in conn.execute(
        f"SELECT q.*, d.plate FROM diagnosis_requests q JOIN devices d ON d.device_id = q.device_id {where} "
        "ORDER BY q.id DESC", args)]


def find_request(conn: sqlite3.Connection, request_id: int) -> dict:
    found = list_requests(conn, request_id)
    if not found:
        raise NotFound
    return found[0]


def create(conn: sqlite3.Connection, device_id: str) -> str:
    """車主提出請求，回傳車牌。"""
    device = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
    if device is None:
        raise NotFound
    try:
        conn.execute("INSERT INTO diagnosis_requests (shop_id, device_id, status, requested_at) "
                     "VALUES (?, ?, '待確認', ?)", (device["shop_id"], device_id, now()))
    except sqlite3.IntegrityError:  # 唯一索引：一台車同時只有一筆未結束的請求
        raise Conflict
    return device["plate"]


def complete_read(conn: sqlite3.Connection, device_id: str, occurred_at: str, codes: list[str], rules: dict) -> None:
    """收費後的第一筆有效快照就是這次的診斷資料。呼叫端已確認是發動中、讀取正常、有帶清單的快照。

    shortcut: 只擋時間早於收費的舊資料；裝置時鐘快於實際時間的舊資料擋不住，待樣品機確認（docs/系統設計.md 第 11 節）。
    """
    request = conn.execute("SELECT id, paid_at FROM diagnosis_requests WHERE device_id = ? AND status = '待讀取'",
                           (device_id,)).fetchone()
    if request is None:
        return
    try:
        measured = datetime.fromisoformat(occurred_at)
    except ValueError:
        return
    if measured.tzinfo is None or measured < datetime.fromisoformat(request["paid_at"]):
        return
    # 存讀取當下的檢傷結果（包含既有的碼），之後改規則不影響；備料與檢修建議只給技師看，不存
    results = [{k: r[k] for k in ("code", "level", "description", "unknown")} for r in triage(codes, rules)]
    conn.execute("UPDATE diagnosis_requests SET status = '待回覆', read_at = ?, measured_at = ?, results = ?, rule_version = ? "
                 "WHERE id = ?", (now(), occurred_at, json.dumps(results, ensure_ascii=False), rules["version"], request["id"]))


def act(conn: sqlite3.Connection, request_id: int, action: str, channel: Channel, fee: int | None = None) -> dict:
    """執行一個動作並送出對應的訊息，回傳更新後的請求。commit 由呼叫端負責，失敗時整筆回復。"""
    allowed, status, time_column = STEPS[action]
    find_request(conn, request_id)
    marks = ",".join("?" * len(allowed))
    moved = conn.execute(
        f"UPDATE diagnosis_requests SET status = ?, {time_column} = ?, fee = COALESCE(?, fee) "
        f"WHERE id = ? AND status IN ({marks})", (status, now(), fee, request_id, *allowed)).rowcount
    if not moved:
        raise Conflict
    request = find_request(conn, request_id)
    shop = conn.execute("SELECT * FROM shops WHERE shop_id = ?", (request["shop_id"],)).fetchone()
    device = conn.execute("SELECT * FROM devices WHERE device_id = ?", (request["device_id"],)).fetchone()
    if action == "confirm":
        channel.send(fee_message(shop, device, fee))
    elif action == "decline":
        channel.send(decline_message(shop, device))
    elif action == "reply":
        channel.send(result_message(shop, device, request))
        if request["results"] and most_severe(request["results"]) == "立即停車":
            channel.send(advisor_reminder(shop, device, request["results"]))
    return request


def fee_message(shop: sqlite3.Row, device: sqlite3.Row, fee: int) -> dict:
    amount = f"診斷費為新台幣 {fee:,} 元"
    return owner_card(shop, device, "診斷費用確認", amount, [
        _text(f"您的愛車（{device['plate']}）的診斷請求，{amount}。", weight="bold"),
        _text("同意後才會收費，收費前可以取消。", size="sm"),
        _text(f"診斷結果送出後 {DISCOUNT_DAYS} 天內回廠維修，可全額折抵。", size="sm", color="#555555")], [], NEUTRAL)


def decline_message(shop: sqlite3.Row, device: sqlite3.Row) -> dict:
    text = "這次無法受理您的診斷請求，沒有收取費用。有異常請聯絡我們。"
    return owner_card(shop, device, "診斷請求未受理", text, [_text(text)],
                [_call_button(f"撥打 {shop['name']}", shop["phone"], NEUTRAL)], NEUTRAL)


def result_message(shop: sqlite3.Row, device: sqlite3.Row, request: dict) -> dict:
    results = request["results"]
    intro = _text(f"您的愛車（{device['plate']}）在 {display_time(request['measured_at'])} 的診斷結果。", size="sm", color="#555555")
    discount = _text(f"{request['discount_until']} 前（含當日）回廠維修，診斷費可全額折抵。", size="sm", color="#555555")
    if not results:  # 沒有碼不代表車子沒問題：不標等級、不用綠色
        text = "這次沒有讀到故障碼，不代表車輛沒有問題；有異常請聯絡我們。"
        return owner_card(shop, device, "診斷結果", text, [intro, _text(text, weight="bold"), discount], [], NEUTRAL)
    title = owner_title(results)
    return owner_card(shop, device, "診斷結果", f"{title}，{owner_advice(results)}",
                      [intro, _text(title, size="xl", weight="bold"), *result_contents(results), discount, *REMINDER_CONTENTS],
                      result_buttons(shop, results), LEVEL_COLORS[most_severe(results)])
