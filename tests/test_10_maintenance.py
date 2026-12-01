"""工作票 13～14：保養提醒（Q29、C-5、D-1～D-8）。從事件 API、後台表單與車主按鈕切入。"""
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from conftest import DEVICE, OWNER
from test_05_line_format import assert_push_format
from vehiccare import maintenance, simulator
from vehiccare.app import create_app
from vehiccare.reports import message_text

BASE = 30000


def car(client, device=DEVICE):
    return next(c for c in client.get("/api/maintenance").json() if c["device_id"] == device)


def post(client, action, device=DEVICE, **form):
    return client.post(f"/maintenance/{device}/{action}", data=form, follow_redirects=False)


def days_ago(n):
    return (maintenance.today() - timedelta(days=n)).isoformat()


def register(client, km=str(BASE), day=None, device=DEVICE):
    return post(client, "register", device, date=day or days_ago(90), km=km)


def daily(client):
    assert client.post("/maintenance/daily-check", follow_redirects=False).status_code == 303


def drive(mvp, km, **fields):
    """一筆帶里程的車況快照，量測時間是現在。"""
    event = {"dtcs": [], "type": "snapshot", "odometer_km": km, "occurred_at": datetime.now().astimezone().isoformat()} | fields
    return mvp.send(event.pop("dtcs"), **event)


@pytest.fixture
def on_day(monkeypatch):
    """把「今天」固定在某一天。"""
    return lambda day: monkeypatch.setattr(maintenance, "today", lambda: date.fromisoformat(day))


# ---- 13 里程觸發 ----

@pytest.mark.parametrize("driven, sent", [(1, 0), (4999, 0), (4999.9, 0), (5000, 1), (5050, 1)])
def test_reminder_at_the_threshold(mvp, driven, sent):
    register(mvp.client)
    assert drive(mvp, BASE + driven).json() == {"status": "accepted"}
    assert len(mvp.owner()) == sent
    assert car(mvp.client)["status"] == ("已提醒" if sent else "未到期")


def test_message_content_and_format(mvp):
    register(mvp.client)
    drive(mvp, BASE + 5050)
    [m] = mvp.outbox
    text = message_text(m["payload"])
    assert m["recipient"] == OWNER
    assert_push_format(m["payload"])
    assert m["payload"]["messages"][0]["altText"].split("】")[1].startswith("保養提醒：")
    for part in ("ABC-1234", "5,050 公里", "建議安排回廠保養", days_ago(90), "關閉", "故障通知不受影響", "撥打"):
        assert part in text
    for banned in ("模擬", "元", "折", "優惠", "正常"):
        assert banned not in text
    assert mvp.reports() == []


def test_only_one_reminder_per_cycle(mvp):
    register(mvp.client)
    for km in (5050, 5300, 9000):
        drive(mvp, BASE + km)
    daily(mvp.client)
    assert len(mvp.owner()) == 1 and car(mvp.client)["due_reason"] == "里程"


def test_resent_event_does_not_remind_again(mvp):
    register(mvp.client)
    assert drive(mvp, BASE + 5050, event_id="same").json() == {"status": "accepted"}
    assert drive(mvp, BASE + 5050, event_id="same").json() == {"status": "duplicate"}
    assert len(mvp.owner()) == 1


def test_registering_starts_a_new_cycle(mvp):
    register(mvp.client)
    drive(mvp, BASE + 5050)
    register(mvp.client, str(BASE + 5050), days_ago(1))
    assert car(mvp.client)["status"] == "未到期" and car(mvp.client)["sent_at"] is None
    drive(mvp, BASE + 10049)
    assert len(mvp.owner()) == 1
    drive(mvp, BASE + 10050)
    assert len(mvp.owner()) == 2


def test_custom_threshold_only_changes_later_checks(mvp):
    register(mvp.client)
    drive(mvp, BASE + 3000)
    assert post(mvp.client, "threshold", threshold="3000").status_code == 303
    assert mvp.owner() == []  # 調整當下不推播
    drive(mvp, BASE + 3001)
    assert len(mvp.owner()) == 1
    post(mvp.client, "threshold", threshold="99999")
    assert car(mvp.client)["status"] == "已提醒"
    drive(mvp, BASE + 3002)
    assert len(mvp.owner()) == 1


