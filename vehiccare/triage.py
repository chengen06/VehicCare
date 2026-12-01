"""檢傷分級：讀規則表檔案，把故障碼對應到三級（docs/系統設計.md 第 4 節、ADR 0003）。"""
import json
from pathlib import Path

RULES_PATH = Path(__file__).resolve().parent.parent / "rules" / "triage_rules.json"
# 嚴重程度由高到低
LEVELS = ["立即停車", "盡快回廠", "可繼續開"]
ADVICE = {"立即停車": "請靠邊停車，聯絡道路救援", "盡快回廠": "請盡快回廠檢查", "可繼續開": "可以繼續開，請排時間回廠"}


def _is_advice(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(s, str) and s.strip() for s in value)


def load_rules(path: Path = RULES_PATH) -> dict:
    rules = json.loads(path.read_text(encoding="utf-8"))
    for code, r in rules["codes"].items():  # 規則表是外部檔案，啟動時就擋下格式錯誤
        if r.get("level") not in LEVELS or not {"description", "parts"} <= r.keys() or not _is_advice(r.get("advice")):
            raise ValueError(f"規則表 {path} 的 {code} 格式不對：等級要是三級之一，且要有 description、parts 與 advice（非空的文字清單）")
    return rules


UNKNOWN = {"level": "盡快回廠", "description": "規則表沒有這個碼，請技師判斷", "parts": [],
           "advice": ["記錄故障碼", "查原廠維修資料", "由技師判斷檢查項目"], "unknown": True}


def triage(codes: list[str], rules: dict) -> list[dict]:
    """每個碼一筆結果：碼、等級、說明、建議備料、檢修建議。查不到規則的碼一律走保守的「盡快回廠，請來電」。"""
    in_table = {"unknown": False}
    return [{"code": c} | (in_table | rules["codes"][c] if c in rules["codes"] else UNKNOWN) for c in codes]


def most_severe(results: list[dict]) -> str:
    return min((r["level"] for r in results), key=LEVELS.index)
