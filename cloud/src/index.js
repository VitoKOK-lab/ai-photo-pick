// ai-photo-pick — 審美資料庫：客人公開瀏覽＋收藏款式，老闆後台看收藏統計
// 已經不需要人工審片了，上傳一律直接「已留」；/review.html 是舊的人工審片工具，保留但不再是首頁
// D1: photos 表（+ favorites 收藏表、settings 設定表）；R2: 原圖存放

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET,POST,DELETE,OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type",
};

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", ...CORS },
  });
}

function extOf(name, fallback = "jpg") {
  const m = /\.([a-zA-Z0-9]+)$/.exec(name || "");
  return (m ? m[1] : fallback).toLowerCase();
}

function contentTypeFor(ext) {
  const map = { jpg: "image/jpeg", jpeg: "image/jpeg", png: "image/png", webp: "image/webp", heic: "image/heic" };
  return map[ext] || "application/octet-stream";
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const { pathname } = url;

    if (request.method === "OPTIONS") {
      return new Response(null, { headers: CORS });
    }

    try {
      // ── 統計：待審 / 已留 / 已刪總數（刪除是硬刪，不留紀錄，所以只有 pending/kept 計數有意義）──
      if (pathname === "/api/stats" && request.method === "GET") {
        const row = await env.DB.prepare(
          `SELECT
             SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending,
             SUM(CASE WHEN status='kept'    THEN 1 ELSE 0 END) AS kept,
             COUNT(*) AS total
           FROM photos`
        ).first();
        return json({
          pending: row.pending || 0,
          kept: row.kept || 0,
          total: row.total || 0,
        });
      }

      // ── 審片佇列／客人瀏覽清單：status=pending 給審片用，status=kept 給客人瀏覽用
      //    可選加 category/color/gemstone/stone_shape/photo_type 篩選，after_id 做翻頁；
      //    可選帶 exclude_seen_by=訪客名字：這個人已經收藏過或跳過的款式不會再出現 ──
      if (pathname === "/api/photos" && request.method === "GET") {
        const status = url.searchParams.get("status") || "pending";
        const limit = Math.min(parseInt(url.searchParams.get("limit") || "60", 10) || 60, 200);
        const order = url.searchParams.get("order") === "random" ? "RANDOM()" : "id ASC";
        const afterId = parseInt(url.searchParams.get("after_id") || "0", 10) || 0;
        const excludeSeenBy = String(url.searchParams.get("exclude_seen_by") || "").trim();

        const conds = ["status = ?"];
        const binds = [status];
        for (const col of ["category", "color", "gemstone", "stone_shape", "photo_type", "image_source_type", "parent_code"]) {
          const v = url.searchParams.get(col);
          if (v) { conds.push(`${col} = ?`); binds.push(v); }
        }
        if (afterId) { conds.push("id > ?"); binds.push(afterId); }
        if (excludeSeenBy) {
          conds.push(
            `id NOT IN (SELECT photo_id FROM favorites WHERE visitor_name = ?
                        UNION SELECT photo_id FROM skips WHERE visitor_name = ?)`
          );
          binds.push(excludeSeenBy, excludeSeenBy);
        }
        binds.push(limit);

        const { results } = await env.DB.prepare(
          `SELECT id, filename, status, category, gemstone, style, photo_type, color, stone_shape,
                  parent_code, style_tags, image_source_type, facet_type, metal_color,
                  metal_material, side_stone_material, source_url, notes, created_at
           FROM photos WHERE ${conds.join(" AND ")} ORDER BY ${order} LIMIT ?`
        ).bind(...binds).all();
        return json({
          photos: results.map((p) => ({ ...p, image_url: `/api/image/${p.id}` })),
        });
      }

      // ── 快選卡片「跳過」：記錄這個訪客看過但沒收藏，以後不會再出現給他 ──
      if (pathname === "/api/skips" && request.method === "POST") {
        const body = await request.json().catch(() => ({}));
        const photoId = parseInt(body.photo_id, 10);
        const name = String(body.name || "").trim().slice(0, 40);
        if (!photoId || !name) return json({ error: "缺少 photo_id 或 name" }, 400);
        await env.DB.prepare(
          `INSERT INTO skips (photo_id, visitor_name) VALUES (?, ?) ON CONFLICT(photo_id, visitor_name) DO NOTHING`
        ).bind(photoId, name).run();
        return json({ ok: true });
      }

      // ── 重置：清掉這個訪客的「跳過」紀錄，之前看過沒收藏的款式會重新出現（收藏不受影響）──
      if (pathname === "/api/skips/reset" && request.method === "POST") {
        const body = await request.json().catch(() => ({}));
        const name = String(body.name || "").trim().slice(0, 40);
        if (!name) return json({ error: "缺少 name" }, 400);
        const r = await env.DB.prepare(`DELETE FROM skips WHERE visitor_name = ?`).bind(name).run();
        return json({ ok: true, deleted: r.meta.changes });
      }

      // ── 客人瀏覽頁用：目前「已留」照片裡實際出現過哪些分類/顏色/寶石/形狀可選 ──
      if (pathname === "/api/filters" && request.method === "GET") {
        const status = url.searchParams.get("status") || "kept";
        const out = {};
        for (const col of ["category", "color", "gemstone", "stone_shape"]) {
          const { results } = await env.DB.prepare(
            `SELECT ${col} AS v, COUNT(*) AS cnt FROM photos
             WHERE status = ? AND ${col} IS NOT NULL AND ${col} != ''
             GROUP BY ${col} ORDER BY ${col}`
          ).bind(status).all();
          out[col] = results.map((r) => ({ value: r.v, count: r.cnt }));
        }
        return json(out);
      }

      // ── 收藏：同一個訪客名字對同一張照片按一次＝收藏，再按一次＝取消 ──
      if (pathname === "/api/favorites" && request.method === "POST") {
        const body = await request.json().catch(() => ({}));
        const photoId = parseInt(body.photo_id, 10);
        const name = String(body.name || "").trim().slice(0, 40);
        if (!photoId || !name) return json({ error: "缺少 photo_id 或 name" }, 400);

        const existing = await env.DB.prepare(
          `SELECT id FROM favorites WHERE photo_id = ? AND visitor_name = ?`
        ).bind(photoId, name).first();

        let favorited;
        if (existing) {
          await env.DB.prepare(`DELETE FROM favorites WHERE id = ?`).bind(existing.id).run();
          favorited = false;
        } else {
          await env.DB.prepare(
            `INSERT INTO favorites (photo_id, visitor_name) VALUES (?, ?)`
          ).bind(photoId, name).run();
          favorited = true;
        }
        const row = await env.DB.prepare(
          `SELECT COUNT(*) AS c FROM favorites WHERE photo_id = ?`
        ).bind(photoId).first();
        return json({ favorited, count: row.c });
      }

      // ── 某個訪客收藏了哪些照片（「我的收藏」分頁用）──
      if (pathname === "/api/favorites" && request.method === "GET") {
        const name = String(url.searchParams.get("name") || "").trim();
        if (!name) return json({ favorites: [] });
        const { results } = await env.DB.prepare(
          `SELECT p.id, p.filename, p.category, p.gemstone, p.style, p.color, p.stone_shape, f.created_at AS favorited_at
           FROM favorites f JOIN photos p ON p.id = f.photo_id
           WHERE f.visitor_name = ? ORDER BY f.created_at DESC`
        ).bind(name).all();
        return json({
          favorites: results.map((p) => ({ ...p, image_url: `/api/image/${p.id}` })),
        });
      }

      // ── 後台密碼是否已經設定過（還沒設定過的話，前台要顯示「設定密碼」而不是「登入」）──
      if (pathname === "/api/admin/has-password" && request.method === "GET") {
        const row = await env.DB.prepare(`SELECT value FROM settings WHERE key = 'admin_password'`).first();
        return json({ hasPassword: !!(row && row.value) });
      }

      // ── 第一次設定後台密碼（還沒設定過才能用這個；已經有密碼了要用下面的「修改密碼」）──
      if (pathname === "/api/admin/set-password" && request.method === "POST") {
        const body = await request.json().catch(() => ({}));
        const newPw = String(body.password || "");
        if (newPw.length < 4) return json({ error: "密碼至少需要 4 碼" }, 400);
        const row = await env.DB.prepare(`SELECT value FROM settings WHERE key = 'admin_password'`).first();
        if (row && row.value) return json({ error: "密碼已經設定過了，請用修改密碼的功能" }, 409);
        await env.DB.prepare(
          `INSERT INTO settings (key, value) VALUES ('admin_password', ?)`
        ).bind(newPw).run();
        return json({ ok: true });
      }

      // ── 修改已存在的後台密碼（要先輸入對目前密碼）──
      if (pathname === "/api/admin/change-password" && request.method === "POST") {
        const body = await request.json().catch(() => ({}));
        const oldPw = String(body.old_password || "");
        const newPw = String(body.new_password || "");
        if (newPw.length < 4) return json({ error: "新密碼至少需要 4 碼" }, 400);
        const row = await env.DB.prepare(`SELECT value FROM settings WHERE key = 'admin_password'`).first();
        if (!row || !row.value || row.value !== oldPw) return json({ error: "目前密碼錯誤" }, 401);
        await env.DB.prepare(
          `UPDATE settings SET value = ? WHERE key = 'admin_password'`
        ).bind(newPw).run();
        return json({ ok: true });
      }

      // ── 老闆後台：客人收藏統計（需要密碼）──
      if (pathname === "/api/admin/stats" && request.method === "GET") {
        const pw = url.searchParams.get("password") || request.headers.get("x-admin-password") || "";
        const row = await env.DB.prepare(`SELECT value FROM settings WHERE key = 'admin_password'`).first();
        if (!row || !row.value || pw !== row.value) {
          return json({ error: "密碼錯誤" }, 401);
        }
        const totals = await env.DB.prepare(
          `SELECT COUNT(*) AS totalFavorites,
                  COUNT(DISTINCT visitor_name) AS totalVisitors,
                  COUNT(DISTINCT photo_id) AS totalPhotos
           FROM favorites`
        ).first();
        const uploadTotals = await env.DB.prepare(
          `SELECT COUNT(*) AS totalUploads, COUNT(DISTINCT uploaded_by) AS totalUploaders
           FROM photos WHERE status = 'personal'`
        ).first();
        const { results: recentUploads } = await env.DB.prepare(
          `SELECT id, filename, uploaded_by, created_at FROM photos
           WHERE status = 'personal' ORDER BY created_at DESC LIMIT 100`
        ).all();
        const { results: top } = await env.DB.prepare(
          `SELECT p.id, p.filename, p.category, p.gemstone, p.color, p.stone_shape, COUNT(f.id) AS cnt
           FROM favorites f JOIN photos p ON p.id = f.photo_id
           GROUP BY f.photo_id ORDER BY cnt DESC LIMIT 60`
        ).all();
        const byCol = async (col) => {
          const { results } = await env.DB.prepare(
            `SELECT p.${col} AS key, COUNT(*) AS cnt FROM favorites f JOIN photos p ON p.id = f.photo_id
             WHERE p.${col} IS NOT NULL AND p.${col} != '' GROUP BY p.${col} ORDER BY cnt DESC`
          ).all();
          return results;
        };
        const [byCategory, byColor, byGemstone, byShape] = await Promise.all([
          byCol("category"), byCol("color"), byCol("gemstone"), byCol("stone_shape"),
        ]);
        const { results: byVisitor } = await env.DB.prepare(
          `SELECT visitor_name, COUNT(*) AS cnt FROM favorites GROUP BY visitor_name ORDER BY cnt DESC LIMIT 60`
        ).all();
        return json({
          totals: { ...totals, ...uploadTotals },
          top: top.map((p) => ({ ...p, image_url: `/api/image/${p.id}` })),
          byCategory, byColor, byGemstone, byShape, byVisitor,
          recentUploads: recentUploads.map((p) => ({ ...p, image_url: `/api/image/${p.id}` })),
        });
      }

      // ── 留下這張：移出審片佇列 ──
      const keepMatch = pathname.match(/^\/api\/photos\/(\d+)\/keep$/);
      if (keepMatch && request.method === "POST") {
        const id = keepMatch[1];
        const r = await env.DB.prepare(
          `UPDATE photos SET status='kept', decided_at=CURRENT_TIMESTAMP WHERE id=?`
        ).bind(id).run();
        if (!r.meta.changes) return json({ error: "Photo not found" }, 404);
        return json({ kept: Number(id) });
      }

      // ── 真刪除：R2 物件 + D1 資料列都刪掉 ──
      const delMatch = pathname.match(/^\/api\/photos\/(\d+)$/);
      if (delMatch && request.method === "DELETE") {
        const id = delMatch[1];
        const row = await env.DB.prepare(`SELECT r2_key FROM photos WHERE id=?`).bind(id).first();
        if (!row) return json({ error: "Photo not found" }, 404);
        await env.IMAGES.delete(row.r2_key);
        await env.DB.prepare(`DELETE FROM photos WHERE id=?`).bind(id).run();
        await env.DB.prepare(`DELETE FROM favorites WHERE photo_id=?`).bind(id).run();
        await env.DB.prepare(`DELETE FROM skips WHERE photo_id=?`).bind(id).run();
        return json({ deleted: Number(id) });
      }

      // ── 上傳新照片（可一次多檔，multipart/form-data，field name: file）
      //    可選帶入既有標籤（category/color/gemstone/style/photo_type/stone_shape），搬遷舊照片時沿用；
      //    已經不做人工審片了，所有上傳一律直接算「已留」，客人馬上就看得到；
      //    可選帶 status=pending 才會丟進審片佇列（保留給 /review.html 這個舊工具用）──
      if (pathname === "/api/photos" && request.method === "POST") {
        const form = await request.formData();
        const files = form.getAll("file").filter((f) => f && typeof f.arrayBuffer === "function");
        if (files.length === 0) return json({ error: "沒有收到檔案" }, 400);
        const category = form.get("category") || null;
        const color = form.get("color") || null;
        const gemstone = form.get("gemstone") || null;
        const style = form.get("style") || null;
        const photoType = form.get("photo_type") || null;
        const stoneShape = form.get("stone_shape") || null;
        const parentCode = form.get("parent_code") || null;
        const styleTags = form.get("style_tags") || null;
        const imageSourceType = form.get("image_source_type") || null;
        const facetType = form.get("facet_type") || null;
        const metalColor = form.get("metal_color") || null;
        const metalMaterial = form.get("metal_material") || null;
        const sideStoneMaterial = form.get("side_stone_material") || null;
        const sourceUrl = form.get("source_url") || null;
        const notes = form.get("notes") || null;
        const uploadedBy = String(form.get("uploaded_by") || "").trim().slice(0, 40) || null;
        const status = uploadedBy ? "personal" : (form.get("status") === "pending" ? "pending" : "kept");

        // 客人自己上傳（個人收集用）：一人一天最多 5 張 ──
        let remainingToday = Infinity;
        if (uploadedBy) {
          const row = await env.DB.prepare(
            `SELECT COUNT(*) AS c FROM photos
             WHERE uploaded_by = ? AND status = 'personal' AND date(created_at) = date('now')`
          ).bind(uploadedBy).first();
          remainingToday = Math.max(0, 5 - (row.c || 0));
        }

        const added = [];
        const skipped = [];
        const limited = [];
        for (const file of files) {
          if (uploadedBy && remainingToday <= 0) {
            limited.push({ filename: file.name || "" });
            continue;
          }

          const buf = await file.arrayBuffer();
          const hashBuf = await crypto.subtle.digest("SHA-256", buf);
          const hash = [...new Uint8Array(hashBuf)].map((b) => b.toString(16).padStart(2, "0")).join("");

          // 內容已存在（不論檔名），跳過不重複上傳，但順便把這次帶來、舊紀錄還缺的欄位補上 ──
          const dup = await env.DB.prepare(`SELECT id FROM photos WHERE file_hash = ?`).bind(hash).first();
          if (dup) {
            await env.DB.prepare(
              `UPDATE photos SET
                 category = COALESCE(category, ?), color = COALESCE(color, ?),
                 gemstone = COALESCE(gemstone, ?), style = COALESCE(style, ?),
                 photo_type = COALESCE(photo_type, ?), stone_shape = COALESCE(stone_shape, ?),
                 parent_code = COALESCE(parent_code, ?), style_tags = COALESCE(style_tags, ?),
                 image_source_type = COALESCE(image_source_type, ?), facet_type = COALESCE(facet_type, ?),
                 metal_color = COALESCE(metal_color, ?), metal_material = COALESCE(metal_material, ?),
                 side_stone_material = COALESCE(side_stone_material, ?), source_url = COALESCE(source_url, ?),
                 notes = COALESCE(notes, ?)
               WHERE id = ?`
            ).bind(
              category, color, gemstone, style, photoType, stoneShape,
              parentCode, styleTags, imageSourceType, facetType, metalColor, metalMaterial,
              sideStoneMaterial, sourceUrl, notes, dup.id
            ).run();
            skipped.push({ id: dup.id, filename: file.name || "" });
            continue;
          }

          const ext = extOf(file.name);
          const key = `photos/${crypto.randomUUID()}.${ext}`;
          await env.IMAGES.put(key, buf, {
            httpMetadata: { contentType: file.type || contentTypeFor(ext) },
          });
          const ins = await env.DB.prepare(
            `INSERT INTO photos (r2_key, filename, status, content_type, file_size, category, color, gemstone,
               style, photo_type, stone_shape, file_hash, decided_at, uploaded_by,
               parent_code, style_tags, image_source_type, facet_type, metal_color,
               metal_material, side_stone_material, source_url, notes)
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
          ).bind(
            key, file.name || key, status, file.type || contentTypeFor(ext), buf.byteLength,
            category, color, gemstone, style, photoType, stoneShape, hash,
            status === "kept" ? new Date().toISOString() : null, uploadedBy,
            parentCode, styleTags, imageSourceType, facetType, metalColor,
            metalMaterial, sideStoneMaterial, sourceUrl, notes
          ).run();
          const newId = ins.meta.last_row_id;
          added.push({ id: newId, filename: file.name || key });

          if (uploadedBy) {
            await env.DB.prepare(
              `INSERT INTO favorites (photo_id, visitor_name) VALUES (?, ?)
               ON CONFLICT(photo_id, visitor_name) DO NOTHING`
            ).bind(newId, uploadedBy).run();
            remainingToday -= 1;
          }
        }
        return json({ added, skipped, limited }, 201);
      }

      // ── 輕量補欄位：只用檔名比對、純文字 JSON，不用傳整張圖片，拿來補
      //    本機才有的標籤（品類/顏色/寶石/風格/圖片類型/形狀/母款/款式特徵/其他細項）──
      if (pathname === "/api/photos/backfill" && request.method === "POST") {
        const body = await request.json().catch(() => ({}));
        const filename = String(body.filename || "").trim();
        if (!filename) return json({ error: "缺少 filename" }, 400);
        const category = body.category || null;
        const color = body.color || null;
        const gemstone = body.gemstone || null;
        const style = body.style || null;
        const photoType = body.photo_type || null;
        const stoneShape = body.stone_shape || null;
        const parentCode = body.parent_code || null;
        const styleTags = body.style_tags || null;
        const imageSourceType = body.image_source_type || null;
        const facetType = body.facet_type || null;
        const metalColor = body.metal_color || null;
        const metalMaterial = body.metal_material || null;
        const sideStoneMaterial = body.side_stone_material || null;
        const sourceUrl = body.source_url || null;
        const notes = body.notes || null;
        const r = await env.DB.prepare(
          `UPDATE photos SET
             category = COALESCE(category, ?), color = COALESCE(color, ?),
             gemstone = COALESCE(gemstone, ?), style = COALESCE(style, ?),
             photo_type = COALESCE(photo_type, ?), stone_shape = COALESCE(stone_shape, ?),
             parent_code = COALESCE(parent_code, ?), style_tags = COALESCE(style_tags, ?),
             image_source_type = COALESCE(image_source_type, ?), facet_type = COALESCE(facet_type, ?),
             metal_color = COALESCE(metal_color, ?), metal_material = COALESCE(metal_material, ?),
             side_stone_material = COALESCE(side_stone_material, ?), source_url = COALESCE(source_url, ?),
             notes = COALESCE(notes, ?)
           WHERE filename = ?`
        ).bind(
          category, color, gemstone, style, photoType, stoneShape,
          parentCode, styleTags, imageSourceType, facetType, metalColor, metalMaterial,
          sideStoneMaterial, sourceUrl, notes, filename
        ).run();
        return json({ updated: r.meta.changes });
      }

      // ── 串流圖片本體（從 R2）──
      const imgMatch = pathname.match(/^\/api\/image\/(\d+)$/);
      if (imgMatch && request.method === "GET") {
        const id = imgMatch[1];
        const row = await env.DB.prepare(`SELECT r2_key, content_type FROM photos WHERE id=?`).bind(id).first();
        if (!row) return new Response("Not found", { status: 404 });
        const obj = await env.IMAGES.get(row.r2_key);
        if (!obj) return new Response("Not found", { status: 404 });
        return new Response(obj.body, {
          headers: {
            "Content-Type": row.content_type || obj.httpMetadata?.contentType || "image/jpeg",
            "Cache-Control": "public, max-age=31536000, immutable",
            ...CORS,
          },
        });
      }

      // ── 其餘：交給靜態前端 ──
      return env.ASSETS.fetch(request);
    } catch (err) {
      return json({ error: String(err && err.message ? err.message : err) }, 500);
    }
  },
};