# ---- 13 里程的來源與異常 ----

BAD_KM = [None, 0, -1, -0.5, "35050", True, False, [], {}, 10_000_000, 10**400, 1e300]


@pytest.mark.parametrize("km", BAD_KM, ids=[str(i) for i in range(len(BAD_KM))])
def test_bad_odometer_is_dropped_but_fault_is_notified(mvp, km):
    register(mvp.client)
    assert drive(mvp, km, dtcs=["P0420"]).status_code == 200
    assert car(mvp.client)["current_km"] is None
    assert len(mvp.owner()) == 1 and len(mvp.reports()) == 1


@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_odometer_is_dropped(mvp, raw):
    register(mvp.client)
    body = ('{"event_id": "n1", "device_id": "%s", "occurred_at": "%s", "type": "snapshot", "dtcs": ["P0420"], '
            '"ignition": true, "odometer_km": %s}' % (DEVICE, datetime.now().astimezone().isoformat(), raw))
    assert mvp.client.post("/api/events", content=body, headers={"Content-Type": "application/json"}).status_code == 200
    assert car(mvp.client)["current_km"] is None and len(mvp.owner()) == 1


@pytest.mark.parametrize("fields", [
    {"type": "dtc_change"}, {"type": "battery"}, {"type": "heartbeat"}, {"ignition": False}, {"read": "no_data"},
    {"occurred_at": "2026-11-28T09:00:00"}, {"occurred_at": "剛剛"}, {"occurred_at": ""}, {"occurred_at": "2026-11-28"},
    {"occurred_at": "0001-01-01T00:00:00+23:59"}, {"occurred_at": "9999-12-31T23:59:59-23:59"}], ids=lambda f: str(list(f.values())[0]).encode().hex()[:24])
def test_odometer_not_accepted(mvp, fields):
    register(mvp.client)
    assert drive(mvp, BASE + 6000, **fields).status_code == 200
    assert car(mvp.client)["current_km"] is None and mvp.owner() == []


@pytest.mark.parametrize("hours, accepted", [(-1, True), (23, True), (25, False)])
def test_device_clock_ahead(mvp, hours, accepted):
    register(mvp.client)
    drive(mvp, BASE + 6000, dtcs=["P0420"], occurred_at=(datetime.now().astimezone() + timedelta(hours=hours)).isoformat())
    assert (car(mvp.client)["current_km"] is not None) == accepted
    assert len(mvp.reports()) == 1  # 故障處理照常


def test_snapshot_without_codes_list_still_updates_odometer(mvp):
    register(mvp.client)
    drive(mvp, BASE + 5050, dtcs=None)
    assert len(mvp.owner()) == 1


@pytest.mark.parametrize("offset", [8, 0, -5])
def test_old_snapshot_does_not_move_odometer_back(mvp, offset):
    register(mvp.client)
    at = datetime.now(timezone(timedelta(hours=offset)))
    drive(mvp, BASE + 100, occurred_at=at.isoformat())
    drive(mvp, BASE + 50, occurred_at=(at - timedelta(seconds=1)).astimezone(timezone.utc).isoformat())
    assert car(mvp.client)["current_km"] == BASE + 100
    drive(mvp, BASE + 200, occurred_at=at.astimezone(timezone.utc).isoformat())  # 同一時間算有效
    assert car(mvp.client)["current_km"] == BASE + 200


def test_odometer_smaller_than_last_is_abnormal_and_not_used(mvp):
    register(mvp.client)
    drive(mvp, BASE - 1)
    assert car(mvp.client)["status"] == "未到期、里程異常" and car(mvp.client)["driven_km"] is None
    register(mvp.client, day=days_ago(400))
    daily(mvp.client)
    [text] = mvp.owner()  # 時間條件照常
    assert "已滿半年（依時間估計）" in text and "車況里程沒有更新" in text


def test_odometer_read_before_last_service_is_not_compared(mvp):
    drive(mvp, BASE, occurred_at=(datetime.now().astimezone() - timedelta(days=10)).isoformat())
    register(mvp.client, str(BASE + 300), days_ago(1))
    assert car(mvp.client)["status"] == "未到期" and car(mvp.client)["driven_km"] is None


