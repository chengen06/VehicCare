"""通知管道：一個介面，換 LINE、簡訊、電話時不動其他元件（docs/系統設計.md 第 5 節）。

訊息格式：{"channel": 管道, "recipient": 收件人, "payload": 該管道 API 要的內容}。
"""
import json
import sqlite3
from datetime import datetime
from typing import Protocol


class Channel(Protocol):
    def send(self, message: dict) -> None: ...


class OutboxChannel:
    """寄件匣：存進資料庫、不真的送出（MVP 不串接 LINE）。"""

    def __init__(self, conn: sqlite3.Connection, shop_id: str):
        self.conn, self.shop_id = conn, shop_id

    def send(self, message: dict) -> None:
        self.conn.execute(
            "INSERT INTO outbox (shop_id, channel, recipient, payload, created_at) VALUES (?, ?, ?, ?, ?)",
            (self.shop_id, message["channel"], message["recipient"],
             json.dumps(message["payload"], ensure_ascii=False), datetime.now().astimezone().isoformat(timespec="seconds")))


def list_outbox(conn: sqlite3.Connection, channel: str | None = None) -> list[dict]:
    """寄件匣，新的在前；給 channel 時只列那個管道。

    shortcut: 不依維修中心篩選（MVP 只有一家店）；第二期做資料隔離時加上 shop_id 條件。
    """
    where, args = ("WHERE channel = ?", (channel,)) if channel else ("", ())
    return [dict(r) | {"payload": json.loads(r["payload"])}
            for r in conn.execute(f"SELECT * FROM outbox {where} ORDER BY id DESC", args)]
