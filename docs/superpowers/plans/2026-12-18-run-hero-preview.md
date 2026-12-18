# Run Tab Hero PNG Preview Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add on-demand PNG texture preview with temp caching and cleanup directly inside the Run tab hero list, reusing the Resource Browser's AssetStudio caching and safety patterns.

**Architecture:** Introduce a focused `src/services/hero_preview.py` service that extracts Texture2D PNGs for a hero's complete bundle group (1 prefab `.ab` or 2 split spine `.ab` files) into `output/temp/hero_preview/<hero_id>/`, wire FastAPI routes and shared preview/job concurrency guards in `server/app.py`, and render a collapsible right-hand preview panel with per-hero preview buttons and temp cleanup controls in `server/templates/index.html`.

**Tech Stack:** Python 3.10, FastAPI, AssetStudio CLI, Pillow, Tailwind CSS + vanilla JS, unittest, Node `node:test`.

**Spec:** `docs/superpowers/specs/2026-12-18-run-hero-preview-design.md`

## Global Constraints

- Preview only extracts PNG/image textures — never invoke Spine CLI or `spine-exporter`.
- Temp cache lives strictly under `output/temp/hero_preview/<hero_id>/` and validates all paths with `_contained()` and `[A-Za-z0-9_-]+` hero IDs.
- Clicking Preview on a hero card must never toggle the hero's selection checkbox.
- Cached previews remain readable while a job is running; uncached extraction returns HTTP 409 when a job is running.
- Active hero preview extraction blocks concurrent jobs and temp cleanup (`409`) identically to Resource Browser preview.
- All 6 locales (`zh-TW`, `zh-CN`, `en`, `ja`, `ko`, `ru`) must define all new UI i18n keys.

## Review Focus

- Hero spans 2 `.ab` files where only 1 of them contains Texture2D PNGs: extraction must succeed across the group without failing when the atlas/material `.ab` exports 0 textures.
- Texture2D-only extraction yields 0 images on an unusual bundle: must automatically fall back to `Convert` without `--types` before reporting failure.
- Source `.ab` file changes size or mtime after game update: cached preview must invalidate automatically.
- Force re-preview fails mid-way (extraction error or rename error): existing valid `raw/` cache must remain intact and no orphan temp directory left behind.
- Rapidly clicking Preview on hero A then hero B: slower response for A must not overwrite B's preview panel.

---

### Task 1: Hero PNG Preview Backend Service

**Files:**
- Create: `src/services/hero_preview.py`
- Test: `tests/test_hero_preview.py`

**Interfaces:**
- Consumes: `HeroScanner.scan()`, `AssetStudioService.validate()`, `AssetStudioService.extract_bundle()`, `asset_matcher.is_png()`, `library_service._contained()`, `library_service.validate_tree()`
- Produces:
  - `HERO_PREVIEW_TEMP_REL: Path`
  - `is_hero_preview_running() -> bool`
  - `is_hero_preview_busy(hero_id: str) -> bool`
  - `validate_hero_preview_id(hero_id: str) -> str`
  - `get_cached_hero_ids(output_root: str | Path) -> set[str]`
  - `is_hero_preview_cached(ab_folder: str | Path, hero_id: str, output_root: str | Path) -> bool`
  - `preview_hero(ab_folder: str | Path, hero_id: str, config, output_root: str | Path, force: bool = False) -> dict`
  - `resolve_hero_preview_image(output_root: str | Path, hero_id: str, rel_path: str) -> Path`
  - `get_hero_preview_temp_status(output_root: str | Path) -> dict`
  - `delete_hero_preview_temp(output_root: str | Path, hero_id: str | None = None) -> dict`

- [ ] **Step 1: Write failing unit tests in `tests/test_hero_preview.py`** covering split 2-file hero preview (1 file has PNG, 1 has none), single-file prefab preview, Texture2D fallback to without-types, cache reuse & source-change invalidation, failure rollback preserving existing cache, path traversal rejection, and single/all temp deletion.
- [ ] **Step 2: Run `venv\Scripts\python.exe -m unittest tests\test_hero_preview.py -v`** and verify RED (`ModuleNotFoundError: No module named 'src.services.hero_preview'`).
- [ ] **Step 3: Implement `src/services/hero_preview.py`** with per-bundle extraction, Texture2D-first config copy + fallback, atomic staging swap, fingerprint caching, and strict path containment.
- [ ] **Step 4: Re-run `tests/test_hero_preview.py`** and verify GREEN.

---

### Task 2: FastAPI Routes & Shared Concurrency Guards

**Files:**
- Modify: `server/app.py`
- Test: `tests/test_hero_preview.py`

**Interfaces:**
- Consumes: all functions from `src/services/hero_preview.py`
- Produces:
  - `GET /api/heroes` (adds `is_cached: bool`, `hero_name: str`)
  - `POST /api/heroes/{hero_id}/preview` (`{"force": false}`)
  - `GET /api/heroes/{hero_id}/preview-image?path=...`
  - `GET /api/hero-preview/temp-status`
  - `DELETE /api/hero-preview/temp`
  - `DELETE /api/hero-preview/temp/{hero_id}`

- [ ] **Step 1: Add failing API tests to `tests/test_hero_preview.py`** verifying `/api/heroes` returns `is_cached` and `hero_name`, cached read succeeds during running job while uncached preview returns 409, active hero preview blocks `/api/run`, `/api/clean-generated`, and `/api/hero-preview/temp`, and `/api/heroes/{hero_id}/preview-image` rejects traversal.
- [ ] **Step 2: Run `tests/test_hero_preview.py`** and verify the new API tests FAIL.
- [ ] **Step 3: Wire routes and `_any_preview_running()` guard in `server/app.py`**.
- [ ] **Step 4: Run full Python test suite `venv\Scripts\python.exe -m unittest discover -s tests -v`** and verify GREEN.

---

### Task 3: Run Tab Collapsible Preview Panel & i18n

**Files:**
- Modify: `server/templates/index.html`
- Test: `tests/hero-preview.test.mjs`

**Interfaces:**
- Consumes: `/api/heroes`, `/api/heroes/{hero_id}/preview`, `/api/hero-preview/temp-status`, `DELETE /api/hero-preview/temp[/{hero_id}]`
- Produces:
  - `previewHero(heroId, force)`, `toggleHeroPreviewPanel(forceOpen)`, `deleteHeroPreviewTemp(heroId)`, `loadHeroPreviewTempStatus()`, `setHeroPreviewZoom(size)`
  - i18n keys `run.preview.*` across all 6 locales (`zh-TW`, `zh-CN`, `en`, `ja`, `ko`, `ru`)

- [ ] **Step 1: Write failing Node.js test `tests/hero-preview.test.mjs`** verifying preview button uses `stopPropagation` + `preventDefault`, calling `previewHero` expands panel and renders PNG cards + marks cached, stale out-of-order response does not overwrite newer hero, deleting temp clears panel & updates pill, and all 6 locales include the new `run.preview.*` keys.
- [ ] **Step 2: Run Node.js test** and verify FAIL.
- [ ] **Step 3: Implement Run tab preview UI, JS logic, and 6-locale i18n in `server/templates/index.html`**.
- [ ] **Step 4: Run all Python and Node.js tests + live check on real `StreamingAssets\ab`**, then update `work_report/` and commit.