def test_obd_value_of_the_same_day_wins(mvp):
    drive(mvp, 35000.5)
    register(mvp.client, "34000", days_ago(0))
    assert (car(mvp.client)["last_km"], car(mvp.client)["last_source"]) == (35000.5, "OBD")
    register(mvp.client, "34000", days_ago(1))
    assert (car(mvp.client)["last_km"], car(mvp.client)["last_source"]) == (34000, "工單")
    register(mvp.client, "", days_ago(0))
    assert car(mvp.client)["last_source"] == "OBD"


# ---- 13 時間觸發與缺資料 ----

@pytest.mark.parametrize("start, due", [("2026-06-01", "2026-12-01"), ("2026-08-31", "2027-02-28"), ("2027-08-31", "2028-02-29"),
                                        ("2026-12-31", "2027-06-30"), ("2026-07-15", "2027-01-15")])
def test_six_calendar_months(mvp, on_day, start, due):
    on_day(due)
    register(mvp.client, "", start)
    on_day((date.fromisoformat(due) - timedelta(days=1)).isoformat())
    daily(mvp.client)
    assert mvp.owner() == []
    on_day(due)
    daily(mvp.client)
    daily(mvp.client)
    [text] = mvp.owner()
    assert "已滿半年（依時間估計）" in text and car(mvp.client)["due_reason"] == "時間"


def test_time_reminder_with_fresh_odometer_is_not_an_estimate(mvp):
    register(mvp.client, day=days_ago(400))
    drive(mvp, BASE + 100)
    [text] = mvp.owner()
    assert "已滿半年" in text and "依時間估計" not in text and "沒有更新" not in text


def test_time_reminder_of_offline_car_says_data_is_old(mvp):
    drive(mvp, BASE + 100, occurred_at=(datetime.now().astimezone() - timedelta(hours=49)).isoformat())
    register(mvp.client, day=days_ago(400))
    daily(mvp.client)
    assert "車況里程沒有更新" in mvp.owner()[0]


def test_both_conditions_send_one_message(mvp):
    register(mvp.client, day=days_ago(400))
    drive(mvp, BASE + 6000)
    daily(mvp.client)
    assert len(mvp.owner()) == 1 and car(mvp.client)["due_reason"] == "里程"


def test_car_without_records_is_listed_and_never_reminded(mvp):
    assert car(mvp.client)["status"] == "補資料"
    drive(mvp, 500000)
    daily(mvp.client)
    assert mvp.owner() == [] and car(mvp.client)["status"] == "補資料"


def test_date_only_uses_time(mvp):
    register(mvp.client, "")
    drive(mvp, 500000)
    assert mvp.owner() == [] and car(mvp.client)["status"] == "未到期、補資料"


# ---- 13 開關 ----

def test_disabled_car_is_due_but_not_notified_and_not_sent_later(mvp):
    register(mvp.client)
    assert post(mvp.client, "disable").headers["location"] == "/line-preview?plate=ABC-1234"
    drive(mvp, BASE + 5050)
    assert car(mvp.client)["status"] == "已到期但提醒關閉"
    post(mvp.client, "enable")
    drive(mvp, BASE + 5300)
    daily(mvp.client)
    assert mvp.owner() == []
    register(mvp.client, str(BASE + 5300), days_ago(1))  # 下一個週期恢復
    drive(mvp, BASE + 10300)
    assert len(mvp.owner()) == 1


def test_enabling_a_car_already_past_due_does_not_send(mvp, on_day):
    on_day("2026-12-01")
    register(mvp.client, day="2026-06-02")
    post(mvp.client, "disable")
    on_day("2026-12-05")  # 關閉期間到期，但還沒跑過每日檢查
    post(mvp.client, "enable")
    daily(mvp.client)
    assert mvp.owner() == [] and car(mvp.client)["status"] == "已到期但提醒關閉"


def test_disabling_keeps_fault_notice(mvp):
    register(mvp.client)
    post(mvp.client, "disable")
    drive(mvp, BASE + 5050, dtcs=["P0217"])
    assert len(mvp.owner()) == 1 and "立即停車" in mvp.owner()[0]


def test_repeated_enable_of_enabled_car_sends_nothing(mvp):
    register(mvp.client, day=days_ago(400))
    post(mvp.client, "enable")
    assert mvp.owner() == []
    daily(mvp.client)
    assert len(mvp.owner()) == 1


