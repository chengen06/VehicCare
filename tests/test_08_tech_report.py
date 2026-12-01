"""工作票 07～09：技師報告的檢修建議、相關數據、技師指派。從事件 API 與後台表單切入。"""
import json
import re

import pytest
from fastapi.testclient import TestClient

from vehiccare import triage
from vehiccare.app import create_app
from vehiccare.db import DEMO_DEVICE

RULES = json.loads(triage.RULES_PATH.read_text(encoding="utf-8"))


# ---- 07 檢修建議 ----

def use_rules(monkeypatch, tmp_path, rules):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("vehiccare.app.load_rules", lambda: triage.load_rules(path))


def test_every_code_has_repair_advice_including_unknown(mvp):
    codes = list(RULES["codes"])
    mvp.send(codes + ["P1234"])
    [report] = mvp.reports()
    for line in report["lines"][:-1]:
        assert line["advice"] == RULES["codes"][line["code"]]["advice"]
    assert report["lines"][-1]["advice"] == ["記錄故障碼", "查原廠維修資料", "由技師判斷檢查項目"]
    page = mvp.client.get(f"/reports/{report['id']}").text
    assert "檢查冷卻風扇作動" in page and "未經技師審核" in page
    assert "檢查冷卻風扇作動" not in mvp.owner()[0]        # 檢修建議只給技師看


@pytest.mark.parametrize("advice", [None, [], "檢查冷卻液", [""], ["  "], [1]])
def test_rules_without_usable_advice_stop_startup(monkeypatch, tmp_path, advice):
    rules = json.loads(json.dumps(RULES))
    rules["codes"]["P0420"]["advice"] = advice
    if advice is None:
        del rules["codes"]["P0420"]["advice"]
    use_rules(monkeypatch, tmp_path, rules)
    with pytest.raises(ValueError, match="P0420"):
        create_app(db_path=tmp_path / "t.db")


def test_old_report_keeps_advice_and_version_after_rules_change(monkeypatch, tmp_path):
    event = {"event_id": "e1", "device_id": DEMO_DEVICE["device_id"], "occurred_at": "2026-12-01T09:00:00+08:00",
             "type": "dtc_change", "dtcs": ["P0420"], "ignition": True}
    TestClient(create_app(db_path=tmp_path / "t.db")).post("/api/events", json=event)
    rules = json.loads(json.dumps(RULES))
    rules["version"], rules["codes"]["P0420"]["advice"] = "demo-new", ["新的建議"]
    use_rules(monkeypatch, tmp_path, rules)
    client = TestClient(create_app(db_path=tmp_path / "t.db"))
    client.post("/api/events", json=event | {"event_id": "e2", "dtcs": []})
    client.post("/api/events", json=event | {"event_id": "e3"})
    new, old = client.get("/api/reports").json()
    assert (old["rule_version"], old["lines"][0]["advice"]) == (RULES["version"], RULES["codes"]["P0420"]["advice"])
    assert (new["rule_version"], new["lines"][0]["advice"]) == ("demo-new", ["新的建議"])


# ---- 08 相關數據 ----

FREEZE = {"trigger_code": "P0217", "coolant_c": 118, "rpm": 2400, "speed_kmh": 60, "load_pct": 72.5}


def data(mvp):
    return mvp.reports()[0]["vehicle_data"]


def page(mvp):
    r = mvp.client.get(f"/reports/{mvp.reports()[0]['id']}")
    assert r.status_code == 200
    return r.text


def test_vehicle_data_is_shown_when_sent(mvp):
    mvp.send(["P0217"], freeze_frame=FREEZE, voltage=13.9, mil=True)
    assert data(mvp) == FREEZE | {"voltage": 13.9, "mil": True, "measured_at": "2026-11-28T09:00:00+08:00"}
    html = page(mvp)
    for text in ("118", "2400", "72.5", "13.9", "模擬值", "2026-11-28 09:00:00 (UTC+8)"):
        assert text in html


def test_report_works_without_vehicle_data(mvp):
    event = {"event_id": "e", "device_id": DEMO_DEVICE["device_id"], "occurred_at": "2026-11-28T09:00:00+08:00",
             "type": "dtc_change", "dtcs": ["P0420"], "ignition": True}
    assert mvp.client.post("/api/events", json=event).status_code == 200
    assert data(mvp) == {"measured_at": event["occurred_at"]}  # 沒帶故障燈不能當成「沒亮」
    assert page(mvp).count("裝置未提供") == 7


