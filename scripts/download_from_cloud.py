"""download_from_cloud.py — 把雲端「珠寶款式資料庫」的照片和標籤下載回本機。

只讀雲端，不修改雲端任何資料。可隨時中斷（Ctrl+C），再跑一次會接續。
只用 Python 內建套件。

  照片：data/cloud_mirror/<千位分組>/<id>.<副檔名>
  標籤：db/cloud_mirror.sqlite（photos 表，欄位同雲端）

用法：
  python3 -m scripts.download_from_cloud --limit 200   # 先抓 200 張
  python3 -m scripts.download_from_cloud               # 全部
"""
import argparse
import json
import sqlite3
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLOUD_URL = "https://ai-photo-pick.vitokok.workers.dev"
IMG_DIR = ROOT / "data" / "cloud_mirror"
DB_PATH = ROOT / "db" / "cloud_mirror.sqlite"
FIELDS = [
    "id", "filename", "status", "category", "gemstone", "style", "photo_type",
    "color", "stone_shape", "parent_code", "style_tags", "image_source_type",
    "facet_type", "metal_color", "metal_material", "side_stone_material",
    "source_url", "notes", "created_at",
]
EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def fetch(url, retries=4):
    """回傳 (bytes, content_type)；重試後仍失敗就丟例外。"""
    req = urllib.request.Request(url, headers={"User-Agent": "ai-photo-pick-download/1.0"})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read(), resp.headers.get_content_type()
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)


def list_photos(base, status, limit):
    after, count = 0, 0
    while True:
        body, _ = fetch(f"{base}/api/photos?status={status}&limit=200&after_id={after}")
        page = json.loads(body)["photos"]
        if not page:
            return
        for p in page:
            yield p
            count += 1
            if limit and count >= limit:
                return
        after = page[-1]["id"]


def image_dir(photo_id):
    return IMG_DIR / f"{photo_id // 1000:03d}"


def download_image(base, photo_id):
    folder = image_dir(photo_id)
    if any(p.suffix != ".part" for p in folder.glob(f"{photo_id}.*")):
        return False
    data, ctype = fetch(f"{base}/api/image/{photo_id}")
    if not data or not ctype.startswith("image/"):
        raise ValueError(f"回應不是圖片（{ctype}, {len(data)} bytes）")
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f"{photo_id}.part"
    part.write_bytes(data)
    part.replace(folder / f"{photo_id}{EXT.get(ctype, '.jpg')}")
    return True


def open_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    cols = ", ".join("id INTEGER PRIMARY KEY" if f == "id" else f"{f} TEXT" for f in FIELDS)
    conn.execute(f"CREATE TABLE IF NOT EXISTS photos ({cols})")
    return conn


def save_row(conn, photo):
    # 已經有的列不覆蓋，保留本機 AI 之後補上的標籤
    marks = ", ".join("?" for _ in FIELDS)
    conn.execute(
        f"INSERT OR IGNORE INTO photos ({', '.join(FIELDS)}) VALUES ({marks})",
        [photo.get(f) for f in FIELDS],
    )


def main():
    ap = argparse.ArgumentParser(description="下載雲端照片與標籤")
    ap.add_argument("--limit", type=int, default=0, help="只抓前 N 張（0=全部）")
    ap.add_argument("--workers", type=int, default=6, help="同時下載數")
    ap.add_argument("--status", default="kept", help="kept / pending / personal")
    ap.add_argument("--url", default=CLOUD_URL)
    args = ap.parse_args()

    conn = open_db()
    print("讀取雲端清單…")
    photos = list(list_photos(args.url, args.status, args.limit))
    for p in photos:
        save_row(conn, p)
    conn.commit()
    conn.close()
    print(f"清單 {len(photos)} 張，開始下載圖片（已下載的會跳過）")

    new = skipped = 0
    failed = []
    pool = ThreadPoolExecutor(max_workers=args.workers)
    jobs = {pool.submit(download_image, args.url, p["id"]): p["id"] for p in photos}
    try:
        for i, job in enumerate(as_completed(jobs), 1):
            try:
                if job.result():
                    new += 1
                else:
                    skipped += 1
            except Exception as e:
                failed.append((jobs[job], str(e)))
            if i % 200 == 0 or i == len(photos):
                print(f"  [{i}/{len(photos)}] 新下載 {new}、跳過 {skipped}、失敗 {len(failed)}", flush=True)
    except KeyboardInterrupt:
        for job in jobs:
            job.cancel()
        print("\n已中斷，再跑一次會接續。")
        sys.exit(130)
    finally:
        pool.shutdown()

    print(f"\n完成。照片位置：{IMG_DIR}")
    if failed:
        print(f"失敗 {len(failed)} 張（再跑一次會重抓），前 5 筆：")
        for pid, err in failed[:5]:
            print(f"  id={pid}: {err}")
        sys.exit(1)


if __name__ == "__main__":
    main()