# ---- 13 輸入、錯誤與其他 ----

@pytest.mark.parametrize("km", ["0", "-1", "1.5", "abc", "10000000", "007", "１２３", "1２", "²", " 5"])
def test_bad_registered_km(mvp, km):
    assert register(mvp.client, km).status_code == 422
    assert car(mvp.client)["last_date"] is None


@pytest.mark.parametrize("day", ["", "2026/01/01", "20260101", "2026-W01-1", "2026-02-30", "２０２６-01-01", "abc", "9999-12-31"])
def test_bad_registered_date(mvp, day):
    assert post(mvp.client, "register", date=day, km="1").status_code == 422
    assert car(mvp.client)["last_date"] is None


def test_today_is_allowed_and_tomorrow_is_not(mvp):
    assert register(mvp.client, day=days_ago(0)).status_code == 303
    assert register(mvp.client, day=days_ago(-1)).status_code == 422


@pytest.mark.parametrize("km, ok", [("1", True), ("9999999", True)])
def test_registered_km_limits(mvp, km, ok):
    assert register(mvp.client, km).status_code == 303


@pytest.mark.parametrize("threshold", ["", "0", "-5", "1.5", "100000", "abc", "５000"])
def test_bad_threshold(mvp, threshold):
    assert post(mvp.client, "threshold", threshold=threshold).status_code == 422
    assert car(mvp.client)["threshold_km"] == 5000


@pytest.mark.parametrize("body", [{}, {"date": None}, {"date": 20260101}, {"date": "2026-01-01", "km": -1},
                                  {"date": "2026-01-01", "km": 0}, {"date": "2026-01-01", "km": True},
                                  {"date": "2026-01-01", "km": [1]}])
def test_bad_register_api_body(mvp, body):
    assert mvp.client.post(f"/api/maintenance/{DEVICE}", json=body).status_code == 422
    assert car(mvp.client)["last_date"] is None


def test_unknown_car_or_action(mvp):
    assert mvp.client.get("/maintenance/DEV-9999").status_code == 404
    for action, form in (("register", {"date": days_ago(1)}), ("threshold", {"threshold": "1"}), ("enable", {}), ("disable", {})):
        assert post(mvp.client, action, "DEV-9999", **form).status_code == 404
    assert post(mvp.client, "hack").status_code == 404


def test_other_car_is_not_affected(mvp):
    register(mvp.client)
    register(mvp.client, device="DEV-0002")
    drive(mvp, BASE + 5050, device_id="DEV-0002")
    assert car(mvp.client)["status"] == "未到期" and car(mvp.client, "DEV-0002")["status"] == "已提醒"


def test_reset_starts_over(mvp):
    register(mvp.client)
    post(mvp.client, "disable")
    post(mvp.client, "threshold", threshold="100")
    drive(mvp, BASE + 5050)
    mvp.client.post("/api/demo/reset")
    c = car(mvp.client)
    assert (c["status"], c["enabled"], c["threshold_km"], c["current_km"]) == ("補資料", True, 5000, None)


def test_one_snapshot_can_carry_fault_request_and_maintenance(mvp):
    register(mvp.client)
    mvp.client.post("/line-preview/diagnosis", data={"device_id": DEVICE})
    for action in ("confirm", "agree", "paid"):
        mvp.client.post(f"/diagnosis/1/{action}", data={"fee": "800"})
    sent = len(mvp.owner())
    drive(mvp, BASE + 5050, dtcs=["P0420"])
    fault, reminder = mvp.owner()[sent:]
    assert "可繼續開" in fault and "保養提醒" in reminder
    assert mvp.client.get("/api/diagnosis-requests").json()[0]["status"] == "待回覆"


def test_failed_notice_rolls_back_and_can_be_redone(tmp_path):
    class Channel:
        ok, sent = False, []

        def send(self, message):
            if not self.ok:
                raise RuntimeError("送不出去")
            self.sent.append(message)
    channel = Channel()
    client = TestClient(create_app(db_path=tmp_path / "broken.db", channel=channel), raise_server_exceptions=False)
    register(client)
    event = {"event_id": "m1", "device_id": DEVICE, "occurred_at": datetime.now().astimezone().isoformat(), "type": "snapshot",
             "dtcs": [], "ignition": True, "odometer_km": BASE + 5050}
    assert client.post("/api/events", json=event).status_code == 500
    register(client, device="DEV-0002")  # 下一個 commit 不能把失敗的那筆一起存進去
    assert car(client)["due_at"] is None and car(client)["current_km"] is None
    register(client, day=days_ago(400), device="DEV-0002")
    assert client.post("/maintenance/daily-check").status_code == 500
    assert car(client, "DEV-0002")["due_at"] is None
    channel.ok = True
    assert client.post("/api/events", json=event).json() == {"status": "accepted"}
    daily(client)
    assert len(channel.sent) == 2