def test_zero_and_false_are_data_not_missing(mvp):
    mvp.send(["P0217"], freeze_frame=FREEZE | {"speed_kmh": 0}, voltage=0, mil=False)
    assert (data(mvp)["speed_kmh"], data(mvp)["voltage"], data(mvp)["mil"]) == (0, 0, False)
    assert "裝置未提供" not in page(mvp)


@pytest.mark.parametrize("codes, trigger, attached", [
    (["P0217"], " p0217 ", True),                          # 觸發碼轉大寫再比對
    (["P0217"], "P0420", False),                           # 不屬於這次的新故障碼
])
def test_freeze_frame_only_follows_its_new_code(mvp, codes, trigger, attached):
    mvp.send(codes, freeze_frame=FREEZE | {"trigger_code": trigger}, voltage=13.9)
    assert ("coolant_c" in data(mvp)) is attached
    assert data(mvp)["voltage"] == 13.9
    assert data(mvp).get("trigger_code") == ("P0217" if attached else None)


def test_freeze_frame_of_known_code_is_not_attached_to_next_report(mvp):
    mvp.send(["P0217"], freeze_frame=FREEZE)
    mvp.send(["P0217", "P0420"], freeze_frame=FREEZE)
    assert "coolant_c" not in data(mvp)


def test_engine_off_freeze_frame_is_not_attached_later(mvp):
    mvp.send(["P0217"], ignition=False, freeze_frame=FREEZE, voltage=12.4)
    mvp.send(["P0217"])
    assert not {"coolant_c", "voltage", "trigger_code"} & data(mvp).keys()


BAD_NUMBERS = ['"高"', '"118"', "true", "null", "[]", "{}", "NaN", "Infinity", "-Infinity", "1e999", "1" + "0" * 400]


@pytest.mark.parametrize("field", ["coolant_c", "rpm", "speed_kmh", "load_pct", "voltage"])
@pytest.mark.parametrize("bad", BAD_NUMBERS)
def test_bad_number_drops_only_itself(mvp, field, bad):
    freeze, voltage = {k: json.dumps(v) for k, v in FREEZE.items()}, "13.9"
    if field == "voltage":
        voltage = bad
    else:
        freeze[field] = bad
    frame = ",".join(f'"{k}":{v}' for k, v in freeze.items())
    body = (f'{{"event_id":"b","device_id":"{DEMO_DEVICE["device_id"]}","occurred_at":"2026-11-28T09:00:00+08:00",'
            f'"type":"dtc_change","dtcs":["P0217"],"ignition":true,"mil":true,"voltage":{voltage},"freeze_frame":{{{frame}}}}}')
    r = mvp.client.post("/api/events", content=body, headers={"Content-Type": "application/json"})
    assert r.status_code == 200 and len(mvp.owner()) == 1
    expected = FREEZE | {"voltage": 13.9, "mil": True, "measured_at": "2026-11-28T09:00:00+08:00"}
    del expected[field]
    assert data(mvp) == expected
    page(mvp)


@pytest.mark.parametrize("frame", ["壞資料", 1, [], {}, {"coolant_c": 118}, FREEZE | {"trigger_code": None},
                                   FREEZE | {"trigger_code": ["P0217"]}])
def test_bad_freeze_frame_never_blocks_the_notice(mvp, frame):
    assert mvp.send(["P0217"], freeze_frame=frame).status_code == 200
    assert len(mvp.owner()) == 1 and not FREEZE.keys() & data(mvp).keys()


@pytest.mark.parametrize("fields, missing", [({"mil": "壞"}, "mil"), ({"mil": []}, "mil"),
                                             ({"occurred_at": "昨天"}, "measured_at")])
def test_bad_lamp_or_time_never_blocks_the_notice(mvp, fields, missing):
    assert mvp.send(["P0217"], **fields).status_code == 200
    assert len(mvp.owner()) == 1 and missing not in data(mvp)
    page(mvp)


def test_vehicle_data_does_not_change_triage(mvp):
    mvp.send(["P0420"], freeze_frame=FREEZE | {"trigger_code": "P0420", "coolant_c": 150}, voltage=5)
    assert mvp.reports()[0]["level"] == "可繼續開"
    assert "150" not in mvp.owner()[0]


# ---- 09 技師指派 ----

