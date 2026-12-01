"""報告產生：車主報告（LINE 推播 API 格式）與技師報告。"""
import json
import sqlite3
from datetime import datetime

from vehiccare.triage import ADVICE, most_severe


REMINDER = "如果出現異音、抖動或其他警示燈，請靠邊停車並聯絡我們。"


def owner_title(results: list[dict]) -> str:
    """車主看到的結論；最嚴重等級是「盡快回廠」且含未知碼時加「請來電」。"""
    level = most_severe(results)
    return level + ("，請來電" if level == "盡快回廠" and any(r["unknown"] for r in results) else "")


def owner_advice(results: list[dict]) -> str:
    return "請來電，並盡快回廠檢查" if owner_title(results).endswith("請來電") else ADVICE[most_severe(results)]


LEVEL_COLORS = {"立即停車": "#C62828", "盡快回廠": "#EF6C00", "可繼續開": "#2E7D32"}


def _text(text: str, **style) -> dict:
    return {"type": "text", "text": text, "wrap": True} | style


def _call_button(label: str, phone: str, color: str) -> dict:
    return {"type": "button", "style": "primary", "color": color,
            "action": {"type": "uri", "label": label, "uri": "tel:" + phone.replace("-", "")}}


def owner_card(shop: sqlite3.Row, device: sqlite3.Row, title: str, summary: str, contents: list[dict],
               buttons: list[dict], color: str) -> dict:
    """給車主的訊息：LINE 推播 API（POST /v2/bot/message/push）的 request body，卡片式訊息（Flex Message）。

    串接 LINE 時 payload 原封不動送出。altText 固定是「【店名】標題：內容」，模擬器靠它拆標題。
    """
    bubble = {
        "type": "bubble",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": color, "contents": [
            _text(shop["name"], size="sm", color="#FFFFFF"),
            _text(title, size="xl", weight="bold", color="#FFFFFF")]},
        "body": {"type": "box", "layout": "vertical", "spacing": "md", "contents": contents},
    }
    if buttons:
        bubble["footer"] = {"type": "box", "layout": "vertical", "spacing": "sm", "contents": buttons}
    alt = f"【{shop['name']}】{title}：{summary}"
    return {"channel": "line", "recipient": device["owner_line_id"],
            "payload": {"to": device["owner_line_id"],
                        "messages": [{"type": "flex", "altText": alt, "contents": bubble}]}}


def result_buttons(shop: sqlite3.Row, results: list[dict]) -> list[dict]:
    level = most_severe(results)
    color, buttons = LEVEL_COLORS[level], []
    if level == "立即停車":
        buttons.append(_call_button(f"撥打道路救援 {shop['rescue_phone']}", shop["rescue_phone"], color))
    if owner_title(results).endswith("請來電"):
        buttons.append(_call_button(f"撥打 {shop['name']}", shop["phone"], color))
    return buttons


def result_contents(results: list[dict]) -> list[dict]:
    """給車主的建議與逐碼說明，故障通知與診斷結果共用。"""
    return [_text(owner_advice(results) + "。", weight="bold"),
            *[_text(f"{r['code']} {r['description']}", size="sm", color="#555555") for r in results]]


REMINDER_CONTENTS = [{"type": "separator"}, _text(REMINDER, size="xs", color="#888888")]


def owner_message(shop: sqlite3.Row, device: sqlite3.Row, results: list[dict]) -> dict:
    """車主報告。多個新故障碼合併成一則，等級取最嚴重的。

    shortcut: 沒有「看詳細」按鈕（要開 LIFF 頁，MVP 沒有 LIFF）；串接 LINE 時加上，卡片改成只放結論（docs/系統設計.md 第 5 節）。
    """
    return owner_card(shop, device, owner_title(results), owner_advice(results),
                      [_text(f"您的愛車（{device['plate']}）偵測到故障。", size="sm", color="#555555"),
                       *result_contents(results), *REMINDER_CONTENTS],
                      result_buttons(shop, results), LEVEL_COLORS[most_severe(results)])


def display_time(iso: str) -> str:
    """畫面顯示用：2026-11-30 08:58:23 (UTC+8)。儲存與 API 維持 ISO 8601。"""
    t = datetime.fromisoformat(iso)
    zone = t.strftime("%z")  # +0800；舊資料沒有時區時是空字串
    if zone:
        zone = f" (UTC{zone[0]}{int(zone[1:3])}{':' + zone[3:] if zone[3:] != '00' else ''})"
    return t.strftime("%Y-%m-%d %H:%M:%S") + zone


def message_text(payload: dict) -> str:
    """把 LINE 訊息裡所有文字串成一段（測試與寄件匣畫面用）。"""
    found = []

    def walk(node):
        if isinstance(node, dict):
            found.extend(v for k, v in node.items() if k in ("text", "label", "altText") and isinstance(v, str))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(payload)
    return "\n".join(found)


