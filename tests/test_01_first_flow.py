"""工作票 01：第一條直通流程。"""
from conftest import OWNER


def test_known_fault_code_reaches_owner_and_shop(mvp):
    assert mvp.send(["P0420"]).status_code == 200

    # 寄件匣：一則給綁定車主的 LINE 推播
    assert len(mvp.outbox) == 1
    owner_report = mvp.outbox[0]
    assert owner_report["channel"] == "line"
    assert owner_report["payload"]["to"] == OWNER
    assert "可繼續開" in mvp.owner()[0]

    # 後台：一份待處理技師報告（P0420 在示意規則表是「可繼續開」）
    [report] = mvp.reports()
    assert report["level"] == "可繼續開"
    assert [line["code"] for line in report["lines"]] == ["P0420"]