def assign(mvp, report_id, technician):
    return mvp.client.post(f"/reports/{report_id}/technician", data={"technician": technician}, follow_redirects=False)


def test_technician_can_be_assigned_changed_and_unassigned(mvp):
    mvp.send(["P0420"])
    [report] = mvp.reports()
    assert report["technician"] == "未指派"
    for name in ("技師 A", "技師 B", "技師 C", "未指派"):
        assert assign(mvp, report["id"], name).status_code == 303
        assert mvp.reports()[0]["technician"] == name
        assert pressed(page(mvp)) == ([] if name == "未指派" else [name])
        assert name in mvp.client.get("/").text


def pressed(html):
    """詳細頁按下的按鈕（技師與備料）。"""
    return re.findall(r'data-v="([^"]+)" aria-pressed="true"', html)


@pytest.mark.parametrize("sent, saved", [
    ("技師 A、技師 C", "技師 A、技師 C"),
    ("技師 C、技師 A", "技師 A、技師 C"),                    # 存成名單的順序
    ("技師 B、技師 B", "技師 B"),                           # 重複只留一個
    ("技師 A、技師 B、技師 C", "技師 A、技師 B、技師 C"),
    ("", "未指派"),                                        # 都沒選
])
def test_several_technicians_can_be_assigned(mvp, sent, saved):
    mvp.send(["P0420"])
    assign(mvp, 1, "技師 B")
    for _ in range(2):                                     # 重送同一個選擇，結果不變
        assert assign(mvp, 1, sent).status_code == 303
        assert mvp.reports()[0]["technician"] == saved
    assert pressed(page(mvp)) == ([] if saved == "未指派" else saved.split("、"))
    assert saved in mvp.client.get("/").text


def button_value(html, label):
    return re.search(rf'name="(?:technician|status)" value="([^"]*)" data-v="{label}"', html).group(1)


def test_buttons_carry_the_choice_after_pressing(mvp):
    """按鈕送出「按下之後的完整選擇」：沒選就加上、再按一次取消；備料只能選一個。"""
    mvp.send(["P0420"])
    for label, saved in (("技師 C", "技師 C"), ("技師 A", "技師 A、技師 C"), ("技師 C", "技師 A"), ("技師 A", "未指派")):
        assign(mvp, 1, button_value(page(mvp), label))
        assert mvp.reports()[0]["technician"] == saved
    for label, saved in (("已叫料", "已叫料"), ("已到貨", "已到貨"), ("已到貨", "未備料")):
        mvp.client.post("/reports/1/parts-status", data={"status": button_value(page(mvp), label)})
        assert mvp.reports()[0]["parts_status"] == saved


def test_missing_technician_field_does_not_clear(mvp):
    mvp.send(["P0420"])
    assign(mvp, 1, "技師 A")
    assert mvp.client.post("/reports/1/technician", data={"other": "x"}).status_code == 422
    assert mvp.reports()[0]["technician"] == "技師 A"


@pytest.mark.parametrize("name", ["技師 Z", "A", "技師 A、技師 Z", "技師 A、", "技師 A、未指派"])
def test_unknown_technician_is_refused(mvp, name):
    mvp.send(["P0420"])
    assign(mvp, 1, "技師 A")
    assert assign(mvp, 1, name).status_code == 422
    assert mvp.reports()[0]["technician"] == "技師 A"


def test_assigning_missing_report_is_refused(mvp):
    assert assign(mvp, 999, "技師 A").status_code == 404


def test_assignment_and_parts_status_are_independent_and_silent(mvp):
    mvp.send(["P0420"])
    mvp.send(["P0420", "P0217"])
    sent = len(mvp.outbox)
    newest, oldest = mvp.reports()
    assign(mvp, oldest["id"], "技師 A")
    assert mvp.reports()[1]["parts_status"] == "未備料"
    mvp.client.post(f"/reports/{oldest['id']}/parts-status", data={"status": "已叫料"})
    assert (mvp.reports()[1]["technician"], mvp.reports()[1]["parts_status"]) == ("技師 A", "已叫料")
    assign(mvp, oldest["id"], "未指派")
    assert mvp.reports()[1]["parts_status"] == "已叫料"
    assert (mvp.reports()[0]["technician"], mvp.reports()[0]["parts_status"]) == ("未指派", "未備料")
    assert len(mvp.outbox) == sent                         # 指派不通知任何人
