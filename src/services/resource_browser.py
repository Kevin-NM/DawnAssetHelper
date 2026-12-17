"""Resource browser service: list AssetBundles, manage preview temp cache, detect Spine sets, and stage for GIF export."""
from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
import re
import shutil
import threading
import uuid
from pathlib import Path
from urllib.parse import quote

from PIL import Image

from src.models import HeroBundleGroup
from src.services.asset_matcher import is_atlas_text, is_png, is_skeleton_json, strip_unity_skel_header
from src.services.assetstudio_service import AssetStudioService
from src.services.hero_scanner import classify_hero_type, parse_hero_number
from src.services.library_service import _contained, library_root_for, validate_tree
from src.services.logger_service import logger
from src.utils.spine_utils import parse_spine_atlas

PREVIEW_TEMP_REL = Path("temp") / "browser_preview"
CACHE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
EXPORT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
VALID_CATEGORIES = ("all", "spine", "hero", "activity", "other")
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".tga"}
COMPOUND_ATLAS_SUFFIXES = (".atlas.txt", ".atlas.asset", ".atlas.prefab", ".atlas")
COMPOUND_SKEL_SUFFIXES = (".skel.bytes", ".skel.asset", ".skel.prefab", ".skel")

_state_lock = threading.Lock()
_extract_lock = threading.Lock()
_active_preview_keys: set[str] = set()


def is_preview_running() -> bool:
    with _state_lock:
        return bool(_active_preview_keys)


def is_cache_key_busy(cache_key: str) -> bool:
    with _state_lock:
        return cache_key in _active_preview_keys


def make_cache_key(filename: str) -> str:
    """Create a deterministic, filesystem-safe cache key for an AssetBundle filename."""
    stem = Path(filename).stem
    sanitized = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_") or "bundle"
    sanitized = sanitized[:48]
    digest = hashlib.sha1(filename.encode("utf-8")).hexdigest()[:8]
    return f"{sanitized}_{digest}"


def _validate_cache_key(cache_key: str) -> str:
    if not cache_key or not CACHE_KEY_RE.fullmatch(cache_key):
        raise ValueError("Invalid cache key")
    return cache_key


def _preview_root(output_root: str | Path) -> Path:
    root = Path(output_root).resolve()
    return _contained(root, root / PREVIEW_TEMP_REL)


def validate_bundle_filename(ab_folder: str | Path, filename: str) -> Path:
    """Validate that filename is a plain .ab file directly contained inside ab_folder."""
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        raise ValueError("Invalid bundle filename")
    if Path(filename).name != filename or not filename.lower().endswith(".ab"):
        raise ValueError("Filename must be a top-level .ab file")
    root = Path(ab_folder).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"AssetBundle folder not found: {ab_folder}")
    candidate = _contained(root, root / filename)
    if not candidate.is_file():
        raise FileNotFoundError(f"Bundle file not found: {filename}")
    return candidate


def classify_bundle_tags(filename: str) -> list[str]:
    """Return non-exclusive filter tags for a bundle filename."""
    lower = filename.lower()
    tags: list[str] = []
    if "spine" in lower:
        tags.append("spine")
    if "hero" in lower:
        tags.append("hero")
    if "activit" in lower:
        tags.append("activity")
    if not tags:
        tags.append("other")
    return tags


