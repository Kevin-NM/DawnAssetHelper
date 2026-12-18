# 「執行」頁籤英雄 PNG 預覽設計（方案 A）

## 目標與動機

在「執行」頁籤掃描到 104 組英雄後，列表僅顯示編號（如 `hero10341`），無法在勾選解包／匯出 GIF 前先確認角色外觀。本功能比照「資源瀏覽」的暫存預覽體驗，讓使用者於「執行」頁籤隨點隨看各英雄的 Texture2D PNG 貼圖，確認外觀後再決定勾選匯出。

## 範圍

- **要做（Goals）**
  - 在「執行」頁籤左側英雄列表為每組英雄提供「預覽」按鈕與 `已暫存` 狀態標記（若 `hero_metadata.json` 已有名稱一併顯示）。
  - 在「執行」頁籤右側（操作列與即時日誌之間）加入可收合的英雄 PNG 預覽面板，點圖可放大檢視，不影響原本批次勾選與執行流程。
  - 以「整組英雄」（1 檔單檔 Prefab 或 2 檔獨立 Spine 包）為單位解包 PNG 到 `output/temp/hero_preview/<hero_id>/`，並以來源 `.ab` 清單的檔名、大小與修改時間做快取驗證。
  - 提供單筆重跑／清除暫存、一鍵清理全部英雄預覽暫存，以及與既有執行任務／清理流程的互斥保護。
- **不做（Non-goals）**
  - 不在預覽流程中呼叫 Spine CLI 或 `spine-exporter` 渲染組裝後的立繪或 GIF。
  - 不自動對全部或篩選列表批次預解包縮圖（避免長時背景解包與大量磁碟佔用）。
  - 不更動既有的解包、拆圖、GIF 匯出與「移至圖鑑」主流程。
- **避免事項（Anti-goals）**
  - 點擊「預覽」不得誤觸勾選框狀態。
  - 預覽解包失敗或中斷時，不得殘留損壞快取或覆蓋既有完好快取。
  - 執行批次任務時不可同時觸發未快取的 AssetStudio 預覽解包（已快取的預覽仍可安全讀取）。

## 技術約束

- 65 組英雄分散在 2 個 `.ab` 檔，39 組在單一 `prefabs` `.ab` 檔；預覽服務須透過 `HeroScanner` 取得該 `hero_id` 對應的完整 `bundle_files` 清單再提取圖片。
- 優先以 Texture2D 類型（`Texture2D` / `tex2d`）呼叫 `AssetStudioService` 降低解包耗時與暫存體積；若該英雄所有 `.ab` 均未輸出圖片，再退回不限類型（`Convert_without_types`）嘗試一次。
- 暫存目錄位於 `output/temp/hero_preview/`，與既有的 `clean_generated()`（清理 `output/temp`）自然整合；所有圖片讀取與刪除均須通過 `_contained()` 與白名單 ID 檢核防止路徑穿越。

## 方案比較與選擇

1. **方案 A（已選用）：右側內嵌可收合預覽面板 + 單筆隨點隨看**
   - 優點：不離開「執行」頁籤、不中斷批次勾選、改動集中且可完全複用資源瀏覽的暫存與安全模式。
   - 取捨：需逐一點選想確認的英雄，不會整批預先產縮圖。
2. **方案 B（未選用）：方案 A ＋ 列表縮圖與批次預覽目前篩選**
   - 優點：可一次產出整個篩選分類的縮圖。
   - 取捨：需新增背景批次佇列、進度與取消機制，複雜度與暫存開銷明顯較高。
3. **方案 C（未選用）：彈出視窗（Modal）單筆預覽**
   - 優點：版面改動最小。
   - 取捨：每次檢視都需開關視窗，連續核對多位角色不便。

## 設計細節

