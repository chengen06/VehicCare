"""工作票 03：檢傷規則完整化（docs/系統設計.md 第 4 節）。情境來自雛型。"""
import json
from pathlib import Path

RULES = json.loads((Path(__file__).parent.parent / "rules" / "triage_rules.json").read_text(encoding="utf-8"))
REMINDER = "如果出現異音、抖動或其他警示燈，請靠邊停車並聯絡我們。"


def phone_reminders(mvp):
    return [m for m in mvp.outbox if m["channel"] == "phone"]


def test_lowercase_and_unknown_codes(mvp):
    mvp.send(["p0217"])
    mvp.send(["p0217", "P1234"])
    stop, unknown = mvp.owner()
    assert "立即停車" in stop and "道路救援" in stop
    assert "盡快回廠，請來電" in unknown and "道路救援" not in unknown
    assert len(phone_reminders(mvp)) == 1                 # 只有立即停車那次提醒服務顧問


def test_two_faults_at_once_merge_into_one_owner_report(mvp):
    mvp.send(["P0420"], ignition=False)                   # 熄火中讀到 P0420：先不處理
    mvp.send(["P0420", "P0524"], ignition=False)          # 熄火中又累積 P0524
    assert mvp.owner() == []
    mvp.send(["P0420", "P0524"])                          # 發動後一起回報
    [text] = mvp.owner()
    assert "立即停車" in text and "P0420" in text and "P0524" in text
    [report] = mvp.reports()
    assert report["level"] == "立即停車"
    assert [(l["code"], l["level"]) for l in report["lines"]] == [("P0420", "可繼續開"), ("P0524", "立即停車")]


def test_fixed_then_broken_again(mvp):
    mvp.send(["P0128"])
    mvp.send([])                                          # 發動中故障碼消失
    assert len(mvp.owner()) == 1                          # 不推播車主
    assert mvp.reports()[0]["lines"][0]["status"] == "已消失"
    mvp.send(["P0128"])                                   # 又出現：新的故障事件
    assert len(mvp.owner()) == 2
    newest, oldest = mvp.reports()
    assert newest["lines"][0]["status"] == "現存" and oldest["lines"][0]["status"] == "已消失"


def test_every_owner_report_has_reminder_and_rule_version(mvp):
    for codes in (["P0420"], ["P0420", "P0217"], ["P0420", "P0217", "P9999"]):
        mvp.send(codes)
    assert len(mvp.owner()) == 3 and all(REMINDER in t for t in mvp.owner())
    assert {r["rule_version"] for r in mvp.reports()} == {RULES["version"]}