def list_bundle_files(
    ab_folder: str | Path,
    output_root: str | Path,
    query: str = "",
    category: str = "all",
    sort_by: str = "name",
    sort_order: str = "asc",
    page: int = 1,
    page_size: int = 100,
) -> dict:
    """Scan top-level .ab files in ab_folder with filtering, sorting, pagination, and cache indicators."""
    folder = Path(ab_folder).resolve()
    if not folder.is_dir():
        raise FileNotFoundError(f"AssetBundle folder not found: {ab_folder}")

    if category not in VALID_CATEGORIES:
        category = "all"
    if sort_by not in ("name", "size", "modified"):
        sort_by = "name"
    reverse = sort_order == "desc"
    page = max(1, int(page))
    page_size = max(1, min(500, int(page_size)))

    preview_root = _preview_root(output_root)
    cached_keys: set[str] = set()
    if preview_root.is_dir():
        with os.scandir(preview_root) as it:
            for entry in it:
                entry_path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False) and (entry_path / "preview_meta.json").is_file() and (entry_path / "raw").is_dir():
                    cached_keys.add(entry.name)

    counts = {k: 0 for k in VALID_CATEGORIES}
    q_lower = (query or "").strip().lower()
    matched: list[dict] = []

    with os.scandir(folder) as it:
        for entry in it:
            if not entry.name.lower().endswith(".ab"):
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue

            tags = classify_bundle_tags(entry.name)
            counts["all"] += 1
            for tag in tags:
                counts[tag] += 1

            if category != "all" and category not in tags:
                continue
            if q_lower and q_lower not in entry.name.lower():
                continue

            cache_key = make_cache_key(entry.name)
            matched.append({
                "filename": entry.name,
                "size": st.st_size,
                "modified": st.st_mtime,
                "tags": tags,
                "cache_key": cache_key,
                "is_cached": cache_key in cached_keys,
            })

    if sort_by == "size":
        matched.sort(key=lambda item: (item["size"], item["filename"].lower()), reverse=reverse)
    elif sort_by == "modified":
        matched.sort(key=lambda item: (item["modified"], item["filename"].lower()), reverse=reverse)
    else:
        matched.sort(key=lambda item: item["filename"].lower(), reverse=reverse)

    filtered_count = len(matched)
    total_pages = max(1, math.ceil(filtered_count / page_size)) if filtered_count else 1
    page = min(page, total_pages)
    start = (page - 1) * page_size
    page_items = matched[start : start + page_size]

    return {
        "folder": str(folder),
        "total_files": counts["all"],
        "counts": counts,
        "filtered_count": filtered_count,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "items": page_items,
    }


def _dir_stats(directory: Path) -> tuple[int, int]:
    file_count = 0
    total_size = 0
    for path in directory.rglob("*"):
        if path.is_file():
            file_count += 1
            try:
                total_size += path.stat().st_size
            except OSError:
                pass
    return file_count, total_size


def get_preview_temp_status(output_root: str | Path) -> dict:
    """Return cached preview count, file count, total bytes, and item metadata."""
    preview_root = _preview_root(output_root)
    if not preview_root.is_dir():
        return {"cache_count": 0, "file_count": 0, "total_size": 0, "items": []}

    items = []
    total_files = 0
    total_size = 0
    for entry in sorted(preview_root.iterdir()):
        if not entry.is_dir() or not CACHE_KEY_RE.fullmatch(entry.name):
            continue
        meta_path = entry / "preview_meta.json"
        if not meta_path.is_file() or not (entry / "raw").is_dir():
            continue
        meta = {}
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        f_count, size = _dir_stats(entry)
        total_files += f_count
        total_size += size
        items.append({
            "cache_key": entry.name,
            "filename": meta.get("filename", entry.name),
            "size": size,
            "file_count": f_count,
            "extracted_at": meta.get("extracted_at", ""),
        })

    items.sort(key=lambda x: x["extracted_at"], reverse=True)
    return {
        "cache_count": len(items),
        "file_count": total_files,
        "total_size": total_size,
        "items": items,
    }


