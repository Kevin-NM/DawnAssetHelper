# Resource Browser (資源瀏覽) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a dedicated "資源瀏覽" (Resource Browser) tab to the DawnAssetHelper Web UI so users can browse/search all `.ab` files in `asset_bundle_folder`, preview extracted textures and Spine sets in a cleanable temporary cache, and export selected Spine sets to GIF through the existing Hero pipeline.

**Architecture:** Build a focused backend service (`src/services/resource_browser.py`) for directory listing/filtering, isolated AssetStudio preview caching under `output/temp/browser_preview/`, Spine trio detection, temp cleanup, and staging into a single `output/runs/<run_id>/heroes/<export_id>/` directory shared with `OrchestratorWorker`. Expose path-validated FastAPI endpoints in `server/app.py` and a two-pane, paginated, 6-locale UI tab in `server/templates/index.html`.

**Tech Stack:** Python 3.11+ (`venv`), FastAPI, Pillow, `unittest`, vanilla JavaScript + Tailwind CSS (CSS-variable themes), Node.js `node:test` for UI tests.

**Spec:** [docs/superpowers/specs/2026-12-01-resource-browser-design.md](file:///D:/Antigravity/DawnAssetHelper/docs/superpowers/specs/2026-12-01-resource-browser-design.md)

## Global Constraints

- Windows environment, Python 3.11+ (`.\venv\Scripts\python.exe`), no new packages in `requirements.txt`.
- Target the active Web UI (`server/app.py` + `server/templates/index.html`); do not modify `src/ui/main_window.py`.
- All exported IDs must strictly match `^[A-Za-z0-9_-]{1,80}$` and never silently overwrite or hide behind an existing `library/heroes/<id>` entry.
- All filesystem reads, image serving, and temp deletions must enforce `_contained` / `validate_tree` containment (no `..`, path separators, or symlinks/junctions).
- Must work with both AssetStudio profiles (`NewCLI`, `LegacyModCLI`) and both GIF engines (`spine_exporter`, `spine_cli`).
- Must support all 6 UI locales (`zh-TW`, `zh-CN`, `en`, `ja`, `ko`, `ru`) and existing CSS variable themes (`var(--bg-surface)`, `var(--bg-raised)`, `var(--border)`, etc.).

## Review Focus

- **Special-character / traversal filenames** (`../secret.ab`, `sub/file.ab`, `holiday skin (2026).ab`): traversal/separators return HTTP 400; valid filenames with spaces/symbols produce strictly `[A-Za-z0-9_-]+` `cache_key` and `default_export_id` and round-trip cleanly. (Pinned in Tasks 1 & 4)
- **Stale preview cache after source `.ab` update**: modifying a bundle's size or mtime invalidates the cached preview automatically without requiring `force=True`. (Pinned in Task 2)
- **Failed or empty AssetStudio extraction**: leaves no partial `raw/` directory or broken `preview_meta.json`, so retries never get stuck on a corrupt cache entry. (Pinned in Task 2)
- **Multi-page Spine atlas & Unity `.skel.asset` header**: staging strips valid Unity headers and copies every referenced atlas page under its exact `page_name` plus canonical `<export_id>.png`. (Pinned in Task 3)
- **Concurrent temp cleanup during active preview extraction**: `POST /api/clean-generated` and `DELETE /api/resource-browser/temp` return HTTP 409 while a preview extraction is in flight. (Pinned in Task 4)

## File Structure

- **Create:** `src/services/resource_browser.py` — directory scanning/filtering/pagination, preview cache key & metadata, AssetStudio fallback preview extraction, Spine set & image discovery, staging into run `matched/` directory, temp stats & cleanup, active-preview tracker.
- **Modify:** `src/services/orchestrator.py` — add optional `run_id: str | None = None` to `OrchestratorWorker.__init__` and use it in `_do_work()` so staged `matched/` and exported `gif/` share one run directory.
- **Modify:** `server/app.py` — add `/api/resource-browser/*` routes and guard `/api/clean-generated` against active preview extractions.
- **Modify:** `server/templates/index.html` — add `資源瀏覽` nav tab, two-pane browser/preview/export/temp UI, JS controller, and 6-locale i18n keys.
- **Create:** `tests/test_resource_browser.py` — unit & FastAPI handler tests covering service logic, security, concurrency, and endpoints.
- **Create:** `tests/resource-browser.test.mjs` — Node.js UI logic tests covering browser state, search/pagination, preview rendering, export ID validation, and temp cleanup actions.

---

### Task 1: Directory Listing, Filtering, Cache Keys, and Temp Management

**Files:**
- Create: `src/services/resource_browser.py`
- Create: `tests/test_resource_browser.py`

**Interfaces:**
- Consumes: `src.services.library_service._contained`, `src.services.library_service.validate_tree`
- Produces (in `src/services/resource_browser.py`):
  - `PREVIEW_TEMP_REL = Path("temp") / "browser_preview"`
  - `make_cache_key(filename: str) -> str`
  - `validate_bundle_filename(ab_folder: str | Path, filename: str) -> Path`
  - `classify_bundle_tags(filename: str) -> list[str]`
  - `list_bundle_files(ab_folder: str | Path, output_root: str | Path, query: str = "", category: str = "all", sort_by: str = "name", sort_order: str = "asc", page: int = 1, page_size: int = 100) -> dict`
  - `get_preview_temp_status(output_root: str | Path) -> dict`
  - `delete_preview_temp(output_root: str | Path, cache_key: str | None = None) -> dict`

- [ ] **Step 1: Write failing unit tests in `tests/test_resource_browser.py`**

Create `tests/test_resource_browser.py` with `ResourceBrowserListingAndTempTests`:
- `test_make_cache_key_and_filename_validation`:
  - Assert `make_cache_key("holiday skin (2026).ab")` matches `^[A-Za-z0-9_-]+$` and differs from `make_cache_key("holiday_skin__2026_.ab")`.
  - Assert `validate_bundle_filename` resolves an existing `.ab` file inside `ab_folder`, and raises `ValueError` for `"../secret.ab"`, `"sub/file.ab"`, `"sub\\file.ab"`, and `FileNotFoundError` for missing `"missing.ab"`.
- `test_list_bundle_files_filters_sorts_paginates_and_marks_cached`:
  - Create temp `ab_folder` with 6 files:
    - `roles_showroles_spine_hero1120_depend_1.ab` (tags: `["spine", "hero"]`)
    - `earlyres_roles_showroles_spine_hero1004_depend_1.ab` (tags: `["spine", "hero"]`)
    - `activities_spine_halloween_1.ab` (tags: `["spine", "activity"]`)
    - `activities_packs_9001.ab` (tags: `["activity"]`)
    - `effects_prefabs_01.ab` (tags: `["other"]`)
    - `readme.txt` (ignored — non-`.ab`)
  - Create a fake cached preview dir for `activities_spine_halloween_1.ab` under `<output_root>/temp/browser_preview/<cache_key>/preview_meta.json`.
  - Assert `counts == {"all": 5, "spine": 3, "hero": 2, "activity": 2, "other": 1}`.
  - Assert `category="spine", page=1, page_size=2` returns `filtered_count=3`, `total_pages=2`, `len(items)==2`.
  - Assert `query="halloween"` returns only `activities_spine_halloween_1.ab` with `is_cached=True`.
  - Assert `sort_by="size", sort_order="desc"` orders largest file first.
- `test_temp_status_and_delete_single_and_all`:
  - Populate two cached preview folders with dummy files + `preview_meta.json`.
  - Assert `get_preview_temp_status` reports `cache_count=2`, exact `total_size`, and both items.
  - Call `delete_preview_temp(output_root, key1)`: assert `removed_count=1`, `freed_bytes > 0`, and `cache_count` drops to 1.
  - Call `delete_preview_temp(output_root, "../escape")`: assert `ValueError`.
  - Call `delete_preview_temp(output_root)`: assert `removed_count=1`, `cache_count=0`, and preview root is empty/removed.

- [ ] **Step 2: Run test to verify it fails**

Run: `.\venv\Scripts\python.exe -m unittest tests.test_resource_browser -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'src.services.resource_browser'`

- [ ] **Step 3: Implement listing, validation, cache keys, and temp management in `src/services/resource_browser.py`**

Implement the exact signatures in the Interfaces block:
- `make_cache_key`: sanitize `Path(filename).stem` by replacing non-`[A-Za-z0-9_-]` runs with `_`, strip leading/trailing `_` (fallback `"bundle"`), truncate to 48 chars, append `f"_{hashlib.sha1(filename.encode('utf-8')).hexdigest()[:8]}"`.
- `validate_bundle_filename`: reject empty, non-`.ab`, or names containing `/` or `\` or `..` or `Path(filename).name != filename` (`ValueError`); resolve inside `ab_folder` via `_contained`; raise `FileNotFoundError` if not an existing file.
- `classify_bundle_tags`: non-exclusive substring checks (`"spine"`, `"hero"`, `"activit"` -> `"activity"`); return `["other"]` if none matched.
- `list_bundle_files`: scan top-level `.ab` files via `os.scandir()`, compute `counts`, filter by `category` and case-insensitive `query`, sort by `name`/`size`/`modified` (`asc`/`desc`), clamp `page >= 1` and `1 <= page_size <= 500`, check cached status by existence of `<preview_root>/<cache_key>/preview_meta.json`.
- `get_preview_temp_status` and `delete_preview_temp`: always validate paths with `_contained` and `validate_tree`; reject invalid `cache_key` (not matching `^[A-Za-z0-9_-]+$`) with `ValueError`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\venv\Scripts\python.exe -m unittest tests.test_resource_browser -v`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add src/services/resource_browser.py tests/test_resource_browser.py
git commit -m "feat: add resource browser listing and preview temp management"
```

---

### Task 2: Preview Extraction, Cache Invalidation, and Spine Set Detection

**Files:**
- Modify: `src/services/resource_browser.py`
- Modify: `tests/test_resource_browser.py`

**Interfaces:**
- Consumes: Task 1 functions; `src.services.assetstudio_service.AssetStudioService`, `src.services.asset_matcher.is_atlas_text`, `src.services.asset_matcher.is_skeleton_json`, `src.services.asset_matcher.is_png`, `src.utils.spine_utils.parse_spine_atlas`, `src.services.library_service.library_root_for`
- Produces (in `src/services/resource_browser.py`):
  - `is_preview_running() -> bool`
  - `is_cache_key_busy(cache_key: str) -> bool`
  - `resolve_preview_image(output_root: str | Path, cache_key: str, rel_path: str) -> Path`
  - `inspect_preview_dir(preview_dir: Path, filename: str, cache_key: str, library_root: Path | None = None) -> dict`
  - `preview_bundle(ab_folder: str | Path, filename: str, config: AppConfig, output_root: str | Path, force: bool = False) -> dict`

- [ ] **Step 1: Write failing tests in `tests/test_resource_browser.py`**

Add `ResourceBrowserPreviewAndSpineTests`:
- `test_preview_extracts_detects_spine_and_reuses_cache`:
  - Mock `AssetStudioService.extract_bundle` to write a Texture2D PNG (`nora_halloween.png`, 64x64), atlas (`nora_halloween.atlas.asset` referencing `nora_halloween.png` with `size: 64,64`), skeleton (`nora_halloween.skel.asset`), and an unrelated texture (`ui_icon.png`, 32x32) into `output_dir`.
  - Call `preview_bundle(ab_folder, "activities_spine_nora_halloween_1.ab", config, output_root)`.
  - Assert `from_cache is False`, `image_count == 2`, `spine_count == 1`, `complete_spine_count == 1`, `len(unmatched_images) == 1`.
  - Assert the Spine item has `complete is True`, `has_skeleton is True`, `has_atlas is True`, `has_texture is True`, `default_export_id == "nora_halloween"`, and `preview_image_url` starts with `/api/resource-browser/preview-image?key=`.
  - Call `preview_bundle` a second time without modifying the `.ab`: assert `from_cache is True` and `extract_bundle` was NOT called again.
- `test_preview_invalidates_stale_cache_when_source_ab_changes`:
  - Modify the `.ab` file bytes (changing size/mtime), then call `preview_bundle(..., force=False)`.
  - Assert `from_cache is False` and `extract_bundle` WAS called again.
- `test_preview_failure_cleans_partial_dir_and_leaves_no_meta`:
  - Mock `AssetStudioService.extract_bundle` to return `(False, "cmd", "", "err")` after creating a partial file.
  - Assert `preview_bundle` raises `RuntimeError`, and `<cache_key>/preview_meta.json` and `<cache_key>/raw/` do not exist.
- `test_inspect_default_export_id_avoids_library_collision_and_handles_multi_spine`:
  - Create existing `library_root / "heroes" / "earlyres_hero1004"` and `library_root / "heroes" / "skin_a"`.
  - Inspect a preview dir for `earlyres_roles_showroles_spine_hero1004_depend_1.ab` containing `hero1004.skel.asset` + `hero1004.atlas.asset` + `hero1004.png` AND a second Spine set `skin_a.skel` + `skin_a.atlas` + `skin_a.png`.
  - Assert `hero1004` gets `default_export_id == "earlyres_hero1004_2"` (namespaced AND disambiguated against `library/heroes/`) and `skin_a` gets `default_export_id == "skin_a_2"`.
- `test_resolve_preview_image_blocks_traversal_and_non_images`:
  - Assert valid `.png` inside `<cache_key>/raw/` resolves cleanly.
  - Assert `../preview_meta.json` and `TextAsset/hero.skel.asset` raise `ValueError`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.\venv\Scripts\python.exe -m unittest tests.test_resource_browser -v`
Expected: FAIL with `ImportError` / missing functions

- [ ] **Step 3: Implement preview extraction, active-preview tracking, image resolver, and Spine detection in `src/services/resource_browser.py`**

Implement the exact signatures in the Interfaces block:
- Track active preview extractions with a threading lock + `_active_preview_keys: set[str]` so `is_preview_running()` and `is_cache_key_busy(cache_key)` are thread-safe, and update `delete_preview_temp` to raise `PermissionError` (mapped to HTTP 409 in Task 4) if a target key (or any key on full wipe) is busy.
- `preview_bundle`:
  - Validate source `.ab` via `validate_bundle_filename`, compute `cache_key`, check `preview_meta.json` against `(filename, stat.st_size, stat.st_mtime_ns)` when `force=False` (return `from_cache=True` on match).
  - Serialize fresh extraction under `_extract_lock` while recording `cache_key` in `_active_preview_keys` (always cleared in `finally`).
  - Extract into a staging directory inside `<cache_key>/raw_staging/` using `AssetStudioService` fallback loop (`config.assetstudio_fallback_export_types`, `include_types=True` then `False` if `config.assetstudio_try_without_types`), stopping at the first attempt where `extracted and file_count > 0 and "nothing exported" not in output_lower`.
  - On success: atomically replace `<cache_key>/raw/` and write `preview_meta.json`, returning inspection results plus `from_cache`, `extracted_at`, `temp_size`, and `preview_dir` (resolved path string of `<cache_key>/raw` for the UI's "開啟暫存資料夾" action). On failure: remove `raw_staging/` (and `<cache_key>/` if no prior valid `preview_meta.json` exists) and raise `RuntimeError`.
- `inspect_preview_dir`:
  - Discover images (`.png`, `.jpg`, `.jpeg`, `.webp`, `.tga`), atlases (`.atlas`, `.atlas.txt`, `.atlas.asset`, `.atlas.prefab`, or `.txt`/`.asset`/`.prefab` passing `is_atlas_text`), and skeletons (`.skel`, `.skel.bytes`, `.skel.asset`, `.skel.prefab`, or `.json` passing `is_skeleton_json`).
  - Strip compound suffixes to compute logical stems; pair each atlas with its `parse_spine_atlas` page textures (scoring exact page filename + matching PIL dimensions, fallback to stem match) and matching skeleton (case-insensitive stem match; or single-atlas/single-skeleton fallback when unambiguous). Also surface lone skeletons without an atlas as incomplete items so missing files are visible.
  - Build collision-safe `default_export_id`: sanitize to `[A-Za-z0-9_-]{1,80}`; if stem matches `^hero\d+$` and bundle filename does not start with `roles_showroles_spine_hero`, prepend leading bundle namespace token (first `_`-delimited token); if `library_root / "heroes" / candidate` exists, append `_2`, `_3`, etc.
- `resolve_preview_image`: validate `cache_key`, enforce `_contained` under `<cache_key>/raw`, allow only `{".png", ".jpg", ".jpeg", ".webp", ".tga"}`, raise `FileNotFoundError` if missing.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\venv\Scripts\python.exe -m unittest tests.test_resource_browser -v`
Expected: PASS (all Task 1 + Task 2 tests)

- [ ] **Step 5: Commit**

```bash
git add src/services/resource_browser.py tests/test_resource_browser.py
git commit -m "feat: add resource browser preview extraction and Spine detection"
```

---

### Task 3: Staging Preview Spine Sets into Unified Run Directory & `OrchestratorWorker` `run_id` Support

**Files:**
- Modify: `src/services/orchestrator.py:25-95`
- Modify: `src/services/resource_browser.py`
- Modify: `tests/test_resource_browser.py`

**Interfaces:**
- Consumes: Task 2 `inspect_preview_dir`, `src.services.asset_matcher.strip_unity_skel_header`, `src.services.library_service.library_root_for`, `src.models.HeroBundleGroup`
- Produces:
  - `OrchestratorWorker(config: AppConfig, heroes: list[HeroBundleGroup] = None, mode: str = "extract_only", run_id: str | None = None)` in `src/services/orchestrator.py`
  - `stage_preview_spine_items(cache_key: str, item_ids: list[str] | None, config: AppConfig, output_root: str | Path, custom_ids: dict[str, str] | None = None) -> tuple[str, list[HeroBundleGroup], list[dict]]` in `src/services/resource_browser.py`

- [ ] **Step 1: Write failing tests in `tests/test_resource_browser.py`**

Add `ResourceBrowserStagingTests`:
- `test_stage_multi_page_atlas_and_unity_skel_header_into_single_run`:
  - Build a cached preview dir containing:
    - A `.skel.asset` file with a synthetic Unity header (`b"\x04abcd" + b"\x063.8.75" + b"payload" + b"\x00" * 20`, total >= 30 bytes so `strip_unity_skel_header` strips the 5-byte prefix).
    - A `.atlas.asset` file referencing TWO texture pages: `skin_p1.png` (64x64) and `skin_p2.png` (32x32).
    - Both PNGs in `raw/Texture2D/`.
  - Call `stage_preview_spine_items(cache_key, None, config, output_root, custom_ids={"skin": "holiday_skin"})`.
  - Assert `output_root / "runs" / run_id / "heroes" / "holiday_skin" / "matched"` contains:
    - `holiday_skin.skel` starting with `b"\x063.8.75"` (Unity header stripped)
    - `holiday_skin.atlas`
    - `skin_p1.png`, `skin_p2.png`, AND canonical `holiday_skin.png`
  - Assert returned `HeroBundleGroup` list has 1 item with `hero_id == "holiday_skin"`.
- `test_stage_rejects_library_collision_invalid_id_duplicate_id_and_incomplete_item`:
  - Create `library_root / "heroes" / "existing_hero"`.
  - Assert `custom_ids` targeting `"existing_hero"` raises `FileExistsError` (mapped to HTTP 409).
  - Assert `custom_ids` targeting `"../bad"` raises `ValueError` (mapped to HTTP 400).
  - Assert two selected items mapped to the same custom ID raises `ValueError`.
  - Assert selecting an incomplete Spine item (missing skeleton) raises `ValueError`.
- `test_orchestrator_uses_provided_run_id_for_gif_only`:
  - Verify `OrchestratorWorker(config, heroes, mode="gif_only", run_id="20261201_140000_browse")` sets `self.run_context.run_id == "20261201_140000_browse"` and finds `matched/` inside that exact run directory without creating a separate run folder.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.\venv\Scripts\python.exe -m unittest tests.test_resource_browser -v`
Expected: FAIL with `ImportError` / unexpected keyword argument `run_id`

- [ ] **Step 3: Add optional `run_id` to `OrchestratorWorker` and implement `stage_preview_spine_items`**

- In `src/services/orchestrator.py`:
  - Add `run_id: str | None = None` to `OrchestratorWorker.__init__`, save `self.run_id = run_id`.
  - In `_do_work()`, set `timestamp = self.run_id or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")`.
- In `src/services/resource_browser.py`:
  - Implement `stage_preview_spine_items`:
    - Validate `cache_key` and load `preview_meta.json` (raise `FileNotFoundError` if missing).
    - Inspect preview dir; select requested `item_ids` (or all complete Spine items if `item_ids` is `None` or empty). Raise `ValueError` if no items selected or any selected item is missing/incomplete.
    - Validate every `export_id` against `^[A-Za-z0-9_-]{1,80}$`, reject duplicates within the batch (`ValueError`), and reject any `export_id` already present in `library_root_for(config) / "heroes" / export_id` (`FileExistsError`).
    - Generate unique `run_id = f"{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"`.
    - Stage each item into `output_root / "runs" / run_id / "heroes" / export_id / "matched/"` using `strip_unity_skel_header` (fallback to `shutil.copy2`) for binary skeletons and `shutil.copy2` for `.json` skeletons, `.atlas`, every atlas page texture under its sanitized `page_name`, and canonical `<export_id>.png` if not present.
    - Infer `hero_type` (`"Activity"` if `"activit"` in source bundle filename, else `classify_hero_type(export_id)` when a hero number is present, else `"Activity"`).
    - Return `(run_id, hero_groups, staged_items)`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\venv\Scripts\python.exe -m unittest tests.test_resource_browser tests.test_library_service tests.test_spine_exporter_service -v`
Expected: PASS (all tests; existing Windows symlink test may skip as usual)

- [ ] **Step 5: Commit**

```bash
git add src/services/orchestrator.py src/services/resource_browser.py tests/test_resource_browser.py
git commit -m "feat: stage browser preview Spine assets into unified OrchestratorWorker run"
```

---

### Task 4: FastAPI Endpoints & Concurrency Guards in `server/app.py`

**Files:**
- Modify: `server/app.py:748-760` (guard `/api/clean-generated` with `is_preview_running()`) and append Resource Browser route section before `if __name__ == "__main__":`
- Modify: `tests/test_resource_browser.py`

**Interfaces:**
- Consumes: Task 1–3 exports from `src.services.resource_browser`; `OrchestratorWorker`, `active_worker`, `worker_status`, `log_queue`, `get_config` in `server/app.py`
- Produces (HTTP API in `server/app.py`):
  - `GET /api/resource-browser/files?q=&category=all&sort=name&order=asc&page=1&page_size=100`
  - `POST /api/resource-browser/preview` body `{"filename": str, "force": bool = False}`
  - `GET /api/resource-browser/preview-image?key=&path=`
  - `POST /api/resource-browser/export-gif` body `{"cache_key": str, "item_ids": list[str] | None = None, "custom_ids": dict[str, str] | None = None}`
  - `GET /api/resource-browser/temp-status`
  - `DELETE /api/resource-browser/temp`
  - `DELETE /api/resource-browser/temp/{cache_key}`

- [ ] **Step 1: Write failing API handler tests in `tests/test_resource_browser.py`**

Add `ResourceBrowserApiTests` (following the direct `asyncio.run(server.api_...)` + `patch.object` style in `tests/test_library_api.py`):
- `test_api_list_files_requires_valid_folder_and_returns_paginated_items`:
  - Missing `asset_bundle_folder` raises `HTTPException(400)`.
  - Valid folder returns `items`, `counts`, `total_files`, `total_pages`.
- `test_api_preview_allows_cached_read_during_job_but_blocks_uncached_extraction`:
  - With `worker_status["running"] = True`:
    - Uncached `.ab` raises `HTTPException(409)`.
    - Already-cached `.ab` succeeds with `from_cache is True`.
- `test_api_preview_image_serves_png_and_rejects_traversal`:
  - Valid key/path returns `FileResponse`.
  - Traversal `path="../preview_meta.json"` raises `HTTPException(400)`.
- `test_api_export_gif_launches_worker_and_rejects_collisions_and_running_job`:
  - With `worker_status["running"] = True`, raises `HTTPException(409)`.
  - With `export_id` existing in `library/heroes/`, raises `HTTPException(409)`.
  - With valid cached Spine item and mocked `OrchestratorWorker`, starts worker with `mode="gif_only"` and matching `run_id`, returning `status="started"` and `hero_ids`.
- `test_api_clean_generated_and_temp_delete_block_during_active_preview`:
  - Patch `is_preview_running` to return `True`.
  - Assert `api_clean_generated()` raises `HTTPException(409)`.
  - Assert `api_delete_all_browser_temp()` raises `HTTPException(409)`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.\venv\Scripts\python.exe -m unittest tests.test_resource_browser -v`
Expected: FAIL with `AttributeError` on missing server endpoints

- [ ] **Step 3: Implement Resource Browser endpoints and concurrency guards in `server/app.py`**

- Update `api_clean_generated()` to also check `is_preview_running()` and raise `HTTPException(409, "Cannot clean output while a preview extraction is running")`.
- Add Pydantic models `BrowserPreviewRequest` and `BrowserExportGifRequest`.
- Implement the 7 routes in `server/app.py`:
  - `api_browser_files`: validate `asset_bundle_folder` exists (else 400), call `list_bundle_files(...)`.
  - `api_browser_preview`: validate folder & filename (400/404); if cache miss (or `force=True`) and `worker_status["running"] or (active_worker and active_worker.isRunning())`, raise `HTTPException(409, "A job is already running")`; run `preview_bundle(...)` in `asyncio.to_thread(...)` (returning `preview_dir` for Explorer open); map `ValueError` -> 400, `FileNotFoundError` -> 404, `RuntimeError` -> 500.
  - `api_browser_preview_image`: call `resolve_preview_image(...)`, map `ValueError` -> 400, `FileNotFoundError` -> 404, return `FileResponse`.
  - `api_browser_export_gif`: refuse with 409 if `active_worker` / `worker_status["running"]`; call `stage_preview_spine_items(...)` (map `FileNotFoundError` -> 404, `FileExistsError` -> 409, `ValueError` -> 400); launch `OrchestratorWorker(config, heroes, mode="gif_only", run_id=run_id)` with the same `worker_status` / `logger.log_signal` / `on_finished` wiring as `api_run`, setting `worker_status["mode"] = "browser_gif"`.
  - `api_browser_temp_status`: return `get_preview_temp_status(config.output_root)`.
  - `api_delete_all_browser_temp`: refuse with 409 if `worker_status["running"]` or `is_preview_running()`, else call `delete_preview_temp(config.output_root)`.
  - `api_delete_single_browser_temp(cache_key)`: refuse with 409 if `is_cache_key_busy(cache_key)`, else call `delete_preview_temp(config.output_root, cache_key)` (map `ValueError` -> 400, `PermissionError` -> 409).

- [ ] **Step 4: Run all Python tests to verify they pass**

Run: `.\venv\Scripts\python.exe -m unittest tests.test_resource_browser tests.test_library_api tests.test_library_service tests.test_spine_exporter_service -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add server/app.py tests/test_resource_browser.py
git commit -m "feat: expose resource browser API endpoints and preview concurrency guards"
```

---

### Task 5: Frontend "資源瀏覽" Tab, Preview & Export UI, Temp Controls, and 6-Locale i18n

**Files:**
- Modify: `server/templates/index.html`
- Create: `tests/resource-browser.test.mjs`

**Interfaces:**
- Consumes: Task 4 HTTP API endpoints under `/api/resource-browser/*`, existing `api()`, `t()`, `switchTab()`, `appendLog()`, `POST /api/open-folder`
- Produces (in `server/templates/index.html`):
  - Nav tab `data-tab="browser"` (`tab.browser`: `資源瀏覽`) and container `#tab-browser`
  - i18n keys `tab.browser` and `browser.*` across `zh-TW`, `zh-CN`, `en`, `ja`, `ko`, `ru`
  - JS controller functions: `loadBrowserFiles()`, `onBrowserSearchInput()`, `setBrowserCategory(cat)`, `setBrowserSort(value)`, `changeBrowserPage(delta)`, `previewBrowserFile(filename, force)`, `exportBrowserSpine(itemIds)`, `loadBrowserTempStatus()`, `deleteBrowserTemp(cacheKey)`

- [ ] **Step 1: Write failing UI tests in `tests/resource-browser.test.mjs`**

Follow the `node:test` + `vm` pattern from `tests/library-media.test.mjs` to test the actual Resource Browser JS functions extracted from `server/templates/index.html`:
- `test('loads files with query/category/sort/page params and renders counts and cache indicator')`
- `test('clicking a file triggers POST /api/resource-browser/preview and renders Spine cards + unmatched images')`
- `test('export validates custom export ID against [A-Za-z0-9_-]+ before posting to /api/resource-browser/export-gif')`
- `test('delete single and clean-all temp call DELETE endpoints and refresh temp status & file list')`
- `test('all 6 locales define tab.browser and browser.* keys')`

- [ ] **Step 2: Run UI test to verify it fails**

Run: `node --test tests/resource-browser.test.mjs`
Expected: FAIL (missing Resource Browser section / functions in `server/templates/index.html`)

- [ ] **Step 3: Implement the "資源瀏覽" tab, UI logic, and 6-locale i18n in `server/templates/index.html`**

- Add nav tab `data-tab="browser"` between `activities` and `diff` in `<nav>`.
- Add `#tab-browser` two-pane layout using existing `.card`, `.btn`, `.input`, `.badge`, and `var(--...)` styles:
  - Top bar: heading + configured folder display, live temp status pill (`cache_count` + formatted MB), **清理預覽暫存** (`btn-danger`), **重新整理** (`btn-secondary`).
  - Left pane: debounced search input (250ms), 5 filter chips (`all`, `spine`, `hero`, `activity`, `other`) showing live counts, sort dropdown (`name:asc`, `name:desc`, `size:desc`, `modified:desc`), scrollable list of paginated `.ab` rows (filename, size, category badges, cached indicator), Prev/Next pagination footer.
  - Right pane:
    - Empty state hint / loading spinner state (disabling duplicate clicks on the same file while loading).
    - Selected file header: filename, size, cache status badge, **重新預覽** (`force=true`), **刪除此暫存**, **開啟暫存資料夾**.
    - **Spine 組合區**: cards showing matched texture thumbnail, Spine stem, completeness badges (`骨架` / `圖集` / `貼圖`), editable target export ID input (defaulting to `default_export_id`), selection checkbox (disabled when incomplete), per-card **轉 GIF** button, and batch bar (`全選完整項目` / `清除` / `匯出選取為 GIF`). On successful export start, append log and switch to `run` tab (matching Activities/Diff behavior).
    - **圖片預覽區**: zoom toggle (S / M / L) and clickable texture thumbnails opening the full preview image in a new tab.
- Wire `switchTab('browser')` to call `loadBrowserFiles()` and `loadBrowserTempStatus()`, and add `browser_gif` label handling in the status poller.
- Add `tab.browser` and `browser.*` translations to all 6 locales (`zh-TW`, `zh-CN`, `en`, `ja`, `ko`, `ru`).
- Ensure the JS block is clearly delimited with `// Resource Browser` / `// End Resource Browser` comments (and keep existing `stopGifPlayback`..`deletingLibraryHeroes` boundaries untouched so `tests/library-media.test.mjs` continues passing).

- [ ] **Step 4: Run all UI & Python tests to verify everything passes**

Run:
```bash
node --test tests/resource-browser.test.mjs tests/library-media.test.mjs tests/spine-exporter-loader.test.mjs
.\venv\Scripts\python.exe -m unittest tests.test_resource_browser tests.test_library_api tests.test_library_service tests.test_spine_exporter_service -v
```
Expected: All Node.js and Python tests PASS.

- [ ] **Step 5: Live smoke verification against local FastAPI server**

Start `server/app.py` and probe `/`, `/api/resource-browser/files?category=spine&page_size=5`, and `/api/resource-browser/temp-status` in the same command, verify HTTP 200 and expected JSON keys, then stop the server.

- [ ] **Step 6: Commit**

```bash
git add server/templates/index.html tests/resource-browser.test.mjs
git commit -m "feat: add Resource Browser UI tab with preview, GIF export, and temp cleanup"
```
