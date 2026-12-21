"""02_migrate.py - 補齊缺少的欄位與資料表（冪等，可重複執行）"""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config.settings import SQLITE_PATH
from scripts._schema import SCHEMA


def migrate():
    SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(SQLITE_PATH)
    cur = conn.cursor()

    # 1. 補 photos 缺少的欄位
    missing_cols = [
        ("stone_shape",                  "TEXT"),
        ("stone_shape_confidence",       "REAL"),
        ("stone_size",                   "TEXT"),
        ("stone_size_confidence",        "REAL"),
        ("setting_amount",               "TEXT"),
        ("setting_amount_confidence",    "REAL"),
        ("craft_complexity",             "TEXT"),
        ("craft_complexity_confidence",  "REAL"),
        ("metal_color",                  "TEXT"),
        ("metal_color_confidence",       "REAL"),
        ("metal_weight",                 "TEXT"),
        ("metal_weight_confidence",      "REAL"),
        ("style_confidence",             "REAL"),
        ("color_confidence",             "REAL"),
        ("gemstone_confidence",          "REAL"),
        ("category_confidence",          "REAL"),
        ("material_confidence",          "REAL"),
        ("photo_type_confidence",        "REAL"),
        ("stone_size_confidence",        "REAL"),
        ("price_band",                   "TEXT"),
        ("price_band_confidence",        "REAL"),
        ("diamond_status",               "TEXT"),
        ("photo_type",                   "TEXT"),
        ("updated_at",                   "TIMESTAMP"),
        # 浮水印/他牌文字偵測：NULL=未檢查, 0=乾淨, 1=疑似（有文字/浮水印，待審查刪除）
        ("watermark_flag",               "INTEGER"),
        ("watermark_note",               "TEXT"),
        # 標籤整理規範新增欄位（2026-12 大改版）
        ("parent_code",                  "TEXT"),   # 母款編號
        ("style_tags",                   "TEXT"),   # 款式特徵，逗號分隔
        ("image_source_type",            "TEXT"),   # 原圖／AI換石示意圖
        ("facet_type",                   "TEXT"),   # 石面：刻面/蛋面/其他/待確認
        ("metal_material",               "TEXT"),   # 金屬材質／成色，例如 925銀、18K金
        ("side_stone_material",          "TEXT"),   # 配石材質
        ("source_url",                   "TEXT"),   # 原圖來源
        ("notes",                        "TEXT"),   # 備註
    ]
    for col, typ in missing_cols:
        try:
            cur.execute(f"ALTER TABLE photos ADD COLUMN {col} {typ}")
            print(f"  + photos.{col}")
        except Exception:
            pass  # already exists

    # 5. 標籤整理規範：把舊標籤改成新規範的用詞（一對一改名，不影響原本分類）
    relabel = {
        "category": {"手鏈": "手鍊", "未定": "待確認"},
        "color": {
            "紅": "紅色", "粉": "粉紅色", "黃": "黃色", "綠": "綠色",
            "藍": "藍色", "紫": "紫色", "白": "無色／白色", "彩": "七彩", "未定": "待確認",
        },
        "stone_shape": {
            "梨形": "水滴形", "花形": "其他", "無主石": "其他", "心形": "愛心形",
            "方形": "正方形", "不規則": "其他", "未定": "待確認",
        },
    }
    for col, mapping in relabel.items():
        for old, new in mapping.items():
            cur.execute(f"UPDATE photos SET {col} = ? WHERE {col} = ?", (new, old))
    cur.execute("UPDATE photos SET photo_type = '白底' WHERE photo_type = '去背'")
    cur.execute("UPDATE photos SET image_source_type = '原圖' WHERE image_source_type IS NULL")

    # 2. 建立所有缺少的資料表（CREATE TABLE IF NOT EXISTS → 安全）
    conn.executescript(SCHEMA)

    # 3. quotes 表新增欄位
    for col, typ in [("locked_at", "TEXT"), ("updated_at", "TIMESTAMP")]:
        try:
            cur.execute(f"ALTER TABLE quotes ADD COLUMN {col} {typ}")
            print(f"  + quotes.{col}")
        except Exception:
            pass  # already exists

    # 4. staging_queue 表新增欄位
    sq_cols = [
        ("folder_name",              "TEXT"),
        ("is_custom_order",          "INTEGER DEFAULT 0"),
        ("category_confidence",      "REAL"),
        ("color_confidence",         "REAL"),
        ("gemstone_confidence",      "REAL"),
        ("stone_shape_confidence",   "REAL"),
        ("stone_size_confidence",    "REAL"),
        ("material_confidence",      "REAL"),
        ("metal_color_confidence",   "REAL"),
        ("style_confidence",         "REAL"),
        ("setting_amount_confidence","REAL"),
        ("craft_complexity_confidence","REAL"),
        ("photo_type_confidence",    "REAL"),
        ("price_band",               "TEXT"),
        ("price_band_confidence",    "REAL"),
        ("metal_weight",              "TEXT"),
        ("metal_weight_confidence",  "REAL"),
        ("low_confidence_fields",    "TEXT"),
        ("needs_review",             "INTEGER DEFAULT 0"),
    ]
    for col, typ in sq_cols:
        try:
            cur.execute(f"ALTER TABLE staging_queue ADD COLUMN {col} {typ}")
            print(f"  + staging_queue.{col}")
        except Exception:
            pass  # already exists

    conn.commit()
    conn.close()
    print("[OK] Migration complete")


if __name__ == "__main__":
    migrate()
