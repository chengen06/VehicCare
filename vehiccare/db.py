"""SQLite 資料表與示範資料。SQL 只用 PostgreSQL 也支援的寫法（ADR 0002）；每張表都帶維修中心編號 shop_id。"""
import sqlite3
from pathlib import Path

# 示範資料：MVP 只有一家店；每個情境用一台自己的車，情境之間不互相影響（模擬器 SCENARIOS 依序對應）
DEMO_SHOP = {"shop_id": "S01", "name": "VehicCare 示範維修中心", "phone": "02-0000-0000",
             "rescue_phone": "0800-000-000"}
DEMO_DEVICES = [{"device_id": f"DEV-{n:04}", "vin": f"WDB2030461A{n:06}", "plate": plate, "owner_line_id": f"U{n:032}"}
                for n, plate in enumerate(["ABC-1234", "BCD-2345", "CDE-3456", "DEF-4567", "EFG-5678", "FGH-6789", "GHI-7890",
                                    "HIJ-8901"], 1)]
DEMO_DEVICE = DEMO_DEVICES[0]  # 手動送事件與測試用

# shortcut: 示範技師名單寫在程式裡、不建員工表（MVP 沒有登入）；試點版有員工資料後改查資料表
TECHNICIANS = ["未指派", "技師 A", "技師 B", "技師 C"]

# shortcut: id 用 SQLite 的 INTEGER PRIMARY KEY 自動編號，PostgreSQL 不會自動編號；
# 換 Cloud SQL（ADR 0002）時改成 GENERATED ALWAYS AS IDENTITY。取新編號用 RETURNING id，兩邊都支援。
SCHEMA = """
CREATE TABLE IF NOT EXISTS shops (
    shop_id TEXT PRIMARY KEY, name TEXT NOT NULL, phone TEXT NOT NULL, rescue_phone TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS devices (
    shop_id TEXT NOT NULL, device_id TEXT PRIMARY KEY, vin TEXT NOT NULL,
    plate TEXT NOT NULL, owner_line_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS processed_events (
    shop_id TEXT NOT NULL, device_id TEXT NOT NULL, event_id TEXT NOT NULL,
    PRIMARY KEY (device_id, event_id));
CREATE TABLE IF NOT EXISTS device_state (
    shop_id TEXT NOT NULL, device_id TEXT PRIMARY KEY,
    dtcs TEXT NOT NULL, engine_on BOOLEAN NOT NULL);
CREATE TABLE IF NOT EXISTS tech_reports (
    id INTEGER PRIMARY KEY, shop_id TEXT NOT NULL, device_id TEXT NOT NULL,
    event_id TEXT NOT NULL, level TEXT NOT NULL, rule_version TEXT NOT NULL,
    parts_status TEXT NOT NULL DEFAULT '未備料', technician TEXT NOT NULL DEFAULT '未指派', vehicle_data TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tech_report_lines (
    id INTEGER PRIMARY KEY, shop_id TEXT NOT NULL, report_id INTEGER NOT NULL REFERENCES tech_reports(id),
    code TEXT NOT NULL, level TEXT NOT NULL, description TEXT NOT NULL,
    parts TEXT NOT NULL, advice TEXT NOT NULL, status TEXT NOT NULL DEFAULT '現存');
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY, shop_id TEXT NOT NULL, channel TEXT NOT NULL,
    recipient TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS diagnosis_requests (
    id INTEGER PRIMARY KEY, shop_id TEXT NOT NULL, device_id TEXT NOT NULL, status TEXT NOT NULL, fee INTEGER,
    requested_at TEXT NOT NULL, confirmed_at TEXT, agreed_at TEXT, paid_at TEXT, read_at TEXT, replied_at TEXT, closed_at TEXT,
    measured_at TEXT, results TEXT, rule_version TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_request_per_device ON diagnosis_requests (device_id)
    WHERE status NOT IN ('已完成', '已婉拒', '已取消');
CREATE TABLE IF NOT EXISTS maintenance (
    device_id TEXT PRIMARY KEY, shop_id TEXT NOT NULL, last_date TEXT, last_km DOUBLE PRECISION, last_source TEXT,
    threshold_km INTEGER NOT NULL DEFAULT 5000, enabled BOOLEAN NOT NULL DEFAULT TRUE,
    current_km DOUBLE PRECISION, current_at TEXT, due_at TEXT, due_reason TEXT, sent_at TEXT);
"""

# Demo 清空資料時要清的資料表（店家與裝置清單保留）
DEMO_RESET_TABLES = ["processed_events", "device_state", "tech_report_lines", "tech_reports", "outbox", "diagnosis_requests", "maintenance"]

# 每台車一列保養資料；沒有登記過保養的車列在補資料清單（WHERE true 是 SQLite 分辨 ON CONFLICT 用的）
SEED_MAINTENANCE = ("INSERT INTO maintenance (device_id, shop_id) SELECT device_id, shop_id FROM devices WHERE true "
                    "ON CONFLICT DO NOTHING")


def reset_demo_data(conn: sqlite3.Connection) -> None:
    for table in DEMO_RESET_TABLES:
        conn.execute(f"DELETE FROM {table}")
    conn.execute(SEED_MAINTENANCE)
    conn.commit()


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO shops VALUES (:shop_id, :name, :phone, :rescue_phone) ON CONFLICT DO NOTHING", DEMO_SHOP)
    conn.executemany(
        "INSERT INTO devices VALUES (:shop_id, :device_id, :vin, :plate, :owner_line_id) ON CONFLICT DO NOTHING",
        [d | {"shop_id": DEMO_SHOP["shop_id"]} for d in DEMO_DEVICES])
    conn.execute(SEED_MAINTENANCE)
    conn.commit()
    return conn
