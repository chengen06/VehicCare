"""VehicCare MVP 後端：事件 API ＋ 維修中心後台。

啟動（專案根目錄）：uv run uvicorn --factory vehiccare.app:create_app --reload
"""
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlencode
from threading import Lock

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from vehiccare import db, diagnosis, maintenance, processing
from vehiccare.channels import Channel, OutboxChannel, list_outbox
from vehiccare.reports import (PARTS_STATUSES, display_time, list_tech_reports, parse_technicians, set_parts_status,
                               set_technician, toggles)
from vehiccare.triage import LEVELS, load_rules

ROOT = Path(__file__).resolve().parent
DEFAULT_DB = ROOT.parent / "data" / "vehiccare.db"


def create_app(db_path: Path = DEFAULT_DB, channel: Channel | None = None) -> FastAPI:
    conn = db.connect(Path(db_path))
    rules = load_rules()
    channel = channel or OutboxChannel(conn, db.DEMO_SHOP["shop_id"])
    lock = Lock()  # shortcut: 一條 SQLite 連線加鎖逐筆處理，換 PostgreSQL 時改成每個請求一條連線
    templates = Jinja2Templates(directory=ROOT / "templates")
    templates.env.filters["display_time"] = display_time
    app = FastAPI(title="VehicCare MVP")

    # 網頁操作的錯誤顯示成頁面，/api/ 維持 JSON
    @app.exception_handler(StarletteHTTPException)
    @app.exception_handler(RequestValidationError)
    async def show_error(request: Request, e: Exception):
        invalid = isinstance(e, RequestValidationError)
        if request.url.path.startswith("/api/"):
            return await (request_validation_exception_handler if invalid else http_exception_handler)(request, e)
        status = 422 if invalid else e.status_code
        messages = {"Not Found": "找不到這個頁面", "Method Not Allowed": "這個網址不能直接開啟"}
        detail = "網址或內容的格式不對" if invalid else messages.get(e.detail, e.detail)
        return templates.TemplateResponse(request, "error.html", {"status": status, "detail": detail}, status_code=status,
                                          headers=getattr(e, "headers", None))

    @contextmanager
    def changes():
        """狀態與訊息一起 commit，失敗整筆回復（共用連線，不回復會被下一筆 commit 存進去）。"""
        with lock:
            try:
                yield
                conn.commit()
            except Exception as e:
                conn.rollback()
                if isinstance(e, diagnosis.NotFound):
                    raise HTTPException(404, "找不到這筆資料或這台車")
                if isinstance(e, diagnosis.Conflict):
                    raise HTTPException(409, "目前的狀態不能做這個動作，請回上一頁確認")
                raise

    def preview_of(plate: str):
        return RedirectResponse("/line-preview?" + urlencode({"plate": plate}), status_code=303)

    @app.post("/api/events")
    def receive_event(raw: dict):
        try:
            ev = processing.adapt(raw)
        except ValidationError as e:
            raise RequestValidationError(e.errors())
        with lock:
            try:
                status = processing.handle(conn, ev, rules, channel)
            except processing.UnknownDevice:
                conn.rollback()
                raise HTTPException(403, "裝置不在裝置清單上，拒收")
            except Exception:
                conn.rollback()  # 否則「已處理」紀錄會被下一筆事件一起 commit，重送時被當成重複而遺失
                raise
        return {"status": status}

    @app.get("/api/outbox")
    def outbox_data():
        with lock:
            return list_outbox(conn)

    # shortcut: Demo 用的清空資料 API，沒有權限檢查；只在本機執行的 MVP 可以，試點版要拿掉
    @app.post("/api/demo/reset")
    def demo_reset():
        with lock:
            db.reset_demo_data(conn)
        return {"status": "reset"}

    @app.get("/api/reports")
    def reports():
        with lock:
            return list_tech_reports(conn)

    @app.get("/", response_class=HTMLResponse)
    def report_list(request: Request):
        with lock:
            items = list_tech_reports(conn)
        gone = [r for r in items if all(l["status"] == "已消失" for l in r["lines"])]
        board = {level: [r for r in items if r["level"] == level and r not in gone] for level in LEVELS}
        return templates.TemplateResponse(request, "report_list.html", {"reports": items, "board": board, "gone": gone})

    @app.get("/reports/{report_id}", response_class=HTMLResponse)
    def report_detail(request: Request, report_id: int):
        with lock:
            found = list_tech_reports(conn, report_id)
        if not found:
            raise HTTPException(404, "找不到這份技師報告")
        return templates.TemplateResponse(request, "report_detail.html",
                                          {
            "r": found[0], "technicians": toggles(db.TECHNICIANS, found[0]["technician"], many=True),
            "statuses": toggles(PARTS_STATUSES, found[0]["parts_status"], many=False)})

    @app.post("/reports/{report_id}/technician")
    async def update_technician(request: Request, report_id: int):
        # shortcut: 同備料狀態，自己解析只有一個欄位的表單
        sent = parse_qs((await request.body()).decode(), keep_blank_values=True).get("technician")
        technician = parse_technicians(sent[0], db.TECHNICIANS) if sent else None  # 沒有這個欄位不能當成取消指派
        if technician is None:
            raise HTTPException(422, f"技師只能從 {'、'.join(db.TECHNICIANS[1:])} 選，可以複選")
        with lock:
            if not set_technician(conn, report_id, technician):
                raise HTTPException(404, "找不到這份技師報告")
        return RedirectResponse(f"/reports/{report_id}", status_code=303)

    @app.post("/reports/{report_id}/parts-status")
    async def update_parts_status(request: Request, report_id: int):
        # shortcut: 自己解析 urlencoded 表單（只有一個欄位，免裝 python-multipart）；表單欄位變多或要上傳檔案時改用 Form()
        status = parse_qs((await request.body()).decode()).get("status", [""])[0]
        if status not in PARTS_STATUSES:
            raise HTTPException(422, f"備料狀態只能是 {'、'.join(PARTS_STATUSES)}")
        with lock:
            if not set_parts_status(conn, report_id, status):
                raise HTTPException(404, "找不到這份技師報告")
        return RedirectResponse(f"/reports/{report_id}", status_code=303)

    @app.get("/api/diagnosis-requests")
    def diagnosis_data():
        with lock:
            return diagnosis.list_requests(conn)

    @app.get("/diagnosis", response_class=HTMLResponse)
    def diagnosis_list(request: Request):
        with lock:
            items = diagnosis.list_requests(conn)
        return templates.TemplateResponse(request, "diagnosis_list.html", {"requests": items})

    @app.get("/diagnosis/{request_id}", response_class=HTMLResponse)
    def diagnosis_detail(request: Request, request_id: int):
        with changes():
            found = diagnosis.find_request(conn, request_id)
        return templates.TemplateResponse(request, "diagnosis_detail.html", {"q": found})

    @app.post("/line-preview/diagnosis")
    async def ask_diagnosis(request: Request):
        device_id = parse_qs((await request.body()).decode()).get("device_id", [""])[0]
        with changes():
            plate = diagnosis.create(conn, device_id)
        return preview_of(plate)

    @app.post("/diagnosis/{request_id}/{action}")
    async def diagnosis_action(request: Request, request_id: int, action: str):
        if action not in diagnosis.STEPS:
            raise HTTPException(404, "沒有這個動作")
        fee = None
        if action == "confirm":
            fee = diagnosis.parse_fee(parse_qs((await request.body()).decode()).get("fee", [""])[0])
            if fee is None:
                raise HTTPException(422, "診斷費要是 1～999999 的整數")
        with changes():
            changed = diagnosis.act(conn, request_id, action, channel, fee)
        if action in diagnosis.OWNER_ACTIONS:
            return preview_of(changed["plate"])
        return RedirectResponse(f"/diagnosis/{request_id}", status_code=303)

    async def form(request: Request) -> dict:
        return {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}

    def register_maintenance(device_id: str, day, km):
        """表單與模擬器共用；里程可以留空。"""
        day, number = maintenance.parse_date(str(day or "")), maintenance.parse_km(str(km or ""))
        if day is None or (number is None and km not in ("", None)):
            raise HTTPException(422, "日期要是今天以前的 YYYY-MM-DD，里程要是 1～9999999 的整數或留空")
        with changes():
            maintenance.register(conn, device_id, day, number)
            return maintenance.find_car(conn, device_id)

    @app.get("/api/maintenance")
    def maintenance_data():
        with lock:
            return maintenance.list_cars(conn)

    @app.post("/api/maintenance/{device_id}")
    def register_from_simulator(device_id: str, body: dict):
        return register_maintenance(device_id, body.get("date"), body.get("km"))

    @app.get("/maintenance", response_class=HTMLResponse)
    def maintenance_list(request: Request):
        with lock:
            cars = maintenance.list_cars(conn)
        return templates.TemplateResponse(request, "maintenance_list.html", {"cars": cars})

    @app.post("/maintenance/daily-check")
    def maintenance_daily_check():
        with changes():
            maintenance.daily_check(conn, channel)
        return RedirectResponse("/maintenance", status_code=303)

    @app.get("/maintenance/{device_id}", response_class=HTMLResponse)
    def maintenance_detail(request: Request, device_id: str):
        with changes():
            car = maintenance.find_car(conn, device_id)
        return templates.TemplateResponse(request, "maintenance_detail.html", {"c": car, "today": maintenance.today()})

    @app.post("/maintenance/{device_id}/register")
    async def maintenance_register(request: Request, device_id: str):
        data = await form(request)
        register_maintenance(device_id, data.get("date"), data.get("km"))
        return RedirectResponse(f"/maintenance/{device_id}", status_code=303)

    @app.post("/maintenance/{device_id}/threshold")
    async def maintenance_threshold(request: Request, device_id: str):
        km = maintenance.parse_threshold((await form(request)).get("threshold", ""))
        if km is None:
            raise HTTPException(422, "里程門檻要是 1～99999 的整數")
        with changes():
            maintenance.set_threshold(conn, device_id, km)
        return RedirectResponse(f"/maintenance/{device_id}", status_code=303)

    @app.post("/maintenance/{device_id}/{switch}")
    def maintenance_switch(device_id: str, switch: str):
        if switch not in ("enable", "disable"):
            raise HTTPException(404, "沒有這個動作")
        with changes():
            maintenance.set_enabled(conn, device_id, switch == "enable", channel)
            plate = maintenance.find_car(conn, device_id)["plate"]
        return preview_of(plate)

    @app.get("/outbox", response_class=HTMLResponse)
    def outbox(request: Request):
        with lock:
            items = list_outbox(conn)
            plates = {d["owner_line_id"]: d["plate"] for d in conn.execute("SELECT owner_line_id, plate FROM devices")}
        for m in items:
            # altText 固定是「【店名】標題：內容」（reports.owner_card）
            if m["channel"] == "line":
                m["title"], _, m["text"] = m["payload"]["messages"][0]["altText"].split("】", 1)[1].partition("：")
        return templates.TemplateResponse(request, "outbox.html", {"items": items, "plates": plates})

    @app.get("/line-preview", response_class=HTMLResponse)
    def line_preview(request: Request, plate: str | None = None):
        with lock:
            items = list_outbox(conn, "line")
            devices = [dict(d) for d in conn.execute("SELECT * FROM devices ORDER BY device_id")]
            requests = diagnosis.list_requests(conn)
        plates = {d["owner_line_id"]: d["plate"] for d in devices}
        # 沒指定車牌時看最新收到訊息的車主，都沒有訊息就看第一台
        shown = plate or (plates[items[0]["recipient"]] if items else devices[0]["plate"])
        device = next((d for d in devices if d["plate"] == shown), None)
        if device is None:
            raise HTTPException(404, "沒有這台車")
        with lock:
            car = maintenance.find_car(conn, device["device_id"])
        latest = next((q for q in requests if q["device_id"] == device["device_id"]), None)
        chat = [m for m in items if plates[m["recipient"]] == shown][::-1]  # 對話框由舊到新
        return templates.TemplateResponse(request, "line_preview.html", {
            "items": chat, "shop": db.DEMO_SHOP, "owners": sorted(plates.values()), "shown": shown,
            "pinned": plate is not None, "device": device, "q": latest, "car": car})

    return app