def delete_preview_temp(output_root: str | Path, cache_key: str | None = None) -> dict:
    """Delete one cached preview bundle or the entire browser preview temp directory."""
    root = Path(output_root).resolve()
    preview_root = _preview_root(root)

    if cache_key is not None:
        _validate_cache_key(cache_key)
        if is_cache_key_busy(cache_key):
            raise PermissionError("Preview extraction is currently running for this bundle")
        target = _contained(preview_root, preview_root / cache_key)
        if not target.exists():
            return {"status": "ok", "removed_count": 0, "freed_bytes": 0}
        validate_tree(root, target)
        _, freed_bytes = _dir_stats(target)
        shutil.rmtree(target)
        return {"status": "ok", "removed_count": 1, "freed_bytes": freed_bytes}

    if is_preview_running():
        raise PermissionError("Cannot clean preview temp while a preview extraction is running")
    if not preview_root.exists():
        return {"status": "ok", "removed_count": 0, "freed_bytes": 0}

    validate_tree(root, preview_root)
    cache_dirs = [p for p in preview_root.iterdir() if p.is_dir()]
    _, freed_bytes = _dir_stats(preview_root)
    shutil.rmtree(preview_root)
    return {"status": "ok", "removed_count": len(cache_dirs), "freed_bytes": freed_bytes}


