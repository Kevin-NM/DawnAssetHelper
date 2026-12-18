"""Hero PNG preview service: extract Texture2D PNGs for a hero bundle group into temp cache."""
from __future__ import annotations

import copy
import datetime
import json
import os
import re
import shutil
import threading
import uuid
from pathlib import Path
from urllib.parse import quote

from src.models import HeroBundleGroup
from src.services.asset_matcher import is_png
from src.services.assetstudio_service import AssetStudioService
from src.services.hero_scanner import (
    MIN_SELF_CONTAINED_PREFAB_BYTES,
    PREFAB_BUNDLE_PATTERN,
    SPINE_BUNDLE_PATTERN,
    classify_hero_type,
    parse_hero_number,
)
from src.services.library_service import _contained, validate_tree
from src.services.logger_service import logger

HERO_PREVIEW_TEMP_REL = Path("temp") / "hero_preview"
HERO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".tga"}

_state_lock = threading.Lock()
_extract_lock = threading.Lock()
_active_hero_preview_ids: set[str] = set()


def is_hero_preview_running() -> bool:
    with _state_lock:
        return bool(_active_hero_preview_ids)


def is_hero_preview_busy(hero_id: str) -> bool:
    with _state_lock:
        return hero_id in _active_hero_preview_ids


def validate_hero_preview_id(hero_id: str) -> str:
    if not hero_id or not HERO_ID_RE.fullmatch(hero_id):
        raise ValueError("Invalid hero ID")
    return hero_id


def _preview_root(output_root: str | Path) -> Path:
    root = Path(output_root).resolve()
    return _contained(root, root / HERO_PREVIEW_TEMP_REL)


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


def _bundle_fingerprints(bundle_files: list[Path]) -> list[dict]:
    fingerprints = []
    for path in sorted(bundle_files, key=lambda p: p.name):
        st = path.stat()
        fingerprints.append({
            "filename": path.name,
            "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
        })
    return fingerprints


def _find_hero_group(ab_folder: str | Path, hero_id: str) -> HeroBundleGroup:
    folder = Path(ab_folder).resolve()
    if not folder.is_dir():
        raise FileNotFoundError(f"AssetBundle folder not found: {ab_folder}")

    spine_files: list[Path] = []
    variant_ids: set[str] = set()
    prefab_files: list[tuple[Path, int]] = []
    needle = f"_{hero_id}_"

    with os.scandir(folder) as it:
        for entry in it:
            name = entry.name
            if not name.endswith(".ab") or needle not in name:
                continue
            try:
                if not entry.is_file():
                    continue
            except OSError:
                continue

            m = SPINE_BUNDLE_PATTERN.match(name)
            if m and m.group(1) == hero_id:
                spine_files.append(Path(entry.path))
                if m.group(2):
                    variant_ids.add(m.group(2))
                continue

            pm = PREFAB_BUNDLE_PATTERN.match(name)
            if pm and pm.group(1) == hero_id:
                size = entry.stat().st_size
                if size >= MIN_SELF_CONTAINED_PREFAB_BYTES:
                    prefab_files.append((Path(entry.path), size))

    if spine_files:
        spine_files.sort(key=lambda p: p.name)
        return HeroBundleGroup(
            hero_id=hero_id,
            hero_number=parse_hero_number(hero_id),
            hero_type=classify_hero_type(hero_id),
            variant_ids=sorted(variant_ids),
            bundle_files=spine_files,
            file_count=len(spine_files),
            total_size=sum(p.stat().st_size for p in spine_files),
            status="Ready" if len(spine_files) >= 2 else "Partial",
        )

    if prefab_files:
        prefab_files.sort(key=lambda pair: pair[0].name)
        chosen_path, chosen_size = prefab_files[0]
        return HeroBundleGroup(
            hero_id=hero_id,
            hero_number=parse_hero_number(hero_id),
            hero_type=classify_hero_type(hero_id),
            variant_ids=[],
            bundle_files=[chosen_path],
            file_count=1,
            total_size=chosen_size,
            status="Ready",
        )

    raise FileNotFoundError(f"Hero not found in AssetBundle folder: {hero_id}")


def _preview_image_url(hero_id: str, rel_posix: str) -> str:
    return f"/api/heroes/{quote(hero_id, safe='')}/preview-image?path={quote(rel_posix, safe='')}"


