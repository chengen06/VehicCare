"""測試只從事件 API 送入事件，再看通知寄件匣（假管道）與後台資料（spec 的 Testing Decisions）。"""
import itertools
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from vehiccare.app import create_app
from vehiccare.db import DEMO_DEVICE
from vehiccare.reports import message_text

DEVICE = DEMO_DEVICE["device_id"]
OWNER = DEMO_DEVICE["owner_line_id"]


class FakeChannel:
    """只記錄、不送出的通知管道。"""

    def __init__(self):
        self.sent = []

    def send(self, message):
        self.sent.append(message)


@pytest.fixture
def mvp(tmp_path):
    fake = FakeChannel()
    client = TestClient(create_app(db_path=tmp_path / "test.db", channel=fake))
    ids = itertools.count(1)

    def send(dtcs, **fields):
        """送一筆事件；預設發動中、讀取正常，事件編號每次不同。"""
        event = {"event_id": f"t{next(ids)}", "device_id": DEVICE, "vin": DEMO_DEVICE["vin"],
                 "occurred_at": "2026-11-28T09:00:00+08:00", "type": "dtc_change",
                 "dtcs": dtcs, "mil": bool(dtcs), "ignition": True, "read": "ok"} | fields
        return client.post("/api/events", json=event)

    def owner():
        """給車主的 LINE 訊息文字（寄件匣裡也有給服務顧問的電話提醒）。"""
        return [message_text(m["payload"]) for m in fake.sent if m["channel"] == "line"]

    return SimpleNamespace(client=client, outbox=fake.sent, send=send, owner=owner,
                           reports=lambda: client.get("/api/reports").json())
