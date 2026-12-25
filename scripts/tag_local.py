"""tag_local.py — 用本機 CLIP 照《標籤整理規範.md》替下載回來的照片補標籤。

不花 API 費用。AI 結果另存在 ai_tags 表，不覆蓋原本標籤，也不寫回雲端。
母款編號、金屬材質、配石材質不由 AI 判斷。可中斷，再跑一次會接續。

用法（需先跑 download_from_cloud，下載進行中也可以跑）：
  python3 -m scripts.tag_local --limit 200   # 隨機抽 200 張試跑
  python3 -m scripts.tag_local               # 全部已下載的照片
看結果：open data/cloud_mirror/review.html
"""
import argparse
import html
import random
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMG_DIR = ROOT / "data" / "cloud_mirror"
DB_PATH = ROOT / "db" / "cloud_mirror.sqlite"
REVIEW_PATH = IMG_DIR / "review.html"
TBC = "待確認"
P = "a jewelry product photo, "

# 單選欄位：信心低於門檻就填「待確認」
SINGLE = {
    "category": (0.50, {
        "戒指": "a finger ring", "項鍊": "a necklace or a pendant with a bail",
        "耳釘": "a pair of small stud earrings", "耳環": "a pair of long dangling or hoop earrings",
        "手鍊": "a bracelet or bangle", "胸針": "a brooch", "其他": "a hair accessory",
    }),
    "color": (0.40, {
        "紅色": "with a red main gemstone", "粉紅色": "with a pink main gemstone",
        "橙色": "with an orange main gemstone", "黃色": "with a yellow main gemstone",
        "黃綠色": "with a yellowish green peridot main gemstone", "綠色": "with a green main gemstone",
        "藍綠色": "with a teal blue-green main gemstone", "淺藍色": "with a pale light blue main gemstone",
        "藍色": "with a deep blue main gemstone", "紫色": "with a purple main gemstone",
        "灰色": "with a grey main gemstone", "無色／白色": "with a colorless or white main gemstone",
        "七彩": "with an opal, moonstone or multicolor gemstones",
    }),
    "stone_shape": (0.35, {
        "圓形": "with a round main gemstone", "橢圓形": "with an oval main gemstone",
        "長方形": "with a rectangular emerald cut main gemstone", "枕形": "with a cushion cut main gemstone",
        "正方形": "with a square main gemstone", "水滴形": "with a teardrop pear shaped main gemstone",
        "愛心形": "with a heart shaped main gemstone", "馬眼形": "with a pointed marquise main gemstone",
        "三角形": "with a triangular main gemstone", "六邊形": "with a hexagonal main gemstone",
        "其他": "with no single main gemstone",
    }),
    "facet_type": (0.70, {
        "刻面": "with a faceted gemstone that has sparkling flat facets",
        "蛋面": "with a smooth domed cabochon gemstone without facets",
    }),
    "metal_color": (0.55, {
        "黃金色": "with yellow gold colored metal", "白金色": "with silver white colored metal",
        "玫瑰金色": "with pink rose gold colored metal",
    }),
}

# 款式特徵：每組最多挑一個，「無」勝出就不貼；全部最多 3 個
STYLE_GROUPS = [
    ("鑲嵌", {
        "單石": "a solitaire with one stone and no accent stones",
        "圍鑲": "a main stone surrounded by a single halo of small stones",
        "雙圈圍鑲": "a main stone surrounded by a double halo of small stones",
        "配側石": "a main stone with larger side stones on both sides",
        "多石群鑲": "a cluster of many stones set together",
        "包鑲": "a stone held by a smooth metal bezel rim",
    }),
    ("戒臂吊頭", {
        "光面戒臂": "a ring with a plain smooth metal band", "分岔戒臂": "a ring with a split shank",
        "配石戒臂": "a ring band set with small stones", "開口戒": "an open adjustable ring with a gap",
        "長吊頭": "a pendant with a long decorative bail", "無": "jewelry seen from the front",
    }),
    ("造型", {
        "花朵": "a flower shaped design", "葉片": "a leaf shaped design", "藤蔓": "a twisting vine design",
        "蝴蝶結": "a bow or ribbon design", "捲紋": "a scroll filigree design",
        "幾何": "a geometric angular design", "流線": "a flowing curved line design",
        "鏤空": "an openwork cut-out metal design", "無": "a plain design without any motif",
    }),
    ("風格", {
        "簡約": "a minimalist simple style", "復古": "a vintage antique style",
        "華麗": "an opulent luxurious style", "甜美": "a sweet cute style", "現代": "a sleek modern style",
    }),
]
STYLE_MIN = 0.35
FIELDS = list(SINGLE) + ["style_tags"]
LABELS = {"category": "品類", "color": "主石顏色", "stone_shape": "主石形狀",
          "facet_type": "石面", "metal_color": "金屬顏色", "style_tags": "款式特徵"}