def _collect_preview_images(raw_dir: Path, hero_id: str) -> list[dict]:
    root = raw_dir.resolve()
    images = []
    for path in sorted((p for p in root.rglob("*") if p.is_file()), key=lambda p: p.relative_to(root).as_posix().lower()):
        if path.suffix.lower() not in IMAGE_EXTENSIONS and not is_png(path):
            continue
        rel = path.relative_to(root).as_posix()
        parts = rel.split("/")
        bundle_stem = parts[0] if len(parts) > 1 else ""
        images.append({
            "name": path.name,
            "rel_path": rel,
            "bundle": bundle_stem,
            "size": path.stat().st_size,
            "url": _preview_image_url(hero_id, rel),
        })
    return images


def _texture_only_config(config):
    cfg = copy.copy(config)
    cfg.assetstudio_types = ["Texture2D"]
    cfg.assetstudio_export_types = ["tex2d"]
    return cfg


def get_cached_hero_ids(output_root: str | Path) -> set[str]:
    preview_root = _preview_root(output_root)
    if not preview_root.is_dir():
        return set()
    cached: set[str] = set()
    for entry in preview_root.iterdir():
        if not entry.is_dir() or not HERO_ID_RE.fullmatch(entry.name):
            continue
        if (entry / "preview_meta.json").is_file() and (entry / "raw").is_dir():
            cached.add(entry.name)
    return cached


def is_hero_preview_cached(ab_folder: str | Path, hero_id: str, output_root: str | Path) -> bool:
    validate_hero_preview_id(hero_id)
    group = _find_hero_group(ab_folder, hero_id)
    cache_dir = _contained(_preview_root(output_root), _preview_root(output_root) / hero_id)
    meta_path = cache_dir / "preview_meta.json"
    raw_dir = cache_dir / "raw"
    if not meta_path.is_file() or not raw_dir.is_dir():
        return False
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        return (
            meta.get("hero_id") == hero_id
            and meta.get("bundles") == _bundle_fingerprints(group.bundle_files)
        )
    except Exception:
        return False


