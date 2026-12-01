# Resource Browser (資源瀏覽) Design

Date: 2026-12-01  
Status: Ready for user approval

## Intent and Why

DawnAssetHelper currently exposes AssetBundle files in three narrow ways:
1. **執行 (Run)** tab only scans standard `roles_showroles_spine_hero<N>_depend_<M>.ab` bundles.
2. **活動 (Activities)** tab only scans `activities_packs_<N>.ab` packs.
3. **資源比對 (Diff)** tab only lists files that changed between two snapshots, and non-hero items do not connect to the Spine → GIF pipeline.

In practice, the configured `asset_bundle_folder` (`Doomsday_Data\StreamingAssets\ab`) contains ~12,000 `.ab` files, including hundreds of non-standard Spine bundles (such as `earlyres_roles_showroles_spine_hero*`, `arb_roles_showroles_spine_hero*`, `activities_spine_*`, holiday/event decorative hero skins, and misc Spine assets). When these files are not listed in Run or Diff, the user has to locate them manually in Windows Explorer and unpack them by hand just to see what is inside before converting them to GIF.

This feature adds a dedicated **資源瀏覽 (Resource Browser)** tab so the user can browse and search all `.ab` files in the configured `asset_bundle_folder`, click a file to preview its textures and Spine sets in an isolated temporary cache before committing to GIF export, convert desired Spine sets through the same GIF pipeline and Library/Runs experience as Heroes, and delete preview temporary files on demand.

## Goals

- Browse, search, filter, sort, and paginate all `.ab` files directly from the configured `asset_bundle_folder` (12,000+ files without UI lag).
- Click any `.ab` file to preview its contents (extracted `Texture2D` images + detected Spine sets with `.skel`/`.atlas`/`.png` completeness) using the already-configured `AssetStudio CLI` into an isolated temp area (`output/temp/browser_preview/`).
- Convert one or more detected Spine sets from a previewed `.ab` directly into GIFs via the existing `OrchestratorWorker` pipeline (supporting both `spine_exporter` and `spine_cli`), reusing already-extracted preview files without re-extracting.
- Surface exported GIFs in the existing **圖鑑 / 執行記錄 (Library / Runs)** flow (static thumbnail, hover GIF playback, transparent PNG copy/download, promote to Library, delete to trash).
- Make preview temporary storage visible and easy to clean: show cached bundle count & disk usage, support single-bundle temp deletion and one-click "clean all preview temp", and keep all preview temp under `output/temp/` so existing "清理執行資料" also removes it.

## Non-Goals

- Multi-bundle manual combining / dependency-graph resolution across multiple `.ab` files in this phase (the primary workflow targets single `.ab` bundles; multi-file hero pairs remain handled by the Run tab).
- Introducing new native third-party Unity parsers (`UnityPy`, etc.).
- Modifying the legacy PySide6 desktop UI (`src/ui/main_window.py`); this feature targets the active Web UI (`server/app.py` + `server/templates/index.html`).
- Auto-promoting browser-exported GIFs directly into permanent `library/heroes/` (they land in `output/runs/` first, matching Hero behavior, where the user decides whether to "移至圖鑑").

## Anti-Goals

- **No silent disk bloat**: preview extractions must never accumulate without visibility or a clear one-click cleanup control.
- **No freezing the UI or server**: rendering 12,000 DOM nodes at once or blocking FastAPI's event loop during AssetStudio extraction is unacceptable.
- **No breaking existing Library guarantees**: exported IDs must strictly satisfy `[A-Za-z0-9_-]+`, never silently overwrite an existing standard Hero in `library/heroes/`, and all file serving / cleanup must strictly enforce path containment (`_contained` / `validate_tree`) with no symlink/traversal escape.

## Constraints

- Windows environment, Python 3.11+ (`venv`), FastAPI + Uvicorn + vanilla JS + Tailwind CSS in `server/templates/index.html`.
- No new packages added to `requirements.txt`.
- Must work with both AssetStudio CLI profiles (`NewCLI` and `LegacyModCLI`) and both GIF engines (`spine_exporter` and `spine_cli`).
- Must respect active job concurrency guards (`worker_status["running"]` / `active_worker.isRunning()`).
- Must support the existing 6 UI locales (`zh-TW`, `zh-CN`, `en`, `ja`, `ko`, `ru`) and CSS variable themes (`var(--bg-surface)`, `var(--bg-raised)`, `var(--border)`, etc.).