def judge(score):
    """score(prompts) 回傳各 prompt 的機率；這裡把機率換成標籤。"""
    out = {}
    for field, (threshold, options) in SINGLE.items():
        probs = score([P + p for p in options.values()])
        best = max(range(len(probs)), key=probs.__getitem__)
        out[field] = (list(options)[best] if probs[best] >= threshold else TBC, probs[best])
    tags = []
    for _, options in STYLE_GROUPS:
        probs = score([P + p for p in options.values()])
        best = max(range(len(probs)), key=probs.__getitem__)
        label = list(options)[best]
        if label != "無" and probs[best] >= STYLE_MIN:
            tags.append((probs[best], label))
    if out["category"][0] != "戒指":
        tags = [t for t in tags if t[1] not in ("光面戒臂", "分岔戒臂", "配石戒臂", "開口戒")]
    tags = sorted(tags, reverse=True)[:3]
    out["style_tags"] = (",".join(t for _, t in tags), min((p for p, _ in tags), default=0.0))
    return out


def clip_scorer():
    """回傳 make(image_path) -> score(prompts)。"""
    import torch
    from PIL import Image
    from scripts.classify import load_model

    model, preprocess, tokenizer, logit_scale = load_model()
    device = next(model.parameters()).device
    cache = {}

    def make(path):
        with torch.no_grad():
            img = model.encode_image(preprocess(Image.open(path).convert("RGB")).unsqueeze(0).to(device))
            img /= img.norm(dim=-1, keepdim=True)

        def score(prompts):
            key = tuple(prompts)
            if key not in cache:
                with torch.no_grad():
                    text = model.encode_text(tokenizer(prompts).to(device))
                    cache[key] = text / text.norm(dim=-1, keepdim=True)
            return (img @ cache[key].T * logit_scale).softmax(dim=-1)[0].cpu().tolist()

        return score

    return make


def find_images():
    return {int(p.stem): p for p in IMG_DIR.glob("*/*")
            if p.stem.isdigit() and p.suffix != ".part"}


def write_review(conn, images, ids):
    rows = []
    for pid in ids:
        old = conn.execute("SELECT * FROM photos WHERE id=?", (pid,)).fetchone()
        ai = {r["field"]: (r["value"], r["confidence"]) for r in
              conn.execute("SELECT * FROM ai_tags WHERE photo_id=?", (pid,))}
        if not old or pid not in images or not ai:
            continue
        lines = []
        for f in FIELDS:
            value, conf = ai.get(f, ("", 0))
            before = old[f] or "—"
            mark = ' class="diff"' if old[f] and old[f] != value else ""
            lines.append(f"<tr><th>{LABELS[f]}</th><td>{html.escape(before)}</td>"
                         f"<td{mark}>{html.escape(value or '—')}</td><td class='n'>{conf:.2f}</td></tr>")
        src = images[pid].relative_to(IMG_DIR).as_posix()
        rows.append(f"<figure><img src='{src}' loading='lazy'><figcaption>#{pid}</figcaption>"
                    f"<table><tr><th></th><td>原本</td><td>AI</td><td></td></tr>{''.join(lines)}</table></figure>")
    REVIEW_PATH.write_text(
        "<!doctype html><meta charset='utf-8'><title>AI 補標抽查</title><style>"
        "body{background:#FBFBFC;color:#26262b;font-family:'Noto Sans TC',sans-serif;margin:24px}"
        "main{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:16px}"
        "figure{margin:0;break-inside:avoid;border:1px solid #e4e4ea;border-radius:8px;padding:10px}"
        "img{width:100%;aspect-ratio:1;object-fit:contain}table{width:100%;font-size:13px}"
        "th{text-align:left;font-weight:500}.diff{color:#9b111e;font-weight:700}"
        ".n,figcaption{font-family:'Space Mono',monospace;font-size:12px}</style>"
        f"<h1>AI 補標抽查（{len(rows)} 張）</h1><p>紅字＝和原本標籤不同</p><main>{''.join(rows)}</main>",
        encoding="utf-8",
    )


def run(make_score, limit=0):
    if not DB_PATH.exists():
        sys.exit("找不到 db/cloud_mirror.sqlite，請先跑 python3 -m scripts.download_from_cloud")
    conn = sqlite3.connect(str(DB_PATH), timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE IF NOT EXISTS ai_tags (photo_id INTEGER, field TEXT, value TEXT, "
                 "confidence REAL, PRIMARY KEY (photo_id, field))")
    images = find_images()
    ids = sorted(images)
    if limit:
        ids = sorted(random.Random(1).sample(ids, min(limit, len(ids))))
    done = {r[0] for r in conn.execute("SELECT DISTINCT photo_id FROM ai_tags")}
    todo = [i for i in ids if i not in done]
    print(f"已下載 {len(images)} 張，這次要判 {len(todo)} 張")

    make = make_score() if todo else None
    failed = 0
    for n, pid in enumerate(todo, 1):
        try:
            result = judge(make(images[pid]))
        except Exception as e:
            failed += 1
            if failed <= 5:
                print(f"  id={pid} 失敗：{e}")
            continue
        with conn:
            conn.executemany("INSERT OR REPLACE INTO ai_tags VALUES (?,?,?,?)",
                             [(pid, f, v, round(c, 4)) for f, (v, c) in result.items()])
        if n % 100 == 0 or n == len(todo):
            print(f"  [{n}/{len(todo)}]", flush=True)

    write_review(conn, images, ids[:500])
    conn.close()
    print(f"\n完成（失敗 {failed} 張）。抽查頁：{REVIEW_PATH}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="本機 CLIP 補標籤")
    ap.add_argument("--limit", type=int, default=0, help="隨機抽 N 張（0=全部已下載）")
    run(clip_scorer, ap.parse_args().limit)