### 1. 後端模組（[src/services/hero_preview.py](file:///d:/Antigravity/DawnAssetHelper/src/services/hero_preview.py)）
- 暫存根目錄：`output/temp/hero_preview/<hero_id>/`，內含 `raw/<bundle_stem>/...` 與 `preview_meta.json`（記錄 `hero_id`、`bundles: [{filename, size, mtime_ns}]`、`extracted_at`）。
- 狀態鎖與互斥：追蹤 `_active_hero_preview_ids`，並由 `server/app.py` 統一透過 helper 檢查「資源瀏覽預覽或英雄預覽任一進行中」，與 `api_run`、`api_browser_export_gif`、`api_clean_generated` 等共享互斥保護。
- `preview_hero(ab_folder, hero_id, config, output_root, force=False)`：
  - 透過 `HeroScanner` 找到該 `hero_id` 對應的 `HeroBundleGroup`（找不到回 404）。
  - 比對 `preview_meta.json` 中的 `bundles` 指紋，相符且 `force=False` 時直接回傳快取結果（`from_cache: True`）。
  - 未命中快取時解包至暫存 staging 目錄，成功後原子替換 `raw/`（失敗時還原舊 `raw/` 並清理殘留目錄）。
  - 掃描 `raw/` 內所有 PNG / 圖片檔，回傳 `hero_id`、`hero_type`、`bundle_files`、`image_count`、`images: [{name, rel_path, bundle, size, url}]`、`from_cache`、`extracted_at`、`temp_size`。
- 輔助函式：`is_hero_preview_cached()`、`get_cached_hero_ids()`、`resolve_hero_preview_image()`、`get_hero_preview_temp_status()`、`delete_hero_preview_temp()`。

### 2. API 端點（[server/app.py](file:///d:/Antigravity/DawnAssetHelper/server/app.py)）
- `GET /api/heroes`：每筆英雄增加 `is_cached`（布林值）與 `hero_name`（來自 `hero_metadata.json`，未設定為空字串），保留既有所有欄位向下相容。
- `POST /api/heroes/{hero_id}/preview`（body：`{"force": false}`）：讀取快取或解包該英雄 PNG；若任務執行中且未命中快取回 409。
- `GET /api/heroes/{hero_id}/preview-image?path=...`：安全回傳暫存 PNG（`Cache-Control: private, max-age=3600`）。
- `GET /api/hero-preview/temp-status`：回傳暫存英雄數、檔案數與總容量。
- `DELETE /api/hero-preview/temp` / `DELETE /api/hero-preview/temp/{hero_id}`：清除全部或單一英雄預覽暫存（執行中或該英雄正在預覽時回 409）。

### 3. 前端介面（[server/templates/index.html](file:///d:/Antigravity/DawnAssetHelper/server/templates/index.html)）
- 左側英雄列表每列：
  - 保留左側 checkbox 與卡片點擊勾選行為。
  - 若 `hero_name` 存在則顯示於編號旁；若 `is_cached` 為真顯示 `已暫存` 小標籤。
  - 右側新增「預覽」按鈕（`onclick="event.preventDefault();event.stopPropagation();previewHero('${h.hero_id}')"`，確保不誤觸勾選）。
- 右側面板（操作列下方、即時日誌上方）：
  - 新增可收合的「英雄預覽」區塊（預設收合，點任一英雄「預覽」時自動展開；附收合按鈕與「清理預覽暫存」狀態列）。
  - 顯示目前預覽的 `hero_id`（＋圖鑑名稱若有）、`已從快取載入 / 剛解包至暫存`、來源 `.ab` 數量與 PNG 網格（支援點圖放大 Lightbox，以及「重新預覽」、「清除此暫存」按鈕）。
  - 使用請求序號防止快速連點多位英雄時舊回應覆蓋新選取。
- 補齊 6 語系（`zh-TW`, `zh-CN`, `en`, `ja`, `ko`, `ru`）所需 i18n 鍵值。

## 驗證策略（交由實作階段落實）

- Python 單元測試（`tests/test_hero_preview.py`）：涵蓋單檔 Prefab 與雙檔 Spine 預覽、快取命中與 `.ab` 變更自動失效、失敗清理與舊快取還原、路徑穿越防護、與進行中任務互斥、暫存清理。
- Node.js UI 測試（`tests/hero-preview.test.mjs`）：驗證點預覽不誤勾選、亂序回應不覆蓋新選取、收合與清理暫存狀態更新、6 語系鍵值完整。
- 實機驗證：對 `hero10341`（2 檔 Skin）與 `hero1001`（1 檔 Prefab）實際呼叫預覽並確認 PNG 輸出正常。