## Approaches Considered

### Approach A (Selected): Dedicated "資源瀏覽" Tab + AssetStudio Temp Preview + Existing Hero GIF Pipeline
- Adds a new top-level tab for browsing all `.ab` files with server-side filtering/pagination.
- Uses existing `AssetStudioService` to unpack a clicked `.ab` into `output/temp/browser_preview/<cache_key>/`, serves preview images through a path-validated API route, detects Spine sets, and lets the user trigger GIF export directly from the cached preview files into `output/runs/<ts>/heroes/<entry_id>/` via `OrchestratorWorker(mode="gif_only")`.
- Provides temp usage readout, per-bundle delete, and one-click clean-all preview temp.
- **Tradeoffs**: Zero new dependencies, 100% format compatibility with this game's AssetBundles, no double extraction when exporting to GIF; first preview of a bundle takes a few seconds and uses temporary disk space until cleaned.

### Approach B (Rejected): Add `UnityPy` for In-Memory Zero-Temp Preview + AssetStudio for GIF Export
- Uses `UnityPy` to decode textures in RAM without writing temp files, then runs AssetStudio when exporting.
- **Tradeoffs**: Truly zero temp on preview, but adds native C/C++ third-party dependencies that risk build issues on Windows or texture/skeleton decoding mismatches on this game's Unity build, and still requires re-extracting with AssetStudio to export GIFs.

### Approach C (Rejected): Embed All-Files View Inside the Existing "資源比對 (Diff)" Tab
- Adds an "all files" sub-view under Diff instead of a new tab.
- **Tradeoffs**: Avoids adding a nav tab, but conflates snapshot-diff workflows with direct directory browsing, making everyday holiday-skin discovery cluttered and indirect.

**Decision**: User selected **Approach A**.

## Decided Architecture & Behavior

### 1. Backend Service (`src/services/resource_browser.py`)

#### 1.1 Directory Listing & Filtering
- `list_bundle_files(ab_folder, output_root, query="", category="all", sort_by="name", sort_order="asc", page=1, page_size=100) -> dict`
- Reads top-level `.ab` files in `ab_folder` using `os.scandir()` (fast for 12,000+ entries).
- Computes filter membership per file (case-insensitive substring checks on filename):
  - `spine`: `"spine" in name_lower`
  - `hero`: `"hero" in name_lower`
  - `activity`: `"activit" in name_lower`
  - `other`: none of `spine`, `hero`, `activity` match
  - `all`: every `.ab` file
  - Note: `spine`, `hero`, and `activity` are non-exclusive filter tags (e.g. `roles_showroles_spine_hero1120_depend_1.ab` appears in both `spine` and `hero`, while `other` is the complement).
- Returns:
  - `folder`: resolved `ab_folder` string
  - `total_files`: total `.ab` count in folder
  - `counts`: `{ "all", "spine", "hero", "activity", "other" }`
  - `filtered_count`: count matching `category` + `query`
  - `page`, `page_size`, `total_pages`
  - `items`: list of `{ filename, size, modified, tags, cache_key, is_cached }`
- Supports sorting by `name`, `size`, or `modified` (`asc` / `desc`).

#### 1.2 Preview Cache Layout & Safety
- Cache root: `<output_root>/temp/browser_preview/` (validated with `_contained`).
- Deterministic `cache_key` for a filename: `<sanitized_stem[:48]>_<sha1(filename)[:8]>`, strictly matching `[A-Za-z0-9_-]+`.
- Inside `<cache_key>/`:
  - `raw/` — AssetStudio extracted files.
  - `preview_meta.json` — stores `{ filename, source_size, source_mtime, extracted_at, cache_key, attempt }`.
