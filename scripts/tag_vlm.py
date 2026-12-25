"""tag_vlm.py — 用本機視覺模型（Ollama）判同一批照片，和 CLIP 結果並排比較。

不花 API 費用。結果另存 vlm_tags 表，不覆蓋原本標籤，也不寫回雲端。
可中斷，再跑一次會接續。

用法（先跑過 tag_local；Ollama 要開著）：
  ollama pull qwen3-vl:8b
  python3 -m scripts.tag_vlm --limit 20    # 先看速度
  python3 -m scripts.tag_vlm               # CLIP 判過的全部
看結果：open data/cloud_mirror/compare.html
"""
import argparse
import base64
import html
import io
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request

from scripts.tag_local import (DB_PATH, FIELDS, IMG_DIR, LABELS, SINGLE, STYLE_GROUPS,
                               TBC, find_images)

OLLAMA_URL = "http://127.0.0.1:11434"
MODEL = "qwen3-vl:8b"
COMPARE_PATH = IMG_DIR / "compare.html"

OPTIONS = {f: [o for o in opts if o != TBC] + [TBC] for f, (_, opts) in SINGLE.items()}
STYLES = [t for _, opts in STYLE_GROUPS for t in opts if t != "無"]
SCHEMA = {
    "type": "object",
    "properties": {
        **{f: {"type": "string", "enum": v} for f, v in OPTIONS.items()},
        "style_tags": {"type": "array", "items": {"type": "string", "enum": STYLES}, "maxItems": 3},
    },
    "required": FIELDS,
}
PROMPT = f"""你是珠寶照片標籤員。看圖回答，只能使用提供的選項。
- category：品項。耳釘是貼耳的小款，耳環是垂墜或圈形。
- color：主石顏色，看寶石本身，不要把金屬或背景的顏色算進去。
- stone_shape：主石外輪廓，不是外圍鑲框的形狀。沒有單一主石選「其他」。
- facet_type：主石有切割面是「刻面」，圓弧光滑是「蛋面」。
- metal_color：金屬外觀顏色。
- style_tags：最明顯的 1～3 個款式特徵，看不到的不要選。
看不清楚的欄位選「{TBC}」。
選項：{json.dumps({**OPTIONS, "style_tags": STYLES}, ensure_ascii=False)}"""


def encode_image(path):
    """縮到長邊 768 的 JPEG，加快推論。沒有 Pillow 就送原檔。"""
    try:
        from PIL import Image
        img = Image.open(path).convert("RGB")
        img.thumbnail((768, 768))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=90)
        data = buf.getvalue()
    except Exception:
        data = path.read_bytes()
    return base64.b64encode(data).decode()


def clean(raw):
    """只收規範內的詞；其他一律「待確認」或丟掉。"""
    out = {f: raw.get(f) if raw.get(f) in OPTIONS[f] else TBC for f in OPTIONS}
    tags = raw.get("style_tags") or []
    out["style_tags"] = ",".join([t for t in dict.fromkeys(tags) if t in STYLES][:3])
    return out


def ask(url, model, path):
    body = json.dumps({
        "model": model, "stream": False, "think": False, "format": SCHEMA,
        "options": {"temperature": 0},
        "messages": [{"role": "user", "content": PROMPT, "images": [encode_image(path)]}],
    }).encode()
    req = urllib.request.Request(f"{url}/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as resp:
        return clean(json.loads(json.loads(resp.read())["message"]["content"]))


def write_compare(conn, images, ids):
    cards = []
    for pid in ids:
        old = conn.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
        clip = dict(conn.execute("SELECT field, value FROM ai_tags WHERE photo_id=?", (pid,)))
        vlm = dict(conn.execute("SELECT field, value FROM vlm_tags WHERE photo_id=?", (pid,)))
        if not old or not vlm or pid not in images:
            continue
        lines = "".join(
            f"<tr><th>{LABELS[f]}</th><td>{html.escape(old[f] or '—')}</td>"
            f"<td>{html.escape(clip.get(f) or '—')}</td><td>{html.escape(vlm.get(f) or '—')}</td></tr>"
            for f in FIELDS)
        src = images[pid].relative_to(IMG_DIR).as_posix()
        cards.append(f"<figure><img src='{src}' loading='lazy'><figcaption>#{pid}</figcaption>"
                     f"<table><tr><th></th><td>原本</td><td>CLIP</td><td>視覺模型</td></tr>{lines}</table></figure>")
    COMPARE_PATH.write_text(
        "<!doctype html><meta charset='utf-8'><title>模型比較</title><style>"
        "body{background:#FBFBFC;color:#26262b;font-family:'Noto Sans TC',sans-serif;margin:24px}"
        "main{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:16px}"
        "figure{margin:0;break-inside:avoid;border:1px solid #e4e4ea;border-radius:8px;padding:10px}"
        "img{width:100%;aspect-ratio:1;object-fit:contain}table{width:100%;font-size:13px}"
        "th{text-align:left;font-weight:500}td:last-child{color:#0f52ba;font-weight:700}"
        "figcaption{font-family:'Space Mono',monospace;font-size:12px}</style>"
        f"<h1>原本／CLIP／視覺模型（{len(cards)} 張）</h1><main>{''.join(cards)}</main>",
        encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="本機視覺模型補標籤")
    ap.add_argument("--limit", type=int, default=0, help="最多判 N 張（0=CLIP 判過的全部）")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--url", default=OLLAMA_URL)
    args = ap.parse_args()

    if not DB_PATH.exists():
        sys.exit("找不到 db/cloud_mirror.sqlite，請先跑下載和 tag_local")
    conn = sqlite3.connect(str(DB_PATH), timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE IF NOT EXISTS vlm_tags (photo_id INTEGER, field TEXT, value TEXT, "
                 "model TEXT, PRIMARY KEY (photo_id, field))")
    images = find_images()
    ids = [r[0] for r in conn.execute("SELECT DISTINCT photo_id FROM ai_tags ORDER BY photo_id")]
    if args.limit:
        ids = ids[:args.limit]
    done = {r[0] for r in conn.execute("SELECT DISTINCT photo_id FROM vlm_tags WHERE model=?", (args.model,))}
    todo = [i for i in ids if i in images and i not in done]
    print(f"這次要判 {len(todo)} 張（模型 {args.model}）")

    failed, start = 0, time.time()
    for n, pid in enumerate(todo, 1):
        try:
            result = ask(args.url, args.model, images[pid])
        except urllib.error.HTTPError as e:
            sys.exit(f"Ollama 回應錯誤 {e.code}：{e.read().decode()[:200]}")
        except urllib.error.URLError as e:
            sys.exit(f"連不到 Ollama（{e.reason}），請先打開 Ollama 程式")
        except Exception as e:
            failed += 1
            if failed <= 5:
                print(f"  id={pid} 失敗：{e}")
            continue
        with conn:
            conn.executemany("INSERT OR REPLACE INTO vlm_tags VALUES (?,?,?,?)",
                             [(pid, f, v, args.model) for f, v in result.items()])
        if n % 10 == 0 or n == len(todo):
            print(f"  [{n}/{len(todo)}] 平均每張 {(time.time() - start) / n:.1f} 秒", flush=True)

    write_compare(conn, images, ids)
    conn.close()
    print(f"\n完成（失敗 {failed} 張）。比較頁：{COMPARE_PATH}")


if __name__ == "__main__":
    main()