def resolve_preview_image(output_root: str | Path, cache_key: str, rel_path: str) -> Path:
    """Resolve an extracted preview image path strictly inside <preview_root>/<cache_key>/raw."""
    _validate_cache_key(cache_key)
    if not rel_path:
        raise ValueError("Missing preview image path")
    relative = Path(rel_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Invalid preview image path")

    raw_root = _contained(_preview_root(output_root), _preview_root(output_root) / cache_key / "raw")
    image_path = _contained(raw_root, raw_root / relative)
    if not image_path.is_file():
        raise FileNotFoundError("Preview image not found")
    if image_path.suffix.lower() not in IMAGE_EXTENSIONS and not is_png(image_path):
        raise ValueError("Only image files can be served for preview")
    return image_path


def _preview_image_url(cache_key: str, rel_posix: str) -> str:
    return f"/api/resource-browser/preview-image?key={quote(cache_key, safe='')}&path={quote(rel_posix, safe='')}"


def _logical_stem(filename: str) -> str:
    lower = filename.lower()
    for suffix in COMPOUND_ATLAS_SUFFIXES + COMPOUND_SKEL_SUFFIXES:
        if lower.endswith(suffix):
            return filename[: len(filename) - len(suffix)]
    stem = Path(filename).stem
    if stem.lower().endswith("_atlas"):
        return stem[:-6]
    return stem


def _is_atlas_file(path: Path) -> bool:
    if path.suffix.lower() == ".json":
        return False
    lower = path.name.lower()
    if any(lower.endswith(s) for s in COMPOUND_ATLAS_SUFFIXES) or "_atlas" in lower:
        return is_atlas_text(path)
    if path.suffix.lower() in (".txt", ".asset", ".prefab") and is_atlas_text(path):
        return True
    return False


def _is_skeleton_file(path: Path) -> bool:
    lower = path.name.lower()
    if any(lower.endswith(s) for s in COMPOUND_SKEL_SUFFIXES):
        return True
    if path.suffix.lower() == ".json" and is_skeleton_json(path):
        return True
    return False


def _match_texture_for_page(page, texture_paths: list[Path], atlas_path: Path, stem_lower: str) -> Path | None:
    best_tex = None
    best_score = -1
    page_name_lower = page.page_name.lower()
    page_stem_lower = Path(page.page_name).stem.lower()

    for tex in texture_paths:
        score = 0
        tex_lower = tex.name.lower()
        tex_stem_lower = tex.stem.lower()
        if tex_lower == page_name_lower:
            score += 100
        elif tex_stem_lower == page_stem_lower or page_name_lower in tex_lower:
            score += 60
        elif tex_stem_lower == stem_lower:
            score += 40

        if tex.parent == atlas_path.parent:
            score += 30

        if page.width > 0 and page.height > 0:
            try:
                with Image.open(tex) as img:
                    if img.size == (page.width, page.height):
                        score += 100
                    else:
                        score -= 500
            except Exception:
                pass

        if score > best_score:
            best_score = score
            best_tex = tex

    return best_tex if best_score > 0 else None


def _build_default_export_id(stem: str, bundle_filename: str, library_root: Path | None, used_ids: set[str]) -> str:
    sanitized = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_") or "res_spine"
    if re.fullmatch(r"hero\d+", sanitized, re.IGNORECASE) and not bundle_filename.lower().startswith("roles_showroles_spine_hero"):
        ns = re.sub(r"[^A-Za-z0-9_-]+", "_", bundle_filename.split("_")[0]).strip("_")
        if ns and not sanitized.lower().startswith(f"{ns.lower()}_"):
            sanitized = f"{ns}_{sanitized}"
    base = sanitized[:72]

    def _taken(candidate: str) -> bool:
        if candidate in used_ids:
            return True
        if library_root is not None and (library_root / "heroes" / candidate).exists():
            return True
        return False

    candidate = base
    idx = 2
    while _taken(candidate):
        suffix = f"_{idx}"
        candidate = f"{base[:80 - len(suffix)]}{suffix}"
        idx += 1
    used_ids.add(candidate)
    return candidate


def inspect_preview_dir(
    preview_dir: Path,
    filename: str,
    cache_key: str,
    library_root: Path | None = None,
) -> dict:
    """Inspect an extracted preview raw/ directory and return images and grouped Spine items."""
    raw_dir = Path(preview_dir).resolve()
    all_files = sorted((p for p in raw_dir.rglob("*") if p.is_file()), key=lambda p: p.relative_to(raw_dir).as_posix().lower())

    image_paths: list[Path] = []
    atlas_paths: list[Path] = []
    skeleton_paths: list[Path] = []

    for p in all_files:
        if p.suffix.lower() in IMAGE_EXTENSIONS or is_png(p):
            image_paths.append(p)
        elif _is_atlas_file(p):
            atlas_paths.append(p)
        elif _is_skeleton_file(p):
            skeleton_paths.append(p)

    skel_by_stem: dict[str, list[Path]] = {}
    for s in skeleton_paths:
        skel_by_stem.setdefault(_logical_stem(s.name).lower(), []).append(s)

    def _skel_rank(p: Path) -> tuple[int, int]:
        n = p.name.lower()
        if n.endswith((".skel.asset", ".skel.prefab", ".skel.bytes")):
            rank = 3
        elif n.endswith(".skel"):
            rank = 2
        else:
            rank = 1
        return (rank, p.stat().st_size if p.exists() else 0)

    png_textures = [p for p in image_paths if p.suffix.lower() == ".png" or is_png(p)]
    matched_image_paths: set[Path] = set()
    used_skeletons: set[Path] = set()
    used_item_ids: set[str] = set()
    used_export_ids: set[str] = set()
    spine_items: list[dict] = []

    def _unique_item_id(stem: str) -> str:
        base = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_") or "spine"
        candidate = base[:64]
        idx = 2
        while candidate in used_item_ids:
            candidate = f"{base[:58]}_{idx}"
            idx += 1
        used_item_ids.add(candidate)
        return candidate

    parsed_atlases = [(atlas, parse_spine_atlas(atlas)) for atlas in atlas_paths]
    parsed_atlases.sort(
        key=lambda pair: (
            not bool(pair[1].get("pages")),
            pair[0].relative_to(raw_dir).as_posix().lower(),
        )
    )

    for atlas, atlas_data in parsed_atlases:
        stem = _logical_stem(atlas.name)
        stem_lower = stem.lower()
        pages = atlas_data.get("pages", [])

        # Match skeleton
        skel_cands = [s for s in skel_by_stem.get(stem_lower, []) if s not in used_skeletons]
        if not skel_cands and len(atlas_paths) == 1 and len(skeleton_paths) == 1 and skeleton_paths[0] not in used_skeletons:
            skel_cands = [skeleton_paths[0]]
        selected_skel = max(skel_cands, key=_skel_rank) if skel_cands else None
        if selected_skel:
            used_skeletons.add(selected_skel)

        # Match textures for all atlas pages
        page_entries: list[dict] = []
        matched_tex_rels: list[str] = []
        all_pages_matched = bool(pages)
        for page in pages:
            tex = _match_texture_for_page(page, png_textures, atlas, stem_lower)
            if tex:
                rel = tex.relative_to(raw_dir).as_posix()
                matched_image_paths.add(tex)
                matched_tex_rels.append(rel)
                page_entries.append({"page_name": page.page_name, "rel_path": rel})
            else:
                all_pages_matched = False
                page_entries.append({"page_name": page.page_name, "rel_path": None})

        # Fallback if atlas had unparseable pages but a stem-matching PNG exists
        if not pages:
            fallback_tex = next((t for t in png_textures if t.stem.lower() == stem_lower), None)
            if fallback_tex:
                rel = fallback_tex.relative_to(raw_dir).as_posix()
                matched_image_paths.add(fallback_tex)
                matched_tex_rels.append(rel)
                page_entries.append({"page_name": fallback_tex.name, "rel_path": rel})
                all_pages_matched = True

        has_skeleton = selected_skel is not None
        has_atlas = True
        has_texture = bool(matched_tex_rels) and all_pages_matched
        complete = has_skeleton and has_atlas and has_texture

        spine_items.append({
            "item_id": _unique_item_id(stem),
            "stem": stem,
            "default_export_id": _build_default_export_id(stem, filename, library_root, used_export_ids),
            "has_skeleton": has_skeleton,
            "has_atlas": has_atlas,
            "has_texture": has_texture,
            "complete": complete,
            "skeleton_file": selected_skel.relative_to(raw_dir).as_posix() if selected_skel else None,
            "atlas_file": atlas.relative_to(raw_dir).as_posix(),
            "texture_files": matched_tex_rels,
            "atlas_pages": page_entries,
            "preview_image_url": _preview_image_url(cache_key, matched_tex_rels[0]) if matched_tex_rels else None,
        })

    # Surface unmatched skeletons so the user can see incomplete Spine assets
    for skel in skeleton_paths:
        if skel in used_skeletons:
            continue
        stem = _logical_stem(skel.name)
        fallback_tex = next((t for t in png_textures if t.stem.lower() == stem.lower()), None)
        tex_rels = []
        if fallback_tex:
            matched_image_paths.add(fallback_tex)
            tex_rels.append(fallback_tex.relative_to(raw_dir).as_posix())
        spine_items.append({
            "item_id": _unique_item_id(stem),
            "stem": stem,
            "default_export_id": _build_default_export_id(stem, filename, library_root, used_export_ids),
            "has_skeleton": True,
            "has_atlas": False,
            "has_texture": bool(tex_rels),
            "complete": False,
            "skeleton_file": skel.relative_to(raw_dir).as_posix(),
            "atlas_file": None,
            "texture_files": tex_rels,
            "atlas_pages": [],
            "preview_image_url": _preview_image_url(cache_key, tex_rels[0]) if tex_rels else None,
        })

    spine_items.sort(key=lambda item: (not item["complete"], item["stem"].lower()))

    def _image_record(img_path: Path) -> dict:
        rel = img_path.relative_to(raw_dir).as_posix()
        return {
            "name": img_path.name,
            "rel_path": rel,
            "size": img_path.stat().st_size,
            "url": _preview_image_url(cache_key, rel),
        }

    all_images = [_image_record(p) for p in image_paths]
    unmatched_images = [_image_record(p) for p in image_paths if p not in matched_image_paths]

    return {
        "cache_key": cache_key,
        "filename": filename,
        "image_count": len(all_images),
        "spine_count": len(spine_items),
        "complete_spine_count": sum(1 for item in spine_items if item["complete"]),
        "spine_items": spine_items,
        "unmatched_images": unmatched_images,
        "all_images": all_images,
    }


def is_preview_cached(ab_folder: str | Path, filename: str, output_root: str | Path) -> bool:
    """Return True if filename has an up-to-date preview cache (matching size and mtime_ns)."""
    ab_path = validate_bundle_filename(ab_folder, filename)
    cache_key = make_cache_key(filename)
    cache_dir = _contained(_preview_root(output_root), _preview_root(output_root) / cache_key)
    meta_path = cache_dir / "preview_meta.json"
    raw_dir = cache_dir / "raw"
    if not meta_path.is_file() or not raw_dir.is_dir():
        return False
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        st = ab_path.stat()
        return (
            meta.get("filename") == filename
            and meta.get("source_size") == st.st_size
            and meta.get("source_mtime_ns") == st.st_mtime_ns
        )
    except Exception:
        return False


def preview_bundle(
    ab_folder: str | Path,
    filename: str,
    config,
    output_root: str | Path,
    force: bool = False,
) -> dict:
    """Extract an AssetBundle into preview temp (or reuse fresh cache) and inspect its assets."""
    ab_path = validate_bundle_filename(ab_folder, filename)
    st = ab_path.stat()
    cache_key = make_cache_key(filename)
    out_root = Path(output_root).resolve()
    preview_root = _preview_root(out_root)
    cache_dir = _contained(preview_root, preview_root / cache_key)
    raw_dir = cache_dir / "raw"
    meta_path = cache_dir / "preview_meta.json"
    lib_root = library_root_for(config) if getattr(config, "library_root", None) or getattr(config, "output_root", None) else None

    if not force and meta_path.is_file() and raw_dir.is_dir():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if (
                meta.get("filename") == filename
                and meta.get("source_size") == st.st_size
                and meta.get("source_mtime_ns") == st.st_mtime_ns
            ):
                result = inspect_preview_dir(raw_dir, filename, cache_key, library_root=lib_root)
                _, cache_bytes = _dir_stats(cache_dir)
                result.update({
                    "from_cache": True,
                    "extracted_at": meta.get("extracted_at", ""),
                    "temp_size": cache_bytes,
                    "preview_dir": str(raw_dir.resolve()),
                })
                return result
        except Exception:
            pass

    svc = AssetStudioService(config.assetstudio_path, config)
    if not svc.validate():
        raise RuntimeError("AssetStudio CLI path is invalid or does not exist.")

    with _state_lock:
        _active_preview_keys.add(cache_key)

    staging_dir = cache_dir / f"raw_staging_{uuid.uuid4().hex[:8]}"
    backup_dir = cache_dir / f"raw_backup_{uuid.uuid4().hex[:8]}"
    try:
        with _extract_lock:
            cache_dir.mkdir(parents=True, exist_ok=True)
            fallback_types = getattr(config, "assetstudio_fallback_export_types", ["Convert", "Raw", "Dump", "JSON"])
            try_without_types = getattr(config, "assetstudio_try_without_types", True)
            timeout_sec = max(60, int(getattr(config, "timeout_minutes", 5)) * 60)

            succeeded_attempt = None
            last_error = ""

            for export_type in fallback_types:
                attempts = [(f"{export_type}_with_types", True)]
                if try_without_types:
                    attempts.append((f"{export_type}_without_types", False))

                for attempt_name, include_types in attempts:
                    if staging_dir.exists():
                        shutil.rmtree(staging_dir)
                    staging_dir.mkdir(parents=True, exist_ok=True)

                    logger.info(f"[BrowserPreview] Extracting {filename} ({attempt_name})")
                    ok, _cmd, stdout, stderr = svc.extract_bundle(
                        bundle_path=ab_path,
                        output_dir=staging_dir,
                        timeout_sec=timeout_sec,
                        export_type=export_type,
                        include_types=include_types,
                    )
                    output_lower = f"{stdout}\n{stderr}".lower()
                    nothing = "nothing exported" in output_lower
                    exported_count = sum(1 for p in staging_dir.rglob("*") if p.is_file())
                    if ok and exported_count > 0 and not nothing:
                        succeeded_attempt = attempt_name
                        break
                    last_error = (stderr or stdout or "Nothing exported").strip()[:300]

                if succeeded_attempt:
                    break

            if not succeeded_attempt:
                raise RuntimeError(f"AssetStudio exported nothing for {filename}: {last_error}")

            moved_backup = False
            if raw_dir.exists():
                validate_tree(out_root, raw_dir)
                raw_dir.rename(backup_dir)
                moved_backup = True
            try:
                staging_dir.rename(raw_dir)
                extracted_at = datetime.datetime.now().isoformat(timespec="seconds")
                meta = {
                    "filename": filename,
                    "cache_key": cache_key,
                    "source_size": st.st_size,
                    "source_mtime_ns": st.st_mtime_ns,
                    "extracted_at": extracted_at,
                    "attempt": succeeded_attempt,
                }
                meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
            except OSError:
                if raw_dir.exists() and not staging_dir.exists():
                    shutil.rmtree(raw_dir, ignore_errors=True)
                if moved_backup and backup_dir.exists() and not raw_dir.exists():
                    backup_dir.rename(raw_dir)
                raise
            finally:
                if moved_backup and backup_dir.exists() and raw_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)

            result = inspect_preview_dir(raw_dir, filename, cache_key, library_root=lib_root)
            _, cache_bytes = _dir_stats(cache_dir)
            result.update({
                "from_cache": False,
                "extracted_at": extracted_at,
                "temp_size": cache_bytes,
                "preview_dir": str(raw_dir.resolve()),
            })
            return result
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        if cache_dir.exists() and not meta_path.is_file() and not raw_dir.is_dir():
            shutil.rmtree(cache_dir, ignore_errors=True)
        with _state_lock:
            _active_preview_keys.discard(cache_key)


