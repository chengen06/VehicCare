"""工作票 02：事件處理三條規則，加上裝置清單與發動中讀取失敗。情境來自雛型。"""


def test_no_data_while_engine_off_is_not_cleared(mvp):
    mvp.send(["P0217"])                                   # 發動中出現 P0217
    mvp.send([], ignition=False)                          # 熄火
    mvp.send([], ignition=False, read="no_data")          # 熄火時讀不到資料
    mvp.send(["P0217"])                                   # 再發動
    [text] = mvp.owner()
    assert "立即停車" in text
    assert "排除" not in text


def test_resent_old_event_does_not_resurrect_fixed_fault(mvp):
    mvp.send(["P0128"], event_id="old")                   # 出現 P0128
    mvp.send([])                                          # 技師修好：發動中讀到空清單
    r = mvp.send(["P0128"], event_id="old")               # 裝置斷電重開，重送舊事件
    assert r.json()["status"] == "duplicate"
    assert len(mvp.owner()) == 1
    assert len(mvp.reports()) == 1


def test_lowercase_code_is_same_as_uppercase(mvp):
    mvp.send(["p0217"])
    [report] = mvp.reports()
    assert report["level"] == "立即停車"
    assert report["lines"][0]["code"] == "P0217"


def test_unknown_device_is_rejected(mvp):
    r = mvp.send(["P0217"], device_id="DEV-9999")
    assert r.status_code == 403
    assert mvp.outbox == []
    assert mvp.reports() == []


def test_read_failure_while_running_keeps_codes(mvp):
    mvp.send(["P0420"])
    mvp.send([], read="no_data")                          # 發動中讀取失敗
    mvp.send(["P0420"])                                   # 下一次讀到同樣的碼，不算新故障
    assert len(mvp.owner()) == 1


def test_event_without_code_list_keeps_codes(mvp):
    mvp.send(["P0420"])
    mvp.send(None, type="heartbeat")                      # 發動中的心跳，沒帶故障碼清單
    assert mvp.reports()[0]["lines"][0]["status"] == "現存"
    mvp.send(["P0420"])
    assert len(mvp.owner()) == 1


def test_failed_event_can_be_resent(tmp_path):
    """處理到一半出錯時要回復交易：「已處理」紀錄不能留下，否則重送會被當成重複而遺失。"""
    import pytest
    from fastapi.testclient import TestClient

    from conftest import DEVICE, FakeChannel
    from vehiccare.app import create_app
    from vehiccare.db import DEMO_DEVICE

    class FlakyChannel(FakeChannel):
        def send(self, message):
            if not self.sent and not getattr(self, "failed", False):
                self.failed = True
                raise ConnectionError("通知管道暫時故障")
            super().send(message)

    channel = FlakyChannel()
    client = TestClient(create_app(db_path=tmp_path / "t.db", channel=channel))
    event = {"event_id": "e1", "device_id": DEVICE, "vin": DEMO_DEVICE["vin"], "occurred_at": "2026-11-30T09:00:00+08:00",
             "type": "dtc_change", "dtcs": ["P0420"], "mil": True, "ignition": True, "read": "ok"}
    with pytest.raises(ConnectionError):
        client.post("/api/events", json=event)
    assert client.get("/api/reports").json() == []        # 技師報告也一起回復
    assert client.post("/api/events", json=event).json()["status"] == "accepted"
    assert len(channel.sent) == 1 and len(client.get("/api/reports").json()) == 1