def advisor_reminder(shop: sqlite3.Row, device: sqlite3.Row, results: list[dict]) -> dict:
    """「立即停車」時提醒服務顧問打電話確認（LINE 沒有已讀狀態，備援靠人工）。"""
    codes = "、".join(r["code"] for r in results)
    return {"channel": "phone", "recipient": f"{shop['name']} 服務顧問",
            "payload": {"text": f"立即停車等級：請打電話給 {device['plate']} 的車主確認狀況（{codes}）。"}}


def mark_gone(conn: sqlite3.Connection, device_id: str, codes: list[str]) -> None:
    """發動中讀不到的碼，只在技師報告標「已消失」，不推播車主。"""
    marks = ",".join("?" * len(codes))
    conn.execute(f"UPDATE tech_report_lines SET status = '已消失' WHERE status = '現存' AND code IN ({marks}) "
                 "AND report_id IN (SELECT id FROM tech_reports WHERE device_id = ?)", (*codes, device_id))


def save_tech_report(conn: sqlite3.Connection, device: sqlite3.Row, event_id: str,
                     results: list[dict], rule_version: str, vehicle_data: dict) -> None:
    report_id = conn.execute(
        "INSERT INTO tech_reports (shop_id, device_id, event_id, level, rule_version, vehicle_data, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING id",
        (device["shop_id"], device["device_id"], event_id, most_severe(results), rule_version, json.dumps(vehicle_data, ensure_ascii=False),
         datetime.now().astimezone().isoformat(timespec="seconds"))).fetchone()["id"]
    for r in results:
        conn.execute(
            "INSERT INTO tech_report_lines (shop_id, report_id, code, level, description, parts, advice) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (device["shop_id"], report_id, r["code"], r["level"], r["description"],
             json.dumps(r["parts"], ensure_ascii=False), json.dumps(r["advice"], ensure_ascii=False)))


PARTS_STATUSES = ["未備料", "已叫料", "已到貨"]


def list_tech_reports(conn: sqlite3.Connection, report_id: int | None = None) -> list[dict]:
    """後台清單用：新的在前，每份帶逐碼明細。給 report_id 時只查那一份。

    shortcut: 不依維修中心篩選（MVP 只有一家店、沒有登入）；第二期做資料隔離時依登入者的 shop_id 篩選。
    """
    where = "WHERE t.id = ?" if report_id is not None else ""
    reports = [dict(r) for r in conn.execute(
        f"SELECT t.*, d.plate FROM tech_reports t JOIN devices d ON d.device_id = t.device_id {where} ORDER BY t.id DESC",
        () if report_id is None else (report_id,))]
    for rep in reports:
        rep["vehicle_data"] = json.loads(rep["vehicle_data"])
        rep["lines"] = [dict(l) | {"parts": json.loads(l["parts"]), "advice": json.loads(l["advice"])} for l in conn.execute(
            "SELECT code, level, description, parts, advice, status FROM tech_report_lines WHERE report_id = ? ORDER BY id",
            (rep["id"],))]
    return reports


def set_parts_status(conn: sqlite3.Connection, report_id: int, status: str) -> bool:
    """回傳是否找到這份報告。"""
    assert status in PARTS_STATUSES
    found = conn.execute("UPDATE tech_reports SET parts_status = ? WHERE id = ?", (status, report_id)).rowcount == 1
    conn.commit()
    return found


SEPARATOR = "、"


def parse_technicians(text: str, names: list[str]) -> str | None:
    """「技師 A、技師 C」這樣的選擇，存成名單的順序；空白或「未指派」是都沒選，有名單外的名字回 None。"""
    if text in ("", names[0]):
        return names[0]
    picked = text.split(SEPARATOR)
    if not set(picked) <= set(names[1:]):
        return None
    return SEPARATOR.join(n for n in names[1:] if n in picked)


def toggles(options: list[str], current: str, many: bool) -> list[dict]:
    """詳細頁的按鈕；第一個選項是都沒選的狀態，不做按鈕。value 是「按下之後的完整選擇」，重送也不會存錯。"""
    picked = [o for o in options[1:] if o in current.split(SEPARATOR)]
    buttons = []
    for o in options[1:]:
        after = [x for x in options[1:] if (x in picked) != (x == o)] if many else [] if o in picked else [o]
        buttons.append({"label": o, "pressed": o in picked, "value": SEPARATOR.join(after) or options[0]})
    return buttons


def set_technician(conn: sqlite3.Connection, report_id: int, technician: str) -> bool:
    """回傳是否找到這份報告。和備料狀態互不連動，只存目前的技師、不留修改紀錄。

    shortcut: 複選的技師存成一個文字欄位；試點版有員工資料表、要依技師查詢時改成關聯表。
    """
    found = conn.execute("UPDATE tech_reports SET technician = ? WHERE id = ?", (technician, report_id)).rowcount == 1
    conn.commit()
    return found
