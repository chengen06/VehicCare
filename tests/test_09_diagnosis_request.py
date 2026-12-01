"""工作票 10～12：診斷請求（模擬版，Q28-14～Q28-21）。從車主按鈕、後台表單與事件 API 切入。"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from conftest import DEVICE, OWNER
from test_05_line_format import assert_push_format
from vehiccare import simulator
from vehiccare.app import create_app
from vehiccare.db import DEMO_DEVICES
from vehiccare.diagnosis import discount_until
from vehiccare.reports import message_text

PLATE = "ABC-1234"
FEE = "800"


def ask(client, device=DEVICE):
    return client.post("/line-preview/diagnosis", data={"device_id": device}, follow_redirects=False)


def act(client, action, request_id=1, **form):
    return client.post(f"/diagnosis/{request_id}/{action}", data=form, follow_redirects=False)


def requests(client):
    return client.get("/api/diagnosis-requests").json()


def current(client):
    return requests(client)[0]


# 走到某個狀態要依序做的動作
PATHS = {"待確認": [], "待車主同意": ["confirm"], "待收費": ["confirm", "agree"], "待讀取": ["confirm", "agree", "paid"],
         "已婉拒": ["decline"], "已取消": ["cancel"]}


def go_to(client, status):
    ask(client)
    for action in PATHS[status]:
        assert act(client, action, fee=FEE).status_code == 303
    assert current(client)["status"] == status


# ---- 10 請求與收費流程 ----

def test_owner_and_shop_walk_through_to_paid(mvp):
    r = ask(mvp.client)
    assert (r.status_code, r.headers["location"]) == (303, f"/line-preview?plate={PLATE}")
    assert current(mvp.client)["status"] == "待確認" and mvp.outbox == []
    assert act(mvp.client, "confirm", fee="1200").headers["location"] == "/diagnosis/1"
    assert (current(mvp.client)["status"], current(mvp.client)["fee"]) == ("待車主同意", 1200)
    [fee] = mvp.owner()
    assert "診斷費用確認" in fee and "新台幣 1,200 元" in fee and "14 天內" in fee and "全額折抵" in fee
    assert act(mvp.client, "agree").headers["location"] == f"/line-preview?plate={PLATE}"
    act(mvp.client, "paid")
    done = current(mvp.client)
    assert done["status"] == "待讀取" and all(done[k] for k in ("requested_at", "confirmed_at", "agreed_at", "paid_at"))
    assert len(mvp.outbox) == 1


ALLOWED = {"待確認": {"confirm", "decline", "cancel"}, "待車主同意": {"agree", "cancel"}, "待收費": {"paid", "cancel"}}


@pytest.mark.parametrize("status", list(PATHS))
@pytest.mark.parametrize("action", ["confirm", "decline", "agree", "cancel", "paid", "reply"])
def test_steps_cannot_be_skipped_or_repeated(mvp, status, action):
    go_to(mvp.client, status)
    before, sent = current(mvp.client), len(mvp.outbox)
    ok = action in ALLOWED.get(status, set())
    assert act(mvp.client, action, fee=FEE).status_code == (303 if ok else 409)
    if not ok:
        assert current(mvp.client) == before and len(mvp.outbox) == sent


def test_decline_tells_owner_without_fee(mvp):
    go_to(mvp.client, "已婉拒")
    [text] = mvp.owner()
    assert "診斷請求未受理" in text and "沒有收取費用" in text and "撥打" in text
    assert current(mvp.client)["closed_at"]


@pytest.mark.parametrize("status", ["待確認", "待車主同意", "待收費"])
def test_owner_can_cancel_before_paying_without_message(mvp, status):
    go_to(mvp.client, status)
    sent = len(mvp.outbox)
    act(mvp.client, "cancel")
    assert current(mvp.client)["status"] == "已取消" and len(mvp.outbox) == sent


@pytest.mark.parametrize("status", ["待確認", "待車主同意", "待收費", "待讀取"])
def test_one_open_request_per_car(mvp, status):
    go_to(mvp.client, status)
    assert ask(mvp.client).status_code == 409 and len(requests(mvp.client)) == 1


@pytest.mark.parametrize("status", ["已婉拒", "已取消"])
def test_can_ask_again_after_closed(mvp, status):
    go_to(mvp.client, status)
    assert ask(mvp.client).status_code == 303
    assert [r["status"] for r in requests(mvp.client)] == ["待確認", status]


@pytest.mark.parametrize("fee", ["", "0", "-1", "1.5", "abc", "1000000", "007", "1,200", "１２３", "1２３", "²", " 800", "800\n"])
def test_bad_fee_is_rejected(mvp, fee):
    ask(mvp.client)
    assert act(mvp.client, "confirm", fee=fee).status_code == 422
    assert current(mvp.client)["status"] == "待確認" and mvp.outbox == []


@pytest.mark.parametrize("fee", ["1", "999999"])
def test_fee_limits(mvp, fee):
    ask(mvp.client)
    assert act(mvp.client, "confirm", fee=fee).status_code == 303


def test_unknown_request_action_or_device(mvp):
    for action in ("confirm", "decline", "agree", "cancel", "paid"):
        assert act(mvp.client, action, 99, fee=FEE).status_code == 404
    ask(mvp.client)
    assert act(mvp.client, "hack").status_code == 404
    assert mvp.client.get("/diagnosis/99").status_code == 404
    assert ask(mvp.client, "DEV-9999").status_code == 404


def test_car_without_messages_can_ask_from_preview(mvp):
    assert PLATE in mvp.client.get("/line-preview").text
    page = mvp.client.get("/line-preview", params={"plate": "FGH-6789"}).text
    assert 'value="DEV-0006"' in page and "提出診斷請求" in page
    assert mvp.client.get("/line-preview", params={"plate": "ZZZ-0000"}).status_code == 404
    ask(mvp.client, "DEV-0006")
    assert current(mvp.client)["plate"] == "FGH-6789"
    assert "FGH-6789" in mvp.client.get("/diagnosis").text and "不得高於原廠標準" in mvp.client.get("/diagnosis/1").text


class Broken:
    """送訊息會失敗，修好後才收得到。"""

    def __init__(self):
        self.ok, self.sent = False, []

    def send(self, message):
        if not self.ok:
            raise RuntimeError("送不出去")
        self.sent.append(message)


@pytest.fixture
def broken(tmp_path):
    channel = Broken()
    client = TestClient(create_app(db_path=tmp_path / "broken.db", channel=channel), raise_server_exceptions=False)
    return client, channel


@pytest.mark.parametrize("action", ["confirm", "decline"])
def test_failed_notice_leaves_no_half_done_state(broken, action):
    client, channel = broken
    ask(client)
    assert act(client, action, fee=FEE).status_code == 500
    ask(client, "DEV-0002")  # 下一個 commit 不能把失敗的那筆一起存進去
    assert [r["status"] for r in requests(client)] == ["待確認", "待確認"]
    channel.ok = True
    assert act(client, action, fee=FEE).status_code == 303 and len(channel.sent) == 1


def test_reset_clears_requests(mvp):
    go_to(mvp.client, "待收費")
    mvp.client.post("/api/demo/reset")
    assert requests(mvp.client) == []
    assert ask(mvp.client).status_code == 303


@pytest.mark.parametrize("status", ["待車主同意", "已婉拒"])
def test_request_messages_follow_line_push_format(mvp, status):
    go_to(mvp.client, status)
    [m] = mvp.outbox
    assert m["recipient"] == OWNER
    assert_push_format(m["payload"])
    title, content = m["payload"]["messages"][0]["altText"].split("】")[1].split("：", 1)
    assert title in message_text(m["payload"]) and content


# ---- 11 執行與結果 ----

def paid_time(client):
    return datetime.fromisoformat(current(client)["paid_at"])


def snapshot(mvp, dtcs, **fields):
    return mvp.send(dtcs, **({"type": "snapshot", "occurred_at": paid_time(mvp.client).isoformat()} | fields))


def finish(mvp, dtcs):
    """走完整個請求，回傳只有結果的那幾則訊息。"""
    go_to(mvp.client, "待讀取")
    snapshot(mvp, dtcs)
    sent = len(mvp.outbox)
    assert act(mvp.client, "reply").status_code == 303
    return mvp.outbox[sent:]


def test_snapshot_after_paid_completes_the_read(mvp):
    go_to(mvp.client, "待讀取")
    sent = len(mvp.outbox)
    assert snapshot(mvp, []).json() == {"status": "accepted"}
    q = current(mvp.client)
    assert q["status"] == "待回覆" and q["results"] == [] and q["read_at"] and q["rule_version"]
    assert q["measured_at"] == q["paid_at"] and len(mvp.outbox) == sent  # 要等服務顧問送出


@pytest.mark.parametrize("status", ["待確認", "待車主同意", "待收費", "已婉拒", "已取消"])
def test_snapshot_before_paid_does_not_complete(mvp, status):
    go_to(mvp.client, status)
    mvp.send([], type="snapshot", occurred_at=datetime.now().astimezone().isoformat())
    assert current(mvp.client)["status"] == status


NOT_READ = {
    "熄火": {"ignition": False}, "讀不到資料": {"read": "no_data"}, "沒帶清單": {"dtcs": None},
    "故障事件": {"type": "dtc_change"}, "電瓶": {"type": "battery"}, "心跳": {"type": "heartbeat"},
    "舊事件": {"occurred_at": "2026-11-28T09:00:00+08:00"}, "缺時區": {"occurred_at": "2099-01-01T00:00:00"},
    "只有日期": {"occurred_at": "2099-01-01"}, "格式錯誤": {"occurred_at": "剛剛"}, "空字串": {"occurred_at": ""},
    "極端時區": {"occurred_at": "0001-01-01T00:00:00+23:59"},
}


@pytest.mark.parametrize("fields", NOT_READ.values(), ids=NOT_READ)
def test_not_a_valid_read_stays_waiting(mvp, fields):
    go_to(mvp.client, "待讀取")
    event = {"dtcs": ["P0420"]} | fields
    sent = len(mvp.owner())
    assert snapshot(mvp, event.pop("dtcs"), **event).status_code == 200
    assert current(mvp.client)["status"] == "待讀取"
    # 故障處理照常：發動中讀到清單的，不管類型與時間，都要通知
    handled = fields.get("ignition", True) and fields.get("read") != "no_data" and "dtcs" not in fields
    assert len(mvp.owner()) - sent == (1 if handled else 0)
    snapshot(mvp, ["P0420"])
    assert current(mvp.client)["status"] == "待回覆"  # 之後有效的讀取仍然算


def test_duplicate_event_does_not_complete(mvp):
    mvp.send([], type="snapshot", event_id="same", occurred_at="2099-01-01T00:00:00+08:00")
    go_to(mvp.client, "待讀取")
    assert snapshot(mvp, [], event_id="same", occurred_at="2099-01-01T00:00:00+08:00").json() == {"status": "duplicate"}
    assert current(mvp.client)["status"] == "待讀取"


@pytest.mark.parametrize("offset", [8, 0, -5])
def test_time_is_compared_across_time_zones(mvp, offset):
    go_to(mvp.client, "待讀取")
    paid = paid_time(mvp.client).astimezone(timezone(timedelta(hours=offset)))
    snapshot(mvp, [], occurred_at=(paid - timedelta(seconds=1)).isoformat())
    assert current(mvp.client)["status"] == "待讀取"
    snapshot(mvp, [], occurred_at=paid.isoformat())
    assert current(mvp.client)["status"] == "待回覆"


def test_other_car_and_second_snapshot_do_not_change_result(mvp):
    go_to(mvp.client, "待讀取")
    snapshot(mvp, ["P0420"], device_id="DEV-0002")
    assert current(mvp.client)["status"] == "待讀取"
    snapshot(mvp, [])
    snapshot(mvp, ["P0217"])
    assert current(mvp.client)["results"] == []


def test_new_code_is_notified_at_once(mvp):
    go_to(mvp.client, "待讀取")
    sent = len(mvp.owner())
    snapshot(mvp, [" p0217 "])
    assert len(mvp.reports()) == 1 and "立即停車" in mvp.owner()[sent]
    assert current(mvp.client)["status"] == "待回覆"
    assert [r["code"] for r in current(mvp.client)["results"]] == ["P0217"]


def test_known_code_gets_result_without_second_report(mvp):
    mvp.send(["P0420"])
    [result] = finish(mvp, ["P0420"])
    assert len(mvp.reports()) == 1
    assert "P0420" in message_text(result["payload"])


def test_result_uses_the_most_severe_level_of_all_codes(mvp):
    mvp.send(["P0420"])
    result, phone = finish(mvp, ["P0420", "P0217"])
    text = message_text(result["payload"])
    assert "診斷結果" in text and "立即停車" in text and "P0420" in text and "P0217" in text
    assert "道路救援" in text and "如果出現異音" in text and "全額折抵" in text
    assert phone["channel"] == "phone" and PLATE in phone["payload"]["text"]
    assert "檢查" not in text.replace("回廠檢查", "")  # 檢修建議只給技師看


def test_result_with_unknown_code_asks_to_call(mvp):
    [result] = finish(mvp, ["P1234"])
    text = message_text(result["payload"])
    assert "請來電" in text and "撥打 VehicCare 示範維修中心" in text


def test_result_without_codes_does_not_say_the_car_is_fine(mvp):
    [result] = finish(mvp, [])
    text = message_text(result["payload"])
    assert "這次沒有讀到故障碼，不代表車輛沒有問題；有異常請聯絡我們" in text
    assert "正常" not in text and "#2E7D32" not in str(result["payload"])


@pytest.mark.parametrize("dtcs", [[], ["P0420"], ["P0217", "P1234"]])
def test_result_follows_line_push_format(mvp, dtcs):
    result = finish(mvp, dtcs)[0]
    assert result["recipient"] == OWNER
    assert_push_format(result["payload"])
    assert result["payload"]["messages"][0]["altText"].split("】")[1].startswith("診斷結果：")


def test_discount_deadline_is_14_days_after_reply(mvp):
    [result] = finish(mvp, [])
    q = current(mvp.client)
    expected = (datetime.fromisoformat(q["replied_at"]).date() + timedelta(days=14)).isoformat()
    assert q["discount_until"] == expected and expected in message_text(result["payload"])
    page = mvp.client.get("/diagnosis/1").text
    assert expected in page and "沒有判斷回廠" in page


def test_discount_deadline_crosses_month():
    assert discount_until("2026-12-01T23:59:59+08:00") == "2026-12-15"
    assert discount_until("2026-12-25T00:00:00+08:00") == "2027-01-08"


def test_result_is_sent_once_then_owner_can_ask_again(mvp):
    finish(mvp, ["P0420"])
    sent = len(mvp.outbox)
    for action in ("confirm", "decline", "agree", "cancel", "paid", "reply"):
        assert act(mvp.client, action, fee=FEE).status_code == 409
    assert len(mvp.outbox) == sent
    assert ask(mvp.client).status_code == 303


def test_waiting_for_reply_blocks_other_steps(mvp):
    go_to(mvp.client, "待讀取")
    assert "等待下次發動" in mvp.client.get("/diagnosis/1").text
    snapshot(mvp, ["P0420"])
    assert "P0420" in mvp.client.get("/diagnosis/1").text
    for action in ("confirm", "decline", "agree", "cancel", "paid"):
        assert act(mvp.client, action, fee=FEE).status_code == 409
    assert ask(mvp.client).status_code == 409


def ready_to_read(client, channel):
    channel.ok = True
    go_to(client, "待讀取")
    return {"event_id": "r1", "device_id": DEVICE, "occurred_at": current(client)["paid_at"], "type": "snapshot",
            "dtcs": ["P0420"], "ignition": True}


def test_failed_event_rolls_back_the_read_and_can_be_resent(broken):
    client, channel = broken
    event = ready_to_read(client, channel)
    channel.ok = False  # 故障通知送不出去
    assert client.post("/api/events", json=event).status_code == 500
    ask(client, "DEV-0002")
    assert requests(client)[1]["status"] == "待讀取"
    channel.ok = True
    assert client.post("/api/events", json=event).json() == {"status": "accepted"}
    assert requests(client)[1]["status"] == "待回覆"


def test_failed_result_can_be_resent(broken):
    client, channel = broken
    client.post("/api/events", json=ready_to_read(client, channel))
    channel.ok = False
    assert act(client, "reply").status_code == 500
    assert current(client)["status"] == "待回覆" and current(client)["replied_at"] is None
    channel.ok, sent = True, len(channel.sent)
    assert act(client, "reply").status_code == 303 and len(channel.sent) == sent + 1


# ---- 12 情境 7 與模擬器 ----

CAR7 = {"device_id": "DEV-0007", "plate": "GHI-7890"}


@pytest.fixture
def demo(tmp_path, monkeypatch):
    """模擬器接到真的後端（測試用資料庫）。"""
    client = TestClient(create_app(db_path=tmp_path / "demo.db"))

    def request_api(url, path, body=None):
        r = client.get(path) if body is None else client.post(path, json=body)
        return r.status_code, r.text
    monkeypatch.setattr(simulator, "request_api", request_api)
    return client


def pay(client):
    ask(client, CAR7["device_id"])
    for action in ("confirm", "agree", "paid"):
        assert act(client, action, fee=FEE).status_code == 303


def test_scenario_7_completes_the_read(demo, capsys):
    assert simulator.scenario_device("診斷請求") == next(d for d in DEMO_DEVICES if d["plate"] == CAR7["plate"])
    pay(demo)
    simulator.replay("診斷請求", "")
    assert "診斷請求已讀到資料，等待服務顧問回覆" in capsys.readouterr().out
    assert current(demo)["status"] == "待回覆" and current(demo)["results"] == []


def test_scenario_7_before_paid_tells_what_to_do(demo, capsys):
    simulator.replay("診斷請求", "")
    assert "先在後台完成收費" in capsys.readouterr().out
    pay(demo)
    simulator.replay("診斷請求", "")
    assert current(demo)["status"] == "待回覆"


def test_manual_snapshot_with_codes(demo):
    pay(demo)
    simulator.main(["P0420", "--snapshot", "--device", CAR7["device_id"]])
    assert [r["code"] for r in current(demo)["results"]] == ["P0420"]


def test_manual_snapshot_without_codes_is_sent(demo, monkeypatch):
    monkeypatch.setattr(simulator, "menu", lambda url: pytest.fail("不該進選單"))
    pay(demo)
    simulator.main(["--snapshot", "--device", CAR7["device_id"]])
    assert current(demo)["status"] == "待回覆"


def test_terminal_colors_do_not_crash_on_request_messages(monkeypatch):
    monkeypatch.setattr(simulator.sys.stdout, "isatty", lambda: True, raising=False)
    assert simulator.paint("診斷費用確認", "診斷費用") == "診斷費用確認"
    assert "\x1b[31;1m" in simulator.paint("立即停車", "立即停車")
