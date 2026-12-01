"""工作票 06：模擬器的情境重播後，車主收到的結論與後台結果符合 spec 的測試案例。"""
import pytest

from vehiccare.simulator import BASE_KM, SCENARIOS, baseline_date, scenario_device, scenario_events


def replay(mvp, name):
    if name == "保養提醒":  # 模擬器重播前會先登記保養當起點
        mvp.client.post(f"/api/maintenance/{scenario_device(name)['device_id']}",
                        json={"date": baseline_date(), "km": BASE_KM})
    return [mvp.client.post("/api/events", json=ev).json()["status"] for _, ev in scenario_events(name)]


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_scenario_owner_conclusions(mvp, name):
    replay(mvp, name)
    titles = [t.split("】")[1].split("：")[0] for t in mvp.owner()]  # altText「【店名】結論：建議」
    assert titles == SCENARIOS[name]["owner"]


def test_scenario_details(mvp):
    assert replay(mvp, "斷電重送")[-1] == "duplicate"
    # 修好後又壞：舊報告標已消失、新報告現存
    replay(mvp, "修好後又壞")
    newest, oldest = mvp.reports()[:2]
    assert (newest["lines"][0]["status"], oldest["lines"][0]["status"]) == ("現存", "已消失")


def test_scenarios_run_in_a_row_without_reset(mvp):
    for name in SCENARIOS:
        before = len(mvp.owner())
        replay(mvp, name)
        assert len(mvp.owner()) - before == len(SCENARIOS[name]["owner"]), name


def test_same_scenario_replays_the_same_after_reset(mvp):
    first = replay(mvp, "小寫與未知碼")
    mvp.client.post("/api/demo/reset")
    assert mvp.reports() == []
    assert replay(mvp, "小寫與未知碼") == first == ["accepted", "accepted"]
    assert [l["code"] for r in mvp.reports() for l in r["lines"]] == ["P1234", "P0217"]
