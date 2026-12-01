"""工作票 05：寄件匣裡的車主報告是 LINE 推播 API 的格式（https://developers.line.biz/en/reference/messaging-api/#send-push-message）。"""
from conftest import OWNER

REMINDER = "如果出現異音、抖動或其他警示燈，請靠邊停車並聯絡我們。"


def owner_payloads(mvp):
    return [m["payload"] for m in mvp.outbox if m["channel"] == "line"]


def assert_push_format(payload):
    """推播 API 與 Flex Message 的必要欄位。"""
    assert set(payload) == {"to", "messages"} and payload["to"] == OWNER
    assert 1 <= len(payload["messages"]) <= 5
    for msg in payload["messages"]:
        assert msg["type"] == "flex" and 0 < len(msg["altText"]) <= 1500
        assert msg["contents"]["type"] == "bubble"
        for button in msg["contents"].get("footer", {}).get("contents", []):
            assert button["action"]["type"] == "uri" and len(button["action"]["label"]) <= 20


def test_owner_reports_follow_line_push_format(mvp):
    mvp.send(["P0420"])
    mvp.send(["P0420", "P0217"])
    mvp.send(["P0420", "P0217", "P1234"])
    for payload in owner_payloads(mvp):
        assert_push_format(payload)
    ok, stop, unknown = mvp.owner()
    assert all(REMINDER in t for t in (ok, stop, unknown))
    assert "排時間回廠" in ok and "tel:" not in str(owner_payloads(mvp)[0])
    assert "道路救援" in stop and "tel:0800000000" in str(owner_payloads(mvp)[1])
    assert "請來電" in unknown


def test_advisor_phone_reminder_is_marked_as_phone_channel(mvp):
    mvp.send(["P0217"])
    [phone] = [m for m in mvp.outbox if m["channel"] == "phone"]
    assert "服務顧問" in phone["recipient"] and "ABC-1234" in phone["payload"]["text"]
