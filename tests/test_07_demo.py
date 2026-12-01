"""MVP 第二輪改善：Demo 體驗（Q21～Q26）。模擬器接到真的後端（測試用資料庫），看畫面與終端機輸出。"""
import pytest
from fastapi.testclient import TestClient

from vehiccare import simulator
from vehiccare.app import create_app
from vehiccare.reports import display_time
from vehiccare.simulator import SCENARIOS, press, replay, scenario_device


@pytest.fixture
def client(tmp_path, monkeypatch):
    c = TestClient(create_app(db_path=tmp_path / "test.db"))

    def request_api(url, path, body=None):
        r = c.get(path) if body is None else c.post(path, json=body)
        return r.status_code, r.text
    monkeypatch.setattr(simulator, "request_api", request_api)
    return c


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_scenario_can_be_replayed_twice_and_keeps_old_data(client, capsys, name):
    expected = len(SCENARIOS[name]["owner"])
    reports = SCENARIOS[name].get("reports", expected)  # 保養提醒只送車主訊息，沒有技師報告
    for times in (1, 2):
        replay(name, "")
        assert f"車主收到 {expected} 則   技師報告 {reports} 份" in capsys.readouterr().out
        assert len(client.get("/api/reports").json()) == reports * times  # 前一次的報告還在


def test_output_shows_what_backend_really_decided(client, capsys):
    replay("小寫與未知碼", "")
    out = capsys.readouterr().out
    assert "新故障 P0217 引擎過熱 → 立即停車" in out and "電話提醒服務顧問" in out
    assert "盡快回廠，請來電：請來電，並盡快回廠檢查" in out
    replay("斷電重送", "")
    out = capsys.readouterr().out
    assert "P0128 消失" in out and "duplicate" in out
    replay("熄火讀不到資料", "")
    assert "不算故障已排除" in capsys.readouterr().out


def test_backend_error_is_not_shown_as_success(monkeypatch):
    monkeypatch.setattr(simulator, "request_api", lambda *a: (500, "boom"))
    with pytest.raises(simulator.ApiError):
        replay("一般故障", "")


def test_line_preview_shows_one_owner_at_a_time(client):
    replay("一般故障", "")
    replay("小寫與未知碼", "")
    first, second = scenario_device("一般故障")["plate"], scenario_device("小寫與未知碼")["plate"]
    newest = client.get("/line-preview").text
    assert f"{second} 車主的手機" in newest and "P0420" not in newest
    chosen = client.get("/line-preview", params={"plate": first}).text
    assert f"{first} 車主的手機" in chosen and "P0420" in chosen and "P0217" not in chosen


def test_screens_show_readable_time_and_api_keeps_iso(client):
    replay("一般故障", "")
    [report] = client.get("/api/reports").json()
    assert "T" in report["created_at"]
    for path in ("/", "/outbox", f"/reports/{report['id']}"):
        assert display_time(report["created_at"])[:16] in client.get(path).text


def test_display_time_format():
    assert display_time("2026-11-30T08:58:23+08:00") == "2026-11-30 08:58:23 (UTC+8)"
    assert display_time("2026-11-30T08:58:23-03:30") == "2026-11-30 08:58:23 (UTC-3:30)"
    assert display_time("2026-11-28T09:00:00") == "2026-11-28 09:00:00"  # 舊資料沒有時區


def test_menu_keys():
    keys = ["1", "2", "8", "0"]
    assert press("down", 0, keys) == (1, False)
    assert press("down", 3, keys) == (0, False) and press("up", 0, keys) == (3, False)
    assert press("enter", 1, keys) == (1, True)
    assert press("8", 0, keys) == (2, True)
    assert press("7", 1, keys) == (1, False) and press("", 1, keys) == (1, False)


def run_menu(monkeypatch, *pressed):
    todo = iter(pressed)
    monkeypatch.setattr(simulator, "read_key", lambda: next(todo))
    simulator.menu("")
    assert list(todo) == []


def test_menu_runs_scenarios_and_clears_only_after_confirm(client, monkeypatch):
    run_menu(monkeypatch, "down", "enter", "x", "enter", " ", "0")  # 選第 2 項；x 不會跳過逐步暫停
    assert len(client.get("/api/reports").json()) == 2
    run_menu(monkeypatch, "9", "n", " ", "0")
    assert len(client.get("/api/reports").json()) == 2
    run_menu(monkeypatch, "9", "y", " ", "0")
    assert client.get("/api/reports").json() == []


def test_no_arguments_opens_menu_and_sends_nothing(client, monkeypatch):
    monkeypatch.setattr(simulator, "read_key", lambda: "0")
    simulator.main([])
    assert client.get("/api/reports").json() == []
