"""派工看板（UI-1）：分組、寄件匣車牌、網頁錯誤頁。"""
import re

import pytest

from vehiccare.db import DEMO_DEVICES


def lanes(client):
    """看板每一區的報告編號；區塊用 data-lane 標示。"""
    parts = re.split(r'data-lane="([^"]+)"', client.get("/").text)[1:]
    return {name: [int(i) for i in re.findall(r'href="/reports/(\d+)"', html)] for name, html in zip(parts[::2], parts[1::2])}


def test_reports_are_grouped_by_level_newest_first(mvp):
    mvp.send(["P0420"])
    mvp.send(["P0420", "P0217"])
    mvp.send(["P0420", "P0217", "P1234"])
    mvp.send(["P0420", "P0217", "P1234", "P0128"])
    assert lanes(mvp.client) == {"立即停車": [2], "盡快回廠": [3], "可繼續開": [4, 1]}


def test_gone_reports_move_to_their_own_section(mvp):
    mvp.send(["P0420"])
    mvp.send([])
    mvp.send(["P0420"])
    assert lanes(mvp.client) == {"立即停車": [], "盡快回廠": [], "可繼續開": [2], "已消失": [1]}


def test_partly_gone_report_stays_on_the_board(mvp):
    mvp.send(["P0420", "P0524"])
    mvp.send(["P0420"])                                    # P0524 消失，P0420 還在
    assert lanes(mvp.client) == {"立即停車": [1], "盡快回廠": [], "可繼續開": []}
    assert "已消失" in mvp.client.get("/").text


def test_gone_stop_report_still_asks_to_call(mvp):
    mvp.send(["P0217"])
    mvp.send([])
    assert lanes(mvp.client)["已消失"] == [1]
    assert "請服務顧問打電話" in mvp.client.get("/").text


def test_empty_board_tells_how_to_start(mvp):
    assert lanes(mvp.client) == {} and "vehiccare.simulator" in mvp.client.get("/").text


def test_api_reports_are_unchanged(mvp):
    mvp.send(["P0420"])
    assert "gone" not in mvp.reports()[0]


def test_outbox_shows_plate_and_full_user_id(tmp_path):
    from fastapi.testclient import TestClient
    from vehiccare.app import create_app
    client = TestClient(create_app(db_path=tmp_path / "t.db"))
    car = DEMO_DEVICES[2]
    client.post("/api/events", json={"event_id": "e1", "device_id": car["device_id"], "vin": car["vin"],
                                     "occurred_at": "2026-11-28T09:00:00+08:00", "type": "dtc_change", "dtcs": ["P0217"],
                                     "mil": True, "ignition": True, "read": "ok"})
    page = client.get("/outbox").text
    assert f'class="plate">{car["plate"]}<' in page and car["owner_line_id"] in page
    assert "請靠邊停車，聯絡道路救援" in page and "電話提醒" in page and "服務顧問" in page


@pytest.mark.parametrize("method, path, status", [
    ("get", "/reports/99", 404), ("get", "/reports/abc", 422), ("get", "/line-preview?plate=ZZZ-0000", 404),
    ("get", "/nowhere", 404), ("post", "/diagnosis/99/paid", 404), ("post", "/reports/99/technician", 422)])
def test_page_errors_are_html_with_a_way_back(mvp, method, path, status):
    r = getattr(mvp.client, method)(path)
    assert r.status_code == status and r.headers["content-type"].startswith("text/html")
    assert "返回" in r.text and "setInterval" not in r.text  # 錯誤頁不自動更新，否則會一直重抓不存在的網址


def test_conflict_page_explains(mvp):
    mvp.client.post("/line-preview/diagnosis", data={"device_id": "DEV-0001"})
    r = mvp.client.post("/line-preview/diagnosis", data={"device_id": "DEV-0001"})
    assert r.status_code == 409 and "目前的狀態不能做這個動作" in r.text and "<html" in r.text


def test_error_page_escapes_input(mvp):
    assert "<script>x" not in mvp.client.get("/reports/%3Cscript%3Ex").text


@pytest.mark.parametrize("path, body, status", [
    ("/api/events", {}, 422), ("/api/maintenance/DEV-9999", {"date": "2026-01-01"}, 404), ("/api/nowhere", {}, 404)])
def test_api_errors_stay_json(mvp, path, body, status):
    r = mvp.client.post(path, json=body)
    assert r.status_code == status and r.headers["content-type"] == "application/json" and "detail" in r.json()