def preview_hero(
    ab_folder: str | Path,
    hero_id: str,
    config,
    output_root: str | Path,
    force: bool = False,
) -> dict:
    """Extract Texture2D PNGs for all bundles belonging to hero_id into temp cache."""
    validate_hero_preview_id(hero_id)
    group = _find_hero_group(ab_folder, hero_id)
    fingerprints = _bundle_fingerprints(group.bundle_files)

    out_root = Path(output_root).resolve()
    preview_root = _preview_root(out_root)
    cache_dir = _contained(preview_root, preview_root / hero_id)
    raw_dir = cache_dir / "raw"
    meta_path = cache_dir / "preview_meta.json"

    if not force and meta_path.is_file() and raw_dir.is_dir():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("hero_id") == hero_id and meta.get("bundles") == fingerprints:
                images = _collect_preview_images(raw_dir, hero_id)
                _, cache_bytes = _dir_stats(cache_dir)
                return {
                    "hero_id": hero_id,
                    "hero_number": group.hero_number,
                    "hero_type": group.hero_type,
                    "bundle_files": [p.name for p in group.bundle_files],
                    "image_count": len(images),
                    "images": images,
                    "from_cache": True,
                    "extracted_at": meta.get("extracted_at", ""),
                    "temp_size": cache_bytes,
                    "preview_dir": str(raw_dir.resolve()),
                }
        except Exception:
            pass

    tex_svc = AssetStudioService(config.assetstudio_path, _texture_only_config(config))
    if not tex_svc.validate():
        raise RuntimeError("AssetStudio CLI path is invalid or does not exist.")
    fallback_svc = AssetStudioService(config.assetstudio_path, config)

    with _state_lock:
        _active_hero_preview_ids.add(hero_id)

    staging_dir = cache_dir / f"raw_staging_{uuid.uuid4().hex[:8]}"
    backup_dir = cache_dir / f"raw_backup_{uuid.uuid4().hex[:8]}"
    try:
        with _extract_lock:
            cache_dir.mkdir(parents=True, exist_ok=True)
            timeout_sec = max(60, int(getattr(config, "timeout_minutes", 5)) * 60)

            def _run_pass(svc: AssetStudioService, include_types: bool) -> list[dict]:
                if staging_dir.exists():
                    shutil.rmtree(staging_dir)
                staging_dir.mkdir(parents=True, exist_ok=True)
                for bundle_path in group.bundle_files:
                    bundle_out = staging_dir / bundle_path.stem
                    bundle_out.mkdir(parents=True, exist_ok=True)
                    logger.info(
                        f"[HeroPreview] Extracting {hero_id} / {bundle_path.name} "
                        f"(Texture2D_only={include_types})"
                    )
                    svc.extract_bundle(
                        bundle_path=bundle_path,
                        output_dir=bundle_out,
                        timeout_sec=timeout_sec,
                        export_type="Convert",
                        include_types=include_types,
                    )
                return _collect_preview_images(staging_dir, hero_id)

            images = _run_pass(tex_svc, include_types=True)
            attempt_label = "Convert_Texture2D"
            if not images and getattr(config, "assetstudio_try_without_types", True):
                images = _run_pass(fallback_svc, include_types=False)
                attempt_label = "Convert_without_types"

            if not images:
                raise RuntimeError(f"AssetStudio exported no preview images for {hero_id}")

            moved_backup = False
            if raw_dir.exists():
                validate_tree(out_root, raw_dir)
                raw_dir.rename(backup_dir)
                moved_backup = True
            try:
                staging_dir.rename(raw_dir)
                extracted_at = datetime.datetime.now().isoformat(timespec="seconds")
                meta = {
                    "hero_id": hero_id,
                    "bundles": fingerprints,
                    "extracted_at": extracted_at,
                    "attempt": attempt_label,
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

            final_images = _collect_preview_images(raw_dir, hero_id)
            _, cache_bytes = _dir_stats(cache_dir)
            return {
                "hero_id": hero_id,
                "hero_number": group.hero_number,
                "hero_type": group.hero_type,
                "bundle_files": [p.name for p in group.bundle_files],
                "image_count": len(final_images),
                "images": final_images,
                "from_cache": False,
                "extracted_at": extracted_at,
                "temp_size": cache_bytes,
                "preview_dir": str(raw_dir.resolve()),
            }
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        if cache_dir.exists() and not meta_path.is_file() and not raw_dir.is_dir():
            shutil.rmtree(cache_dir, ignore_errors=True)
        with _state_lock:
            _active_hero_preview_ids.discard(hero_id)


def resolve_hero_preview_image(output_root: str | Path, hero_id: str, rel_path: str) -> Path:
    validate_hero_preview_id(hero_id)
    if not rel_path:
        raise ValueError("Missing preview image path")
    relative = Path(rel_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Invalid preview image path")

    raw_root = _contained(_preview_root(output_root), _preview_root(output_root) / hero_id / "raw")
    image_path = _contained(raw_root, raw_root / relative)
    if not image_path.is_file():
        raise FileNotFoundError("Preview image not found")
    if image_path.suffix.lower() not in IMAGE_EXTENSIONS and not is_png(image_path):
        raise ValueError("Only image files can be served for preview")
    return image_path


def get_hero_preview_temp_status(output_root: str | Path) -> dict:
    preview_root = _preview_root(output_root)
    if not preview_root.is_dir():
        return {"cache_count": 0, "file_count": 0, "total_size": 0, "items": []}

    items = []
    total_files = 0
    total_size = 0
    for entry in sorted(preview_root.iterdir()):
        if not entry.is_dir() or not HERO_ID_RE.fullmatch(entry.name):
            continue
        meta_path = entry / "preview_meta.json"
        if not meta_path.is_file() or not (entry / "raw").is_dir():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
        f_count, size = _dir_stats(entry)
        total_files += f_count
        total_size += size
        items.append({
            "hero_id": entry.name,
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


def delete_hero_preview_temp(output_root: str | Path, hero_id: str | None = None) -> dict:
    root = Path(output_root).resolve()
    preview_root = _preview_root(root)

    if hero_id is not None:
        validate_hero_preview_id(hero_id)
        if is_hero_preview_busy(hero_id):
            raise PermissionError("Preview extraction is currently running for this hero")
        target = _contained(preview_root, preview_root / hero_id)
        if not target.exists():
            return {"status": "ok", "removed_count": 0, "freed_bytes": 0}
        validate_tree(root, target)
        _, freed_bytes = _dir_stats(target)
        shutil.rmtree(target)
        return {"status": "ok", "removed_count": 1, "freed_bytes": freed_bytes}

    if is_hero_preview_running():
        raise PermissionError("Cannot clean hero preview temp while a preview extraction is running")
    if not preview_root.exists():
        return {"status": "ok", "removed_count": 0, "freed_bytes": 0}

    validate_tree(root, preview_root)
    cache_dirs = [p for p in preview_root.iterdir() if p.is_dir()]
    _, freed_bytes = _dir_stats(preview_root)
    shutil.rmtree(preview_root)
    return {"status": "ok", "removed_count": len(cache_dirs), "freed_bytes": freed_bytes}