- Cache reuse: if `preview_meta.json` matches current source file's `filename`, `size`, and `mtime` (and `force=False`), skip AssetStudio extraction and inspect existing `raw/` immediately.
- Path validation:
  - Source `.ab` filename must be a plain basename (no `/`, `\`, `..`) resolving directly inside `ab_folder` (`_contained`).
  - Preview image serving validates both `cache_key` (`[A-Za-z0-9_-]+`) and relative image path inside `raw/` via `_contained`, allowing only image extensions (`.png`, `.jpg`, `.jpeg`, `.webp`, `.tga`).

#### 1.3 Preview Extraction
- `preview_bundle(ab_folder, filename, config, output_root, force=False) -> dict`
- Uses `AssetStudioService(config.assetstudio_path, config)` with the same fallback loop as `OrchestratorWorker`: iterate `config.assetstudio_fallback_export_types` (trying `include_types=True` then `include_types=False` if `config.assetstudio_try_without_types`), stopping at the first attempt that produces files (and not `"nothing exported"`).
- Cleans and replaces `<cache_key>/raw/` on fresh extraction; logs progress via `logger.info` so WebSocket log clients see activity.
- Concurrency *(lead agent call)*:
  - Cached preview reads (`from_cache=True`) are always allowed even while a background job is running.
  - Fresh AssetStudio extractions (`from_cache=False`) are serialized with a module lock, tracked via an active-preview counter (so `POST /api/clean-generated` and `DELETE /api/resource-browser/temp` return HTTP 409 while a preview extraction is in progress), and refused with HTTP 409 while `active_worker` / `worker_status["running"]` is active (avoiding AssetStudio process contention and preventing preview logs from interleaving into an active job's `run.log`).

#### 1.4 Spine Set Detection & Image Discovery
- Inspects all files recursively under `<cache_key>/raw/`:
  - **Images**: all `.png`, `.jpg`, `.jpeg`, `.webp`, `.tga` files (preferring `Texture2D` / PNGs). Returned with `{ name, rel_path, size, url }` where `url` points to `/api/resource-browser/preview-image?key=<cache_key>&path=<quoted_rel_path>`.
  - **Atlases**: files ending with `.atlas`, `.atlas.txt`, `.atlas.asset`, `.atlas.prefab`, or `.txt`/`.asset`/`.prefab` passing `is_atlas_text(p)`. Parsed via `parse_spine_atlas(p)` to read page filenames and page sizes.
  - **Skeletons**: files ending with `.skel`, `.skel.bytes`, `.skel.asset`, `.skel.prefab`, or `.json` passing `is_skeleton_json(p)`.
- Groups detected files into `spine_items` (0, 1, or many per `.ab`):
  - Normalizes logical stem by stripping known compound suffixes (`.atlas.txt`, `.atlas.asset`, `.atlas.prefab`, `.atlas`, `.skel.bytes`, `.skel.asset`, `.skel.prefab`, `.skel`, `.json`).
  - Pairs each atlas with matching page texture(s) (reusing exact page-name + image-dimension scoring logic compatible with `AssetMatcher`, with stem fallback) and matching skeleton (case-insensitive stem match; if a bundle has exactly 1 atlas and 1 skeleton, pair them even when stems differ).
  - Each Spine item reports:
    - `item_id`: stable identifier within the preview (sanitized stem, disambiguated with `_2`, `_3` if duplicate stems exist in subdirectories).
    - `stem`: human-readable Spine name.
    - `default_export_id`: safe Library/Runs ID matching `[A-Za-z0-9_-]+` (max 80 chars). To avoid accidentally colliding with standard Run-tab heroes (`hero1120`), if the stem is `hero\d+` and the bundle filename is not a standard `roles_showroles_spine_hero...`, prefix with the bundle's leading namespace token (e.g. `earlyres_hero1004`, `arb_hero1004`); otherwise use sanitized stem (with `res_` fallback if empty). *(Lead agent call)* If the resulting `default_export_id` already exists in `library/heroes/` (which would otherwise hide the new run in `GET /api/library`), automatically disambiguate by appending `_2`, `_3`, etc. until free.
    - `has_skeleton`, `has_atlas`, `has_texture`, `complete` (all 3 present and all atlas pages matched).
    - `skeleton_file`, `atlas_file`, `texture_files` (relative paths under `raw/`).
    - `preview_image_url`: URL of the first matched texture page (if any).
- Also returns `unmatched_images` (images not belonging to any detected Spine item) and `all_images` so the user can always inspect every texture inside the `.ab` even when no complete Spine trio is found (e.g. if a `.ab` only contains textures or split dependencies).

#### 1.5 Export Selected Spine Items to GIF (Reusing Preview Cache)
- `stage_preview_spine_items(cache_key, selected_item_ids, config, output_root, custom_ids=None) -> tuple[str, list[HeroBundleGroup], list[dict], list[str]]`
- Reads the cached preview for `cache_key` (returns 404 if not previewed yet or temp was cleaned).
- For each selected complete Spine item:
  - Validates `export_id` against `^[A-Za-z0-9_-]{1,80}$` (defaults to `default_export_id`). *(Lead agent call)* Rejects with HTTP 409 if `export_id` already exists in `library/heroes/` (and rejects duplicate `export_id`s within the same batch with HTTP 400) so newly exported GIFs are never hidden behind an existing Library entry and never silently overwrite saved Library heroes. The UI displays a clear message prompting the user to pick a different export ID.
  - Stages normalized files directly into the run directory `output/runs/<run_id>/heroes/<export_id>/matched/` (plus `spine_ready/` if needed):
    - Copies skeleton as `<export_id>.skel` (running `strip_unity_skel_header` first when source is `.skel.asset`/`.skel.prefab`/`.skel.bytes`, falling back to raw copy if no Unity header is present; preserves `.json` extension as `<export_id>.json` for JSON skeletons).
    - Copies atlas as `<export_id>.atlas`.
    - Copies every matched atlas page PNG under its exact atlas `page_name` (path-sanitized inside `matched/`), plus a canonical `<export_id>.png` if not already present (ensuring compatibility with both `spine_exporter` and `spine_cli` / `_create_spine_ready`).
- Passes that `run_id` into `OrchestratorWorker(config, hero_groups, mode="gif_only", run_id=run_id)` via the exact same global `active_worker` / `worker_status` / `log_queue` mechanism as `/api/run`, so `matched/`, `gif/`, and `summary.json` all live inside **one single** `output/runs/<run_id>/heroes/<export_id>/` directory. This guarantees `api_library`, `api_library_detail`, `api_promote_hero`, and `api_clean_temp` behave identically to a normal Hero run.

#### 1.6 Preview Temp Management
- `get_preview_temp_status(output_root) -> dict`: returns `{ cache_count, file_count, total_size, items: [{ cache_key, filename, size, extracted_at }] }`.
- `delete_preview_temp(output_root, cache_key=None) -> dict`:
  - Uses `validate_tree` on `output/temp/browser_preview` (or specific `<cache_key>`).
  - Refuses if a preview extraction for that key is currently running (HTTP 409) or if a background job is running (HTTP 409 for full wipe).
  - Returns `{ status: "ok", removed_count, freed_bytes }`.

### 2. API Endpoints (`server/app.py`)

- `GET /api/resource-browser/files`
  - Query params: `q`, `category` (`all|spine|hero|activity|other`), `sort` (`name|size|modified`), `order` (`asc|desc`), `page` (default `1`), `page_size` (default `100`, max `500`).
  - Returns 400 if `asset_bundle_folder` is not configured or missing.
- `POST /api/resource-browser/preview`
  - Body: `{ "filename": "...", "force": false }`
  - Runs `preview_bundle` via `asyncio.to_thread(...)`.
  - Returns `{ cache_key, filename, from_cache, extracted_at, image_count, spine_count, complete_spine_count, spine_items, unmatched_images, all_images, temp_size }`.
- `GET /api/resource-browser/preview-image`
  - Query params: `key`, `path`.
  - Returns `FileResponse` with strict `_contained` validation and image extension check.
- `POST /api/resource-browser/export-gif`
  - Body: `{ "cache_key": "...", "item_ids": ["..."], "custom_ids": { "item_id": "export_id" } }` (if `item_ids` omitted, exports all complete Spine items in that preview).
  - Refuses with 409 if `active_worker` is running.
  - Launches `OrchestratorWorker` with `mode="gif_only"` and the staged `run_id` so `matched/` + `gif/` land in the same run directory.
  - Returns `{ status: "started", hero_count, hero_ids, mode: "browser_gif" }`.
- `GET /api/resource-browser/temp-status`
  - Returns cache count, total bytes, and cached bundle list.
- `DELETE /api/resource-browser/temp`
  - Deletes all `output/temp/browser_preview/` entries.
- `DELETE /api/resource-browser/temp/{cache_key}`
  - Deletes a single cached preview entry.

### 3. Frontend UI (`server/templates/index.html`)

- **Navigation**: Add a new tab `資源瀏覽` (`data-tab="browser"`) in the top nav bar (between `活動` and `資源比對`, or right after `執行`). Placing it right after `活動` (圖鑑 / 執行 / 活動 / 資源瀏覽 / 資源比對 / 設定) keeps the main workflow tabs grouped naturally.
- **Two-Pane Layout** (matching the Run tab's split layout and theme CSS variables):
  - **Top Bar**:
    - Title + current `asset_bundle_folder` path summary.
    - Temp status pill (e.g. `預覽暫存：3 個檔案 · 18.4 MB`) + **清理預覽暫存** (`btn-danger`) button + **重新整理** button.
  - **Left Pane (File List)**:
    - Instant debounced search input (search by filename).
    - Filter chips with live counts: `全部` / `含 Spine` / `英雄` / `活動` / `其他`.
    - Sort selector (`名稱` / `大小` / `修改時間`).
    - Paginated file list (100 per page with Prev/Next controls and range display like `1–100 / 295`).
    - Each row shows filename, file size, category badge(s), and a subtle indicator if already preview-cached. Clicking a row loads/triggers its preview in the right pane.
  - **Right Pane (Preview & Export Panel)**:
    - Empty state hint before a file is selected.
    - Loading state while AssetStudio extracts into temp (with filename & elapsed/status hint; prevents double-clicking the same file).
    - Header bar for the selected `.ab`: filename, size, cache badge, **重新預覽** button, **刪除此暫存** button, and **開啟暫存資料夾** button.
    - **Spine 組合區 (Detected Spine Sets)** (shown prominently when Spine assets exist):
      - Cards showing matched texture thumbnail, Spine stem, completeness badges (`骨架` / `圖集` / `貼圖`), editable target export ID (defaulting to `default_export_id`), checkbox selection, and a single-item **轉 GIF** button.
      - Batch toolbar when multiple Spine sets exist: `全選完整項目` / `清除` / `匯出選取為 GIF`.
      - When GIF export starts, show inline status / offer or switch to `執行` tab to watch real-time WebSocket logs (consistent with Activities / Diff flows), and once finished the result appears in `圖鑑`!
    - **圖片預覽區 (All / Unmatched Textures)**:
      - Grid of extracted `Texture2D` images with zoom toggle (small / medium / large) and click-to-open full image in a new tab, so even non-Spine or partial `.ab` bundles can be visually inspected before deciding to delete temp.
- **i18n**: Add translation keys for `tab.browser` and `browser.*` across all 6 locales (`zh-TW`, `zh-CN`, `en`, `ja`, `ko`, `ru`).

### 4. Error Handling & Edge Cases

- `asset_bundle_folder` unset or missing: clear error banner in UI pointing to Settings tab.
- `AssetStudio CLI` invalid or fails: clear error message in preview pane without crashing; clean up partial empty `raw/` directory on failure.
- `.ab` contains no images and no Spine files: show a clear empty-result message in the preview pane (and allow deleting its temp).
- `.ab` contains images + `.skel`/`.atlas` that are incomplete (e.g. missing skeleton or texture because it's a split `_depend_` file): show the extracted images and mark the Spine item as incomplete with which file is missing, disabling GIF export for incomplete items rather than failing mysteriously later.
- Exporting while another job is running: backend returns HTTP 409; UI shows clear notice.
- Path traversal / symlink attacks on `filename`, `cache_key`, `path`, or `export_id`: strictly rejected with HTTP 400.

## Left to the Builder

- Exact HTML/Tailwind markup, icon SVGs, and minor spacing details (must follow existing CSS variables and light/dark theme classes in `server/templates/index.html`).
- Exact helper decomposition inside `src/services/resource_browser.py` and `OrchestratorWorker` optional `run_id` wiring.
- Exact debounce interval (e.g. 200–300ms) and zoom step sizes for the preview texture grid.
- Test fixture construction in `tests/test_resource_browser.py` (unit tests for scanning/filtering/pagination, Spine detection including `.skel.asset`/`.skel.prefab`/`.json`, staging + GIF handoff, temp cleanup, path traversal/symlink rejection, and FastAPI route tests).