def _infer_export_hero_type(export_id: str, bundle_filename: str) -> str:
    if "activit" in bundle_filename.lower():
        return "Activity"
    hero_num = parse_hero_number(export_id)
    if hero_num is not None:
        return classify_hero_type(export_id)
    return "Activity"


def _copy_staged_page_texture(src: Path, matched_dir: Path, page_name: str) -> str:
    target_name = page_name if page_name.lower().endswith(".png") else f"{page_name}.png"
    safe_parts = [p for p in target_name.replace("\\", "/").split("/") if p and p not in (".", "..")]
    rel_target = "/".join(safe_parts) if safe_parts else src.name
    dest = _contained(matched_dir.resolve(), matched_dir.resolve().joinpath(*rel_target.split("/")))
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    return dest.relative_to(matched_dir.resolve()).as_posix()


def stage_preview_spine_items(
    cache_key: str,
    item_ids: list[str] | None,
    config,
    output_root: str | Path,
    custom_ids: dict[str, str] | None = None,
) -> tuple[str, list[HeroBundleGroup], list[dict]]:
    """Stage selected complete Spine items from a preview cache into a unified runs/<run_id> directory."""
    _validate_cache_key(cache_key)
    if is_cache_key_busy(cache_key):
        raise PermissionError("Preview extraction is currently running for this bundle")
    out_root = Path(output_root).resolve()
    preview_root = _preview_root(out_root)
    cache_dir = _contained(preview_root, preview_root / cache_key)
    meta_path = cache_dir / "preview_meta.json"
    raw_dir = cache_dir / "raw"
    if not meta_path.is_file() or not raw_dir.is_dir():
        raise FileNotFoundError("Preview cache not found; please preview this file first")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    bundle_filename = meta.get("filename", cache_key)
    lib_root = library_root_for(config) if getattr(config, "library_root", None) or getattr(config, "output_root", None) else None

    inspection = inspect_preview_dir(raw_dir, bundle_filename, cache_key, library_root=lib_root)
    by_item_id = {item["item_id"]: item for item in inspection["spine_items"]}

    if item_ids:
        selected = []
        for iid in item_ids:
            if iid not in by_item_id:
                raise ValueError(f"Unknown Spine item: {iid}")
            selected.append(by_item_id[iid])
    else:
        selected = [item for item in inspection["spine_items"] if item["complete"]]

    if not selected:
        raise ValueError("No complete Spine items available to export")

    custom_map = custom_ids or {}
    planned: list[tuple[dict, str]] = []
    seen_export_ids: set[str] = set()

    for item in selected:
        if not item["complete"]:
            raise ValueError(f"Spine item '{item['stem']}' is incomplete (requires skeleton, atlas, and textures)")
        raw_export_id = (custom_map.get(item["item_id"]) or item["default_export_id"]).strip()
        if not EXPORT_ID_RE.fullmatch(raw_export_id):
            raise ValueError(f"Invalid export ID '{raw_export_id}': only letters, digits, '_' and '-' are allowed (max 80 chars)")
        if raw_export_id in seen_export_ids:
            raise ValueError(f"Duplicate export ID in batch: '{raw_export_id}'")
        if lib_root is not None and (lib_root / "heroes" / raw_export_id).exists():
            raise FileExistsError(f"Export ID '{raw_export_id}' already exists in Library; please choose a different ID")
        seen_export_ids.add(raw_export_id)
        planned.append((item, raw_export_id))

    run_id = f"{datetime.datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
    run_root = _contained(out_root, out_root / "runs" / run_id)
    heroes_root = run_root / "heroes"
    heroes_root.mkdir(parents=True, exist_ok=True)

    groups: list[HeroBundleGroup] = []
    staged: list[dict] = []

    for item, export_id in planned:
        hero_dir = _contained(heroes_root, heroes_root / export_id)
        matched_dir = hero_dir / "matched"
        matched_dir.mkdir(parents=True, exist_ok=True)

        skel_src = _contained(raw_dir.resolve(), raw_dir.resolve() / item["skeleton_file"])
        atlas_src = _contained(raw_dir.resolve(), raw_dir.resolve() / item["atlas_file"])

        if skel_src.suffix.lower() == ".json":
            skel_dest = matched_dir / f"{export_id}.json"
            shutil.copy2(skel_src, skel_dest)
        else:
            skel_dest = matched_dir / f"{export_id}.skel"
            if not strip_unity_skel_header(skel_src, skel_dest):
                shutil.copy2(skel_src, skel_dest)

        atlas_dest = matched_dir / f"{export_id}.atlas"
        shutil.copy2(atlas_src, atlas_dest)

        copied_textures: list[str] = []
        first_tex_src: Path | None = None
        for page_info in item.get("atlas_pages", []):
            if not page_info.get("rel_path"):
                continue
            tex_src = _contained(raw_dir.resolve(), raw_dir.resolve() / page_info["rel_path"])
            if first_tex_src is None:
                first_tex_src = tex_src
            copied_textures.append(_copy_staged_page_texture(tex_src, matched_dir, page_info["page_name"]))

        if first_tex_src is None and item.get("texture_files"):
            first_tex_src = _contained(raw_dir.resolve(), raw_dir.resolve() / item["texture_files"][0])
            copied_textures.append(_copy_staged_page_texture(first_tex_src, matched_dir, first_tex_src.name))

        canonical_png = matched_dir / f"{export_id}.png"
        if first_tex_src is not None and not canonical_png.exists():
            shutil.copy2(first_tex_src, canonical_png)

        hero_type = _infer_export_hero_type(export_id, bundle_filename)
        groups.append(HeroBundleGroup(
            hero_id=export_id,
            hero_number=parse_hero_number(export_id),
            hero_type=hero_type,
            variant_ids=[],
            bundle_files=[],
            file_count=0,
            total_size=0,
            status="Ready",
        ))
        staged.append({
            "item_id": item["item_id"],
            "stem": item["stem"],
            "export_id": export_id,
            "hero_type": hero_type,
            "matched_dir": str(matched_dir),
            "textures": copied_textures,
        })

    return run_id, groups, staged
