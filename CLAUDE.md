# ai-photo-pick — 開發指引

## 環境

- **Mac Mini M4**，系統 Python 3.9（CommandLineTools）
- 指令用 `python3`（不是 `python`）
- 套件裝在 `/Users/vitomini/Library/Python/3.9/lib/python/site-packages/`
- **numpy 必須鎖在 1.x**（`numpy<2`），2.0 與 torchvision 不相容

## 匯入照片（完整流程）

```bash
# 1. 把照片放進 data/01_unsorted/（子資料夾都可以）
# 2. 執行（會自動處理 + 補標籤 + 刪空資料夾）
python3 -m scripts.02_migrate      # 每次 git pull 後先跑（補欄位，可重複執行）
python3 -m scripts.full_ingest     # 一鍵匯入
```

`full_ingest.py` 做三件事：
1. 批次 CLIP 分析 → 寫入 SQLite + ChromaDB（成功後刪來源檔）
2. 刪除 01_unsorted/ 內的空資料夾
3. 補填舊照片缺少的標籤（gemstone / metal_color / setting_amount / craft_complexity）

## 資料庫欄位對照

CLIP 分類的維度，全部存進 SQLite `photos` 表。**2026-12 起 category/color/stone_shape 的標籤用詞改採《標籤整理規範.md》的新taxonomy**（完整規範、欄位對照、新增欄位見該檔案）：

| 欄位 | 說明 | 選項 |
|---|---|---|
| category | 品項 | 戒指/手鍊/項鍊/耳釘/耳環/胸針/其他/待確認 |
| color | 主石顏色 | 紅色/粉紅色/橙色/黃色/黃綠色/綠色/藍綠色/淺藍色/藍色/紫色/灰色/無色／白色/七彩/其他/待確認 |
| gemstone | 寶石來源名稱 | 鑽石/紅寶石/藍寶石… 共18種（未經確認不當鑑定結果） |
| stone_shape | 主石形狀 | 圓形/橢圓形/長方形/枕形/正方形/水滴形/愛心形/馬眼形/三角形/六邊形/其他/待確認 |
| stone_size | 大小 | 1克拉以內 → 10克拉以上 |
| material | 材質 | 925銀/18K黃金/18K白金/18K玫瑰金/鉑金/其他 |
| metal_color | 金屬顏色 | 黃金色/白金色/玫瑰金色/其他/待確認 |
| style | 鑽石量 | 無鑽/簡約/輕奢/奢華 |
| setting_amount | 配石量 | 少/正常/多 |
| craft_complexity | 複雜度 | 極簡/普通/複雜/極複雜 |
| price_band | 價格區間 | 入門/中階/高階/奢華/頂級 |
| photo_type | 白底／情境 | 白底/情境（原本叫「去背」，2026-12 改名「白底」） |
| image_source_type | 圖片類型 | 原圖/AI換石示意圖（新增，舊資料預設「原圖」） |
| parent_code | 母款編號 | 同一設計的不同石色/示意圖共用；不確定先留空（新增） |
| style_tags | 款式特徵 | 鑲嵌/戒臂/造型/風格四類標籤，逗號分隔，選最明顯 1~3 個（新增） |
| facet_type | 石面 | 刻面/蛋面/其他/待確認（新增） |
| metal_material | 金屬材質／成色 | 例如 925銀、18K金；有可靠資料才填（新增） |
| side_stone_material | 配石材質 | 有可靠資料才填，不因白色就認定鑽石（新增） |
| source_url | 原圖來源 | 原始檔位置、來源連結或提供者（新增） |
| notes | 備註 | 特殊需求、限制或待確認事項（新增） |

## 已知注意事項

- `diamond_status`：schema 有此欄，但 CLIP 不自動填，需手動標記
- `price_estimate_low/high`：保留欄位，目前不自動填
- `metal_color / setting_amount / craft_complexity / price_band / photo_type` 只存 label，不存 confidence
- `photo_type` 用 CLIP 語意判斷（prompts.json 有定義），新圖匯入自動分類，舊圖補跑 `python3 -m scripts.classify_photo_type`
- `parent_code / style_tags / facet_type / metal_material / side_stone_material / source_url / notes` 目前沒有自動分類，需要團隊人工整理（詳見《標籤整理規範.md》）
- UI 預設只顯示「去背」照片，篩選列點「照片類型」可切換為「情境」或全部

## 情境照浮水印/他牌文字偵測（Gemini，匯入時自動刪）

情境照常夾帶別家浮水印/品牌名/文字。`full_ingest` 內建 STEP 5：每次匯入會用
Gemini 檢查**新的情境照**，偵測到任何文字/浮水印/他牌名/logo 就**直接刪除**
（連原圖+縮圖+向量一起移除，不進相簿），乾淨的標記 `watermark_flag=0`（已檢查）。

- 需要 `GEMINI_API_KEY`（在 .env，與分類同一把）
- 只檢查 `photo_type='情境'` 且 `watermark_flag IS NULL` 的新照片；去背照不檢查
- 偵測邏輯在 `scripts/detect_watermark.py`（可單獨測：`python3 -m scripts.detect_watermark <圖>`）
- 偵測是「有任何可見文字就刪」較寬鬆；若怕誤刪可改嚴 `detect_watermark.py` 的提示詞

## 驗證 DB 是否完整

```bash
python3 -c "
import sqlite3
conn = sqlite3.connect('db/jewelry.sqlite')
total    = conn.execute('SELECT COUNT(*) FROM photos').fetchone()[0]
has_gem  = conn.execute('SELECT COUNT(*) FROM photos WHERE gemstone IS NOT NULL').fetchone()[0]
no_gem   = conn.execute('SELECT COUNT(*) FROM photos WHERE gemstone IS NULL').fetchone()[0]
print(f'總照片數: {total}，有寶石標籤: {has_gem}，缺: {no_gem}')
conn.close()
"
```

## 啟動伺服器

```bash
python3 -m uvicorn api.main:app --host 0.0.0.0 --port 8000
```

## 重要：更新代碼後

```bash
git pull
python3 -m scripts.02_migrate   # 若有新欄位
# 重啟 uvicorn
pkill -f "uvicorn api.main:app"
python3 -m uvicorn api.main:app --host 0.0.0.0 --port 8000 &
```