def test_screens(mvp):
    assert "補資料" in mvp.client.get("/maintenance").text and "模擬數據" in mvp.client.get("/maintenance").text
    register(mvp.client)
    drive(mvp, BASE + 5050)
    page = mvp.client.get(f"/maintenance/{DEVICE}").text
    assert "已提醒" in page and "5,050 公里" in page and "月報（MVP 未實作）" in page
    preview = mvp.client.get("/line-preview", params={"plate": "ABC-1234"}).text
    assert "關閉保養提醒" in preview and "里程是模擬數據" in preview
    post(mvp.client, "disable")
    assert "開啟保養提醒" in mvp.client.get("/line-preview", params={"plate": "ABC-1234"}).text


# ---- 14 情境 8 與模擬器 ----

CAR8 = "DEV-0008"


@pytest.fixture
def demo(tmp_path, monkeypatch):
    """模擬器接到真的後端（測試用資料庫）。"""
    client = TestClient(create_app(db_path=tmp_path / "demo.db"))

    def request_api(url, path, body=None):
        r = client.get(path) if body is None else client.post(path, json=body)
        return r.status_code, r.text
    monkeypatch.setattr(simulator, "request_api", request_api)
    return client


def test_scenario_8_shows_each_step(demo, capsys):
    for _ in range(3):
        simulator.replay("保養提醒", "")
        out = capsys.readouterr().out
        assert "HIJ-8901" in out and "已行駛 4,900 公里，未到期" in out
        assert "已行駛 5,050 公里，已提醒" in out and "duplicate" in out and "已行駛 5,300 公里，已提醒" in out
        assert out.count("車主 LINE：保養提醒") == 1
        assert "診斷請求" not in out and "模擬數據" in out
    assert len(demo.get("/api/outbox").json()) == 3


def test_scenario_8_after_owner_turned_it_off(demo, capsys):
    post(demo, "disable", CAR8)
    simulator.replay("保養提醒", "")
    out = capsys.readouterr().out
    assert "已到期但提醒關閉" in out and "車主收到 0 則" in out and "先在 LINE 預覽開啟保養提醒" in out


def test_other_scenarios_do_not_touch_maintenance(demo):
    for name in simulator.SCENARIOS:
        if name != "保養提醒":
            simulator.replay(name, "")
    assert {c["status"] for c in demo.get("/api/maintenance").json()} == {"補資料"}


def test_manual_odometer(demo):
    register(demo, device="DEV-0002")
    simulator.main(["--snapshot", "--odometer", "29999", "--device", "DEV-0002"])
    assert car(demo, "DEV-0002")["status"] == "未到期、里程異常"
    simulator.main(["--snapshot", "--odometer", "35000", "--device", "DEV-0002"])
    assert car(demo, "DEV-0002")["status"] == "已提醒"


@pytest.mark.parametrize("args", [["--odometer", "1"], ["P0420", "--odometer", "1"], ["--snapshot", "--odometer", "abc"]])
def test_odometer_needs_snapshot(demo, args):
    with pytest.raises(SystemExit):
        simulator.main(args)
    assert demo.get("/api/reports").json() == []


def test_menu_9_clears_and_8_is_the_scenario(demo, monkeypatch):
    def menu(*pressed):
        todo = iter(pressed)
        monkeypatch.setattr(simulator, "read_key", lambda: next(todo))
        simulator.menu("")
        assert list(todo) == []
    menu("8", "enter", "enter", "enter", " ", "0")
    assert car(demo, CAR8)["status"] == "已提醒"
    menu("9", "n", " ", "0")
    assert car(demo, CAR8)["status"] == "已提醒"
    menu("9", "y", " ", "0")
    assert car(demo, CAR8)["status"] == "補資料"
