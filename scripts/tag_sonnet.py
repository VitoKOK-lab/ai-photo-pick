"""tag_sonnet.py — 由 Claude（訂閱額度、不用 API key）看圖補標，結果寫入 sonnet_tags 表。

不覆蓋原標籤、不寫雲端。選項沿用 tag_vlm 的 OPTIONS / STYLES，看不清楚填「待確認」。
範圍是 ai_tags 已有的照片（CLIP 判過的那批）。分批、可中斷、再跑會接續。

流程（在 Claude Code 對話裡）：
  python3 -m scripts.tag_sonnet next --n 10        # 產生縮圖並列出這批 id 與圖檔路徑
  （Claude 用 Read 逐張看圖，整批寫成 JSON 檔）
  python3 -m scripts.tag_sonnet save batch.json    # 驗證詞彙後寫入，並記錄這批用量
  python3 -m scripts.tag_sonnet status             # 進度與每批用量
  python3 -m scripts.tag_sonnet compare            # 產生 原本／CLIP／Sonnet 比較頁

batch.json 格式：[{"id": 12, "category": "戒指", "color": "紅色", "stone_shape": "橢圓形",
                   "facet_type": "刻面", "metal_color": "黃金色", "style_tags": ["單石", "簡約"]}, ...]
"""
import argparse
import html
import json
import sqlite3
import sys
import time

from scripts.tag_local import DB_PATH, FIELDS, IMG_DIR, LABELS, TBC, find_images
from scripts.tag_vlm import OPTIONS, STYLES, clean

MODEL = "claude-sonnet (subscription)"
THUMB_DIR = IMG_DIR / "_thumb_sonnet"
THUMB_SIDE = 640
COMPARE_PATH = IMG_DIR / "compare_sonnet.html"


