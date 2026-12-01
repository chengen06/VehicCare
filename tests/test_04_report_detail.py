"""工作票 04：報告詳細與備料狀態。透過後台的表單操作改狀態，再看後台資料。"""


def change_status(mvp, report_id, status):
    return mvp.client.post(f"/reports/{report_id}/parts-status", data={"status": status}, follow_redirects=False)


def test_parts_status_changes_through_backoffice(mvp):
    mvp.send(["P0420"])
    [report] = mvp.reports()
    assert report["parts_status"] == "未備料"
    for status in ("已叫料", "已到貨"):
        assert change_status(mvp, report["id"], status).status_code == 303
        assert mvp.reports()[0]["parts_status"] == status


def test_invalid_status_or_report_is_refused(mvp):
    mvp.send(["P0420"])
    [report] = mvp.reports()
    assert change_status(mvp, report["id"], "已丟掉").status_code == 422
    assert change_status(mvp, 999, "已叫料").status_code == 404
    assert mvp.reports()[0]["parts_status"] == "未備料"