def connect():
    if not DB_PATH.exists():
        sys.exit("找不到 db/cloud_mirror.sqlite（資料在本機，不在 git 內）")
    conn = sqlite3.connect(str(DB_PATH), timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE IF NOT EXISTS sonnet_tags (photo_id INTEGER, field TEXT, value TEXT, "
                 "batch INTEGER, PRIMARY KEY (photo_id, field))")
    conn.execute("CREATE TABLE IF NOT EXISTS sonnet_batches (batch INTEGER PRIMARY KEY, photos INTEGER, "
                 "created_at TEXT, note TEXT)")
    return conn


def scope_ids(conn):
    return [r[0] for r in conn.execute("SELECT DISTINCT photo_id FROM ai_tags ORDER BY photo_id")]


def todo_ids(conn, images):
    done = {r[0] for r in conn.execute("SELECT DISTINCT photo_id FROM sonnet_tags")}
    return [i for i in scope_ids(conn) if i in images and i not in done]


def thumbnail(src, pid):
    from PIL import Image
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    out = THUMB_DIR / f"{pid}.jpg"
    if not out.exists():
        img = Image.open(src).convert("RGB")
        img.thumbnail((THUMB_SIDE, THUMB_SIDE))
        img.save(out, "JPEG", quality=88)
    return out


def cmd_next(args):
    conn = connect()
    images = find_images()
    todo = todo_ids(conn, images)
    print(f"範圍 {len(scope_ids(conn))} 張，已圖檔可用且未標 {len(todo)} 張；這批 {min(args.n, len(todo))} 張")
    for pid in todo[:args.n]:
        print(f"{pid}\t{thumbnail(images[pid], pid)}")


def cmd_save(args):
    conn = connect()
    rows = json.load(open(args.file, encoding="utf-8"))
    scope = set(scope_ids(conn))
    batch = (conn.execute("SELECT COALESCE(MAX(batch),0)+1 FROM sonnet_batches").fetchone()[0])
    saved, skipped = 0, []
    with conn:
        for raw in rows:
            pid = int(raw["id"])
            if pid not in scope:
                skipped.append(pid)
                continue
            res = clean(raw)
            conn.executemany("INSERT OR REPLACE INTO sonnet_tags VALUES (?,?,?,?)",
                             [(pid, f, v, batch) for f, v in res.items()])
            saved += 1
        conn.execute("INSERT INTO sonnet_batches VALUES (?,?,?,?)",
                     (batch, saved, time.strftime("%Y-%m-%d %H:%M:%S"), args.note))
    print(f"批次 {batch}：寫入 {saved} 張" + (f"，略過不在範圍內 {skipped}" if skipped else ""))


def cmd_status(_):
    conn = connect()
    total = len(scope_ids(conn))
    done = conn.execute("SELECT COUNT(DISTINCT photo_id) FROM sonnet_tags").fetchone()[0]
    print(f"進度 {done}/{total}")
    for b in conn.execute("SELECT * FROM sonnet_batches ORDER BY batch"):
        print(f"  批次 {b['batch']}: {b['photos']} 張  {b['created_at']}  {b['note'] or ''}")


def cmd_compare(_):
    conn = connect()
    images = find_images()
    ids = [r[0] for r in conn.execute("SELECT DISTINCT photo_id FROM sonnet_tags ORDER BY photo_id")]
    cards, agree_clip, agree_old, n_old, n_clip = [], 0, 0, 0, 0
    for pid in ids:
        old = conn.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
        clip = dict(conn.execute("SELECT field, value FROM ai_tags WHERE photo_id=?", (pid,)))
        son = dict(conn.execute("SELECT field, value FROM sonnet_tags WHERE photo_id=?", (pid,)))
        if not old or pid not in images:
            continue
        lines = []
        for f in FIELDS:
            o, c, s = (old[f] or ""), clip.get(f) or "", son.get(f) or ""
            if o:
                n_old += 1
                agree_old += o == s
            if c:
                n_clip += 1
                agree_clip += c == s
            mark = lambda v: " class='diff'" if v and s and v != s else ""
            lines.append(f"<tr><th>{LABELS[f]}</th><td{mark(o)}>{html.escape(o or '—')}</td>"
                         f"<td{mark(c)}>{html.escape(c or '—')}</td><td class='s'>{html.escape(s or '—')}</td></tr>")
        src = images[pid].relative_to(IMG_DIR).as_posix()
        cards.append(f"<figure><img src='{src}' loading='lazy'><figcaption>#{pid}</figcaption>"
                     f"<table><tr><th></th><td>原本</td><td>CLIP</td><td>Sonnet</td></tr>{''.join(lines)}</table></figure>")
    pct = lambda a, b: f"{a / b:.0%}" if b else "—"
    COMPARE_PATH.write_text(
        "<!doctype html><meta charset='utf-8'><title>原本／CLIP／Sonnet</title><style>"
        "body{background:#FBFBFC;color:#26262b;font-family:'Noto Sans TC',sans-serif;margin:24px}"
        "main{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:16px}"
        "figure{margin:0;break-inside:avoid;border:1px solid #e4e4ea;border-radius:8px;padding:10px}"
        "img{width:100%;aspect-ratio:1;object-fit:contain}table{width:100%;font-size:13px}"
        "th{text-align:left;font-weight:500}.diff{color:#9b111e}.s{color:#0f52ba;font-weight:700}"
        "figcaption,.stat{font-family:'Space Mono',monospace;font-size:12px}</style>"
        f"<h1>原本／CLIP／Sonnet（{len(cards)} 張）</h1>"
        f"<p class='stat'>Sonnet 與「原本」一致 {pct(agree_old, n_old)}（{n_old} 格）｜"
        f"與 CLIP 一致 {pct(agree_clip, n_clip)}（{n_clip} 格）。紅字＝和 Sonnet 不同</p>"
        f"<main>{''.join(cards)}</main>", encoding="utf-8")
    print(f"比較頁：{COMPARE_PATH}（{len(cards)} 張）")


def main():
    ap = argparse.ArgumentParser(description="Claude 訂閱額度補標")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("next"); p.add_argument("--n", type=int, default=10); p.set_defaults(fn=cmd_next)
    p = sub.add_parser("save"); p.add_argument("file"); p.add_argument("--note", default="")
    p.set_defaults(fn=cmd_save)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    sub.add_parser("compare").set_defaults(fn=cmd_compare)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
