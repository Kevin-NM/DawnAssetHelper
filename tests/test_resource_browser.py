import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from src.services.resource_browser import (
    PREVIEW_TEMP_REL,
    classify_bundle_tags,
    delete_preview_temp,
    get_preview_temp_status,
    inspect_preview_dir,
    is_cache_key_busy,
    is_preview_running,
    list_bundle_files,
    make_cache_key,
    preview_bundle,
    resolve_preview_image,
    stage_preview_spine_items,
    validate_bundle_filename,
)


class ResourceBrowserListingAndTempTests(unittest.TestCase):
    def test_make_cache_key_and_filename_validation(self):
        key_a = make_cache_key("holiday skin (2026).ab")
        key_b = make_cache_key("holiday_skin__2026_.ab")
        self.assertRegex(key_a, r"^[A-Za-z0-9_-]+$")
        self.assertRegex(key_b, r"^[A-Za-z0-9_-]+$")
        self.assertNotEqual(key_a, key_b)

        with tempfile.TemporaryDirectory() as folder:
            ab_dir = Path(folder) / "ab"
            ab_dir.mkdir()
            valid = ab_dir / "holiday skin (2026).ab"
            valid.write_bytes(b"bundle")

            self.assertEqual(validate_bundle_filename(ab_dir, valid.name), valid.resolve())

            for bad in ("../secret.ab", "sub/file.ab", r"sub\file.ab", "", "not_ab.txt"):
                with self.assertRaises(ValueError):
                    validate_bundle_filename(ab_dir, bad)

            with self.assertRaises(FileNotFoundError):
                validate_bundle_filename(ab_dir, "missing.ab")

    def test_list_bundle_files_filters_sorts_paginates_and_marks_cached(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ab_dir = root / "ab"
            out_dir = root / "output"
            ab_dir.mkdir()

            files = {
                "roles_showroles_spine_hero1120_depend_1.ab": b"a" * 100,
                "earlyres_roles_showroles_spine_hero1004_depend_1.ab": b"b" * 300,
                "activities_spine_halloween_1.ab": b"c" * 500,
                "activities_packs_9001.ab": b"d" * 200,
                "effects_prefabs_01.ab": b"e" * 50,
                "readme.txt": b"ignore me",
            }
            for name, content in files.items():
                (ab_dir / name).write_bytes(content)

            cached_name = "activities_spine_halloween_1.ab"
            cached_key = make_cache_key(cached_name)
            meta_dir = out_dir / PREVIEW_TEMP_REL / cached_key
            (meta_dir / "raw").mkdir(parents=True)
            (meta_dir / "preview_meta.json").write_text(
                json.dumps({"filename": cached_name, "cache_key": cached_key}),
                encoding="utf-8",
            )

            self.assertEqual(classify_bundle_tags("roles_showroles_spine_hero1120_depend_1.ab"), ["spine", "hero"])
            self.assertEqual(classify_bundle_tags("effects_prefabs_01.ab"), ["other"])

            page1 = list_bundle_files(ab_dir, out_dir, category="spine", page=1, page_size=2)
            self.assertEqual(page1["total_files"], 5)
            self.assertEqual(page1["counts"], {"all": 5, "spine": 3, "hero": 2, "activity": 2, "other": 1})
            self.assertEqual(page1["filtered_count"], 3)
            self.assertEqual(page1["total_pages"], 2)
            self.assertEqual(len(page1["items"]), 2)

            queried = list_bundle_files(ab_dir, out_dir, query="HALLOWEEN")
            self.assertEqual(queried["filtered_count"], 1)
            self.assertEqual(queried["items"][0]["filename"], cached_name)
            self.assertTrue(queried["items"][0]["is_cached"])

            by_size = list_bundle_files(ab_dir, out_dir, sort_by="size", sort_order="desc")
            self.assertEqual(by_size["items"][0]["filename"], "activities_spine_halloween_1.ab")
            self.assertEqual(by_size["items"][-1]["filename"], "effects_prefabs_01.ab")

    def test_temp_status_and_delete_single_and_all(self):
        with tempfile.TemporaryDirectory() as folder:
            out_dir = Path(folder) / "output"
            k1 = make_cache_key("a.ab")
            k2 = make_cache_key("b.ab")
            for key, fname, payload in ((k1, "a.ab", b"x" * 120), (k2, "b.ab", b"y" * 240)):
                raw = out_dir / PREVIEW_TEMP_REL / key / "raw"
                raw.mkdir(parents=True)
                (raw / "tex.png").write_bytes(payload)
                (out_dir / PREVIEW_TEMP_REL / key / "preview_meta.json").write_text(
                    json.dumps({"filename": fname, "cache_key": key, "extracted_at": "2026-12-01T12:00:00"}),
                    encoding="utf-8",
                )

            status = get_preview_temp_status(out_dir)
            self.assertEqual(status["cache_count"], 2)
            self.assertGreaterEqual(status["total_size"], 360)
            self.assertEqual({item["cache_key"] for item in status["items"]}, {k1, k2})

            res_single = delete_preview_temp(out_dir, k1)
            self.assertEqual(res_single["removed_count"], 1)
            self.assertGreaterEqual(res_single["freed_bytes"], 120)
            self.assertEqual(get_preview_temp_status(out_dir)["cache_count"], 1)

            with self.assertRaises(ValueError):
                delete_preview_temp(out_dir, "../escape")

            res_all = delete_preview_temp(out_dir)
            self.assertEqual(res_all["removed_count"], 1)
            self.assertEqual(get_preview_temp_status(out_dir)["cache_count"], 0)


def _write_atlas(path: Path, pages: list[tuple[str, int, int]]) -> None:
    lines = []
    for page_name, w, h in pages:
        lines.extend([
            "",
            page_name,
            f"size: {w},{h}",
            "format: RGBA8888",
            "filter: Linear,Linear",
            "repeat: none",
            "body",
            "  rotate: false",
            "  xy: 0, 0",
            f"  size: {w}, {h}",
            f"  orig: {w}, {h}",
            "  offset: 0, 0",
            "  index: -1",
        ])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def _make_config(output_root: Path, library_root: Path):
    return SimpleNamespace(
        assetstudio_path="AssetStudio.CLI.exe",
        output_root=str(output_root),
        library_root=str(library_root),
        timeout_minutes=5,
        assetstudio_fallback_export_types=["Convert", "Raw"],
        assetstudio_try_without_types=True,
        assetstudio_use_absolute_output_path=False,
    )


class ResourceBrowserPreviewAndSpineTests(unittest.TestCase):
    def test_preview_extracts_detects_spine_and_reuses_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ab_dir = root / "ab"
            out_dir = root / "output"
            lib_dir = root / "library"
            ab_dir.mkdir()
            bundle = ab_dir / "activities_spine_nora_halloween_1.ab"
            bundle.write_bytes(b"bundle-v1")
            config = _make_config(out_dir, lib_dir)

            call_count = {"n": 0}

            def fake_extract(self, bundle_path, output_dir, timeout_sec, export_type=None, include_types=True):
                call_count["n"] += 1
                tex_dir = Path(output_dir) / "Texture2D"
                txt_dir = Path(output_dir) / "TextAsset"
                tex_dir.mkdir(parents=True, exist_ok=True)
                txt_dir.mkdir(parents=True, exist_ok=True)
                Image.new("RGBA", (64, 64), "red").save(tex_dir / "nora_halloween.png")
                Image.new("RGBA", (32, 32), "blue").save(tex_dir / "ui_icon.png")
                _write_atlas(txt_dir / "nora_halloween.atlas.asset", [("nora_halloween.png", 64, 64)])
                (txt_dir / "nora_halloween.skel.asset").write_bytes(b"\x04abcd\x063.8.75" + b"\x00" * 30)
                return True, "cmd", "Exported 4 assets", ""

            with patch("src.services.resource_browser.AssetStudioService.validate", return_value=True), \
                 patch("src.services.resource_browser.AssetStudioService.extract_bundle", new=fake_extract):
                first = preview_bundle(ab_dir, bundle.name, config, out_dir)
                self.assertFalse(first["from_cache"])
                self.assertEqual(call_count["n"], 1)
                self.assertEqual(first["image_count"], 2)
                self.assertEqual(first["spine_count"], 1)
                self.assertEqual(first["complete_spine_count"], 1)
                self.assertEqual(len(first["unmatched_images"]), 1)
                self.assertTrue(Path(first["preview_dir"]).is_dir())

                spine = first["spine_items"][0]
                self.assertTrue(spine["complete"])
                self.assertTrue(spine["has_skeleton"])
                self.assertTrue(spine["has_atlas"])
                self.assertTrue(spine["has_texture"])
                self.assertEqual(spine["default_export_id"], "nora_halloween")
                self.assertTrue(spine["preview_image_url"].startswith("/api/resource-browser/preview-image?key="))

                second = preview_bundle(ab_dir, bundle.name, config, out_dir)
                self.assertTrue(second["from_cache"])
                self.assertEqual(call_count["n"], 1)
                self.assertFalse(is_preview_running())
                self.assertFalse(is_cache_key_busy(first["cache_key"]))

    def test_preview_invalidates_stale_cache_when_source_ab_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ab_dir, out_dir, lib_dir = root / "ab", root / "output", root / "library"
            ab_dir.mkdir()
            bundle = ab_dir / "activities_spine_skin.ab"
            bundle.write_bytes(b"v1")
            config = _make_config(out_dir, lib_dir)

            calls = {"n": 0}

            def fake_extract(self, bundle_path, output_dir, timeout_sec, export_type=None, include_types=True):
                calls["n"] += 1
                tex_dir = Path(output_dir) / "Texture2D"
                tex_dir.mkdir(parents=True, exist_ok=True)
                Image.new("RGBA", (16, 16), "green").save(tex_dir / f"v{calls['n']}.png")
                return True, "cmd", "ok", ""

            with patch("src.services.resource_browser.AssetStudioService.validate", return_value=True), \
                 patch("src.services.resource_browser.AssetStudioService.extract_bundle", new=fake_extract):
                first = preview_bundle(ab_dir, bundle.name, config, out_dir)
                self.assertFalse(first["from_cache"])
                bundle.write_bytes(b"v2-updated-content")
                second = preview_bundle(ab_dir, bundle.name, config, out_dir, force=False)
                self.assertFalse(second["from_cache"])
                self.assertEqual(calls["n"], 2)

    def test_preview_failure_cleans_partial_dir_and_leaves_no_meta(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ab_dir, out_dir, lib_dir = root / "ab", root / "output", root / "library"
            ab_dir.mkdir()
            bundle = ab_dir / "broken.ab"
            bundle.write_bytes(b"broken")
            config = _make_config(out_dir, lib_dir)

            def fake_fail(self, bundle_path, output_dir, timeout_sec, export_type=None, include_types=True):
                Path(output_dir).mkdir(parents=True, exist_ok=True)
                (Path(output_dir) / "partial.tmp").write_bytes(b"junk")
                return False, "cmd", "Nothing exported", "boom"

            with patch("src.services.resource_browser.AssetStudioService.validate", return_value=True), \
                 patch("src.services.resource_browser.AssetStudioService.extract_bundle", new=fake_fail):
                with self.assertRaises(RuntimeError):
                    preview_bundle(ab_dir, bundle.name, config, out_dir)

            key = make_cache_key(bundle.name)
            cache_dir = out_dir / PREVIEW_TEMP_REL / key
            self.assertFalse((cache_dir / "preview_meta.json").exists())
            self.assertFalse((cache_dir / "raw").exists())

    def test_inspect_default_export_id_avoids_library_collision_and_handles_multi_spine(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = root / "raw"
            lib = root / "library"
            (lib / "heroes" / "earlyres_hero1004").mkdir(parents=True)
            (lib / "heroes" / "skin_a").mkdir(parents=True)

            tex_dir = raw / "Texture2D"
            txt_dir = raw / "TextAsset"
            tex_dir.mkdir(parents=True)
            txt_dir.mkdir(parents=True)

            for stem in ("hero1004", "skin_a"):
                Image.new("RGBA", (32, 32), "white").save(tex_dir / f"{stem}.png")
                _write_atlas(txt_dir / f"{stem}.atlas.asset", [(f"{stem}.png", 32, 32)])
                (txt_dir / f"{stem}.skel.asset").write_bytes(b"\x04abcd\x063.8.75" + b"\x00" * 30)

            info = inspect_preview_dir(
                raw,
                "earlyres_roles_showroles_spine_hero1004_depend_1.ab",
                "earlyres_key",
                library_root=lib,
            )
            by_stem = {item["stem"]: item for item in info["spine_items"]}
            self.assertEqual(by_stem["hero1004"]["default_export_id"], "earlyres_hero1004_2")
            self.assertEqual(by_stem["skin_a"]["default_export_id"], "skin_a_2")

    def test_inspect_and_stage_ignore_unity_monobehaviour_atlas_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out_dir, lib_dir = root / "output", root / "library"
            config = _make_config(out_dir, lib_dir)
            key = make_cache_key("activities_packs_prefabs_activity_2026christmas_2408097224.ab")
            cache_dir = out_dir / PREVIEW_TEMP_REL / key
            raw = cache_dir / "raw"
            mono_dir = raw / "MonoBehaviour"
            txt_dir = raw / "TextAsset"
            tex_dir = raw / "Texture2D"
            mono_dir.mkdir(parents=True)
            txt_dir.mkdir(parents=True)
            tex_dir.mkdir(parents=True)
            (cache_dir / "preview_meta.json").write_text(
                json.dumps({"filename": "activities_packs_prefabs_activity_2026christmas_2408097224.ab", "cache_key": key}),
                encoding="utf-8",
            )

            # Unity Spine AtlasAsset / SkeletonDataAsset MonoBehaviour exports that sort before TextAsset/
            (mono_dir / "activity_2026Christmas_kb1_Atlas.json").write_text(
                json.dumps({
                    "m_GameObject": {"m_FileID": 0, "m_PathID": 0},
                    "m_Enabled": 1,
                    "m_Name": "activity_2026Christmas_kb1_Atlas",
                    "atlasFile": {"m_FileID": 0, "m_PathID": -4843363993510519596},
                }),
                encoding="utf-8",
            )
            (mono_dir / "activity_2026Christmas_kb1_Atlas.txt").write_text(
                'MonoBehaviour Base\n  string m_Name = "activity_2026Christmas_kb1_Atlas"\n',
                encoding="utf-8",
            )
            (mono_dir / "activity_2026Christmas_kb1_SkeletonData.json").write_text(
                json.dumps({
                    "m_Name": "activity_2026Christmas_kb1_SkeletonData",
                    "skeletonJSON": {"m_FileID": 0, "m_PathID": -4821141258493847468},
                }),
                encoding="utf-8",
            )

            # Real Spine assets in TextAsset/ and Texture2D/
            Image.new("RGBA", (64, 64), "red").save(tex_dir / "activity_2026Christmas_kb1.png")
            _write_atlas(
                txt_dir / "activity_2026Christmas_kb1.atlas.prefab",
                [("activity_2026Christmas_kb1.png", 64, 64)],
            )
            (txt_dir / "activity_2026Christmas_kb1.skel.prefab").write_bytes(
                b"\x1cj/+tgPOtBxL71vA0QQnHWaYCfcM\x073.8.99" + b"\x00" * 30
            )

            # A genuine _atlas.txt Spine atlas should still be detected
            Image.new("RGBA", (32, 32), "blue").save(tex_dir / "legacy_hero.png")
            _write_atlas(txt_dir / "legacy_hero_atlas.txt", [("legacy_hero.png", 32, 32)])
            (txt_dir / "legacy_hero.skel").write_bytes(b"\x04abcd\x063.8.75" + b"\x00" * 30)

            info = inspect_preview_dir(raw, "activities_packs_prefabs_activity_2026christmas_2408097224.ab", key)
            self.assertEqual(info["spine_count"], 2)
            self.assertEqual(info["complete_spine_count"], 2)

            by_stem = {item["stem"]: item for item in info["spine_items"]}
            kb1 = by_stem["activity_2026Christmas_kb1"]
            self.assertTrue(kb1["complete"])
            self.assertEqual(kb1["atlas_file"], "TextAsset/activity_2026Christmas_kb1.atlas.prefab")
            self.assertEqual(kb1["skeleton_file"], "TextAsset/activity_2026Christmas_kb1.skel.prefab")
            self.assertEqual(by_stem["legacy_hero"]["atlas_file"], "TextAsset/legacy_hero_atlas.txt")

            run_id, _groups, _staged = stage_preview_spine_items(key, [kb1["item_id"]], config, out_dir)
            staged_atlas = out_dir / "runs" / run_id / "heroes" / "activity_2026Christmas_kb1" / "matched" / "activity_2026Christmas_kb1.atlas"
            atlas_text = staged_atlas.read_text(encoding="utf-8")
            self.assertIn("activity_2026Christmas_kb1.png", atlas_text)
            self.assertIn("size: 64,64", atlas_text)
            self.assertNotIn("m_GameObject", atlas_text)

    def test_resolve_preview_image_blocks_traversal_and_non_images(self):
        with tempfile.TemporaryDirectory() as folder:
            out_dir = Path(folder) / "output"
            key = make_cache_key("sample.ab")
            raw = out_dir / PREVIEW_TEMP_REL / key / "raw"
            (raw / "Texture2D").mkdir(parents=True)
            (raw / "TextAsset").mkdir(parents=True)
            img = raw / "Texture2D" / "hero.png"
            Image.new("RGBA", (8, 8), "red").save(img)
            (raw / "TextAsset" / "hero.skel.asset").write_bytes(b"skel")
            (out_dir / PREVIEW_TEMP_REL / key / "preview_meta.json").write_text("{}", encoding="utf-8")

            self.assertEqual(resolve_preview_image(out_dir, key, "Texture2D/hero.png"), img.resolve())
            for bad in ("../preview_meta.json", "TextAsset/hero.skel.asset", "/abs.png"):
                with self.assertRaises(ValueError):
                    resolve_preview_image(out_dir, key, bad)


class ResourceBrowserStagingTests(unittest.TestCase):
    def test_stage_multi_page_atlas_and_unity_skel_header_into_single_run(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out_dir, lib_dir = root / "output", root / "library"
            config = _make_config(out_dir, lib_dir)
            key = make_cache_key("activities_spine_skin.ab")
            cache_dir = out_dir / PREVIEW_TEMP_REL / key
            tex_dir = cache_dir / "raw" / "Texture2D"
            txt_dir = cache_dir / "raw" / "TextAsset"
            tex_dir.mkdir(parents=True)
            txt_dir.mkdir(parents=True)
            (cache_dir / "preview_meta.json").write_text(
                json.dumps({"filename": "activities_spine_skin.ab", "cache_key": key}),
                encoding="utf-8",
            )

            Image.new("RGBA", (64, 64), "red").save(tex_dir / "skin_p1.png")
            Image.new("RGBA", (32, 32), "blue").save(tex_dir / "skin_p2.png")
            _write_atlas(txt_dir / "skin.atlas.asset", [("skin_p1.png", 64, 64), ("skin_p2.png", 32, 32)])
            raw_skel = b"\x063.8.75" + b"payload" + b"\x00" * 25
            (txt_dir / "skin.skel.asset").write_bytes(b"\x04abcd" + raw_skel)

            run_id, groups, staged = stage_preview_spine_items(
                key, None, config, out_dir, custom_ids={"skin": "holiday_skin"}
            )
            matched = out_dir / "runs" / run_id / "heroes" / "holiday_skin" / "matched"
            self.assertEqual(len(groups), 1)
            self.assertEqual(groups[0].hero_id, "holiday_skin")
            self.assertEqual(staged[0]["export_id"], "holiday_skin")
            self.assertEqual((matched / "holiday_skin.skel").read_bytes(), raw_skel)
            self.assertTrue((matched / "holiday_skin.atlas").is_file())
            self.assertTrue((matched / "skin_p1.png").is_file())
            self.assertTrue((matched / "skin_p2.png").is_file())
            self.assertTrue((matched / "holiday_skin.png").is_file())

    def test_stage_rejects_library_collision_invalid_id_duplicate_id_and_incomplete_item(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out_dir, lib_dir = root / "output", root / "library"
            (lib_dir / "heroes" / "existing_hero").mkdir(parents=True)
            config = _make_config(out_dir, lib_dir)
            key = make_cache_key("multi.ab")
            cache_dir = out_dir / PREVIEW_TEMP_REL / key
            tex_dir = cache_dir / "raw" / "Texture2D"
            txt_dir = cache_dir / "raw" / "TextAsset"
            tex_dir.mkdir(parents=True)
            txt_dir.mkdir(parents=True)
            (cache_dir / "preview_meta.json").write_text(
                json.dumps({"filename": "multi.ab", "cache_key": key}),
                encoding="utf-8",
            )
            for stem in ("item_a", "item_b"):
                Image.new("RGBA", (16, 16), "red").save(tex_dir / f"{stem}.png")
                _write_atlas(txt_dir / f"{stem}.atlas.asset", [(f"{stem}.png", 16, 16)])
                (txt_dir / f"{stem}.skel.asset").write_bytes(b"\x04abcd\x063.8.75" + b"\x00" * 30)
            # Incomplete item (atlas + png, no skel)
            Image.new("RGBA", (16, 16), "blue").save(tex_dir / "broken_c.png")
            _write_atlas(txt_dir / "broken_c.atlas.asset", [("broken_c.png", 16, 16)])

            with self.assertRaises(FileExistsError):
                stage_preview_spine_items(key, ["item_a"], config, out_dir, custom_ids={"item_a": "existing_hero"})
            with self.assertRaises(ValueError):
                stage_preview_spine_items(key, ["item_a"], config, out_dir, custom_ids={"item_a": "../bad"})
            with self.assertRaises(ValueError):
                stage_preview_spine_items(
                    key, ["item_a", "item_b"], config, out_dir,
                    custom_ids={"item_a": "same_id", "item_b": "same_id"},
                )
            with self.assertRaises(ValueError):
                stage_preview_spine_items(key, ["broken_c"], config, out_dir)

    def test_orchestrator_uses_provided_run_id_for_gif_only(self):
        import sys
        import server.pyside_stubs as _stubs
        sys.modules.setdefault("PySide6", type(sys)("PySide6"))
        sys.modules.setdefault("PySide6.QtCore", type(sys)("PySide6.QtCore"))
        sys.modules["PySide6.QtCore"].QObject = _stubs.QObject
        sys.modules["PySide6.QtCore"].Signal = _stubs.Signal
        sys.modules["PySide6.QtCore"].QThread = _stubs.QThread

        from src.models import HeroBundleGroup
        from src.services.orchestrator import OrchestratorWorker

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out_dir, lib_dir = root / "output", root / "library"
            run_id = "20261201_140000_browse"
            matched = out_dir / "runs" / run_id / "heroes" / "holiday_skin" / "matched"
            matched.mkdir(parents=True)
            (matched / "holiday_skin.skel").write_bytes(b"skel")
            _write_atlas(matched / "holiday_skin.atlas", [("holiday_skin.png", 16, 16)])
            Image.new("RGBA", (16, 16), "red").save(matched / "holiday_skin.png")

            config = _make_config(out_dir, lib_dir)
            config.gif_engine = "spine_exporter"
            config.spine_exporter_path = "spine-export-cli.cmd"
            config.gif_postprocess_enabled = False
            config.gif_spinepro_reencode_enabled = False

            hero = HeroBundleGroup(
                hero_id="holiday_skin", hero_number=None, hero_type="Activity",
                variant_ids=[], bundle_files=[], file_count=0, total_size=0, status="Ready",
            )
            worker = OrchestratorWorker(config, [hero], mode="gif_only", run_id=run_id)

            def fake_export_gif(self, hero_id, matched_dir, gif_output_dir, **kwargs):
                self.captured_matched_dir = matched_dir
                gif_output_dir.mkdir(parents=True, exist_ok=True)
                Image.new("RGBA", (16, 16), "red").save(gif_output_dir / "idle.gif")
                return "success", 1, [], [], ["idle.gif"], "ok", "", 0

            from src.services.logger_service import logger as app_logger
            try:
                with patch("src.services.orchestrator.SpineExporterService.validate", return_value=True), \
                     patch("src.services.orchestrator.SpineExporterService.export_gif", new=fake_export_gif):
                    worker._do_work()

                self.assertEqual(worker.run_context.run_id, run_id)
                self.assertEqual([d.name for d in (out_dir / "runs").iterdir()], [run_id])
                self.assertTrue((out_dir / "runs" / run_id / "heroes" / "holiday_skin" / "gif" / "idle.gif").is_file())
                self.assertTrue((out_dir / "runs" / run_id / "heroes" / "holiday_skin" / "matched" / "holiday_skin.skel").is_file())
            finally:
                if app_logger.file_handler:
                    app_logger.logger.removeHandler(app_logger.file_handler)
                    app_logger.file_handler.close()
                    app_logger.file_handler = None


class ResourceBrowserApiTests(unittest.TestCase):
    def test_api_list_files_requires_valid_folder_and_returns_paginated_items(self):
        import asyncio
        from fastapi import HTTPException
        from server import app as server

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            missing_cfg = _make_config(root / "output", root / "library")
            missing_cfg.asset_bundle_folder = str(root / "nope")
            with patch.object(server, "get_config", return_value=missing_cfg):
                with self.assertRaises(HTTPException) as err:
                    asyncio.run(server.api_browser_files())
                self.assertEqual(err.exception.status_code, 400)

            ab_dir = root / "ab"
            ab_dir.mkdir()
            (ab_dir / "activities_spine_a.ab").write_bytes(b"123")
            (ab_dir / "effects_b.ab").write_bytes(b"4567")
            valid_cfg = _make_config(root / "output", root / "library")
            valid_cfg.asset_bundle_folder = str(ab_dir)
            with patch.object(server, "get_config", return_value=valid_cfg):
                res = asyncio.run(server.api_browser_files(category="spine", page=1, page_size=10))
                self.assertEqual(res["total_files"], 2)
                self.assertEqual(res["filtered_count"], 1)
                self.assertEqual(res["items"][0]["filename"], "activities_spine_a.ab")

    def test_api_preview_allows_cached_read_during_job_but_blocks_uncached_extraction(self):
        import asyncio
        from fastapi import HTTPException
        from server import app as server

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ab_dir, out_dir, lib_dir = root / "ab", root / "output", root / "library"
            ab_dir.mkdir()
            cached_ab = ab_dir / "cached.ab"
            uncached_ab = ab_dir / "uncached.ab"
            cached_ab.write_bytes(b"cached")
            uncached_ab.write_bytes(b"uncached")
            st = cached_ab.stat()
            key = make_cache_key(cached_ab.name)
            raw = out_dir / PREVIEW_TEMP_REL / key / "raw" / "Texture2D"
            raw.mkdir(parents=True)
            Image.new("RGBA", (12, 12), "red").save(raw / "a.png")
            (out_dir / PREVIEW_TEMP_REL / key / "preview_meta.json").write_text(
                json.dumps({
                    "filename": cached_ab.name,
                    "cache_key": key,
                    "source_size": st.st_size,
                    "source_mtime_ns": st.st_mtime_ns,
                    "extracted_at": "2026-12-01T12:00:00",
                }),
                encoding="utf-8",
            )
            cfg = _make_config(out_dir, lib_dir)
            cfg.asset_bundle_folder = str(ab_dir)

            with patch.object(server, "get_config", return_value=cfg), \
                 patch.dict(server.worker_status, running=True):
                with self.assertRaises(HTTPException) as err:
                    asyncio.run(server.api_browser_preview(server.BrowserPreviewRequest(filename="uncached.ab")))
                self.assertEqual(err.exception.status_code, 409)

                res = asyncio.run(server.api_browser_preview(server.BrowserPreviewRequest(filename="cached.ab")))
                self.assertTrue(res["from_cache"])
                self.assertEqual(res["image_count"], 1)

    def test_api_preview_image_serves_png_and_rejects_traversal(self):
        from fastapi import HTTPException
        from server import app as server

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out_dir, lib_dir = root / "output", root / "library"
            key = make_cache_key("img.ab")
            raw = out_dir / PREVIEW_TEMP_REL / key / "raw" / "Texture2D"
            raw.mkdir(parents=True)
            img = raw / "pic.png"
            Image.new("RGBA", (10, 10), "green").save(img)
            cfg = _make_config(out_dir, lib_dir)

            with patch.object(server, "get_config", return_value=cfg):
                resp = server.api_browser_preview_image(key=key, path="Texture2D/pic.png")
                self.assertEqual(Path(resp.path).resolve(), img.resolve())
                with self.assertRaises(HTTPException) as err:
                    server.api_browser_preview_image(key=key, path="../preview_meta.json")
                self.assertEqual(err.exception.status_code, 400)

    def test_api_export_gif_launches_worker_and_rejects_collisions_and_running_job(self):
        import asyncio
        from fastapi import HTTPException
        from server import app as server

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out_dir, lib_dir = root / "output", root / "library"
            (lib_dir / "heroes" / "taken_id").mkdir(parents=True)
            key = make_cache_key("activities_spine_skin.ab")
            cache_dir = out_dir / PREVIEW_TEMP_REL / key
            tex_dir = cache_dir / "raw" / "Texture2D"
            txt_dir = cache_dir / "raw" / "TextAsset"
            tex_dir.mkdir(parents=True)
            txt_dir.mkdir(parents=True)
            (cache_dir / "preview_meta.json").write_text(
                json.dumps({"filename": "activities_spine_skin.ab", "cache_key": key}),
                encoding="utf-8",
            )
            Image.new("RGBA", (16, 16), "red").save(tex_dir / "skin.png")
            _write_atlas(txt_dir / "skin.atlas.asset", [("skin.png", 16, 16)])
            (txt_dir / "skin.skel.asset").write_bytes(b"\x04abcd\x063.8.75" + b"\x00" * 30)

            cfg = _make_config(out_dir, lib_dir)

            with patch.object(server, "get_config", return_value=cfg), \
                 patch.dict(server.worker_status, running=True):
                with self.assertRaises(HTTPException) as err:
                    asyncio.run(server.api_browser_export_gif(server.BrowserExportGifRequest(cache_key=key)))
                self.assertEqual(err.exception.status_code, 409)

            with patch.object(server, "get_config", return_value=cfg), \
                 patch.object(server, "active_worker", None), \
                 patch.dict(server.worker_status, running=False):
                with self.assertRaises(HTTPException) as err:
                    asyncio.run(server.api_browser_export_gif(
                        server.BrowserExportGifRequest(cache_key=key, item_ids=["skin"], custom_ids={"skin": "taken_id"})
                    ))
                self.assertEqual(err.exception.status_code, 409)

            started_args = {}

            class DummyWorker:
                def __init__(self, config, heroes, mode, run_id=None):
                    started_args["mode"] = mode
                    started_args["run_id"] = run_id
                    started_args["hero_ids"] = [h.hero_id for h in heroes]
                    self.finished = SimpleNamespace(connect=lambda cb: None)

                def isRunning(self):
                    return False

                def start(self):
                    started_args["started"] = True

            with patch.object(server, "get_config", return_value=cfg), \
                 patch.object(server, "active_worker", None), \
                 patch.dict(server.worker_status, running=False), \
                 patch.object(server, "OrchestratorWorker", DummyWorker):
                res = asyncio.run(server.api_browser_export_gif(
                    server.BrowserExportGifRequest(cache_key=key, item_ids=["skin"], custom_ids={"skin": "new_skin"})
                ))
                self.assertEqual(res["status"], "started")
                self.assertEqual(res["hero_ids"], ["new_skin"])
                self.assertEqual(started_args["mode"], "gif_only")
                self.assertTrue(started_args["started"])
                self.assertTrue(bool(started_args["run_id"]))

    def test_api_clean_generated_and_temp_delete_block_during_active_preview(self):
        import asyncio
        from fastapi import HTTPException
        from server import app as server

        with patch.object(server, "active_worker", None), \
             patch.dict(server.worker_status, running=False), \
             patch.object(server, "is_preview_running", return_value=True):
            with self.assertRaises(HTTPException) as err1:
                asyncio.run(server.api_clean_generated())
            self.assertEqual(err1.exception.status_code, 409)

            with self.assertRaises(HTTPException) as err2:
                asyncio.run(server.api_delete_all_browser_temp())
            self.assertEqual(err2.exception.status_code, 409)

    def test_api_jobs_and_staging_block_when_preview_extraction_is_running(self):
        import asyncio
        from fastapi import HTTPException
        from server import app as server

        with patch.object(server, "active_worker", None), \
             patch.dict(server.worker_status, running=False), \
             patch.object(server, "is_preview_running", return_value=True):
            with self.assertRaises(HTTPException) as err_export:
                asyncio.run(server.api_browser_export_gif(server.BrowserExportGifRequest(cache_key="any_key")))
            self.assertEqual(err_export.exception.status_code, 409)

            with self.assertRaises(HTTPException) as err_run:
                asyncio.run(server.api_run(server.RunRequest(mode="extract_only", hero_ids=["hero1"])))
            self.assertEqual(err_run.exception.status_code, 409)

            with self.assertRaises(HTTPException) as err_act:
                asyncio.run(server.api_activity_extract("9001", server.ActivityExtractRequest(activity_id="9001")))
            self.assertEqual(err_act.exception.status_code, 409)

        with tempfile.TemporaryDirectory() as folder:
            out_dir, lib_dir = Path(folder) / "output", Path(folder) / "library"
            cfg = _make_config(out_dir, lib_dir)
            with patch("src.services.resource_browser.is_cache_key_busy", return_value=True):
                with self.assertRaises(PermissionError):
                    stage_preview_spine_items("busy_key", None, cfg, out_dir)

    def test_preview_exception_cleans_orphan_cache_dir_and_preserves_existing_raw_on_rename_error(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ab_dir, out_dir, lib_dir = root / "ab", root / "output", root / "library"
            ab_dir.mkdir()
            bundle = ab_dir / "crash.ab"
            bundle.write_bytes(b"v1")
            cfg = _make_config(out_dir, lib_dir)

            with patch("src.services.resource_browser.AssetStudioService.validate", return_value=True), \
                 patch("src.services.resource_browser.AssetStudioService.extract_bundle", side_effect=OSError("unexpected crash")):
                with self.assertRaises(OSError):
                    preview_bundle(ab_dir, bundle.name, cfg, out_dir)

            key = make_cache_key(bundle.name)
            self.assertFalse((out_dir / PREVIEW_TEMP_REL / key).exists())
            self.assertEqual(get_preview_temp_status(out_dir)["cache_count"], 0)

            # Populate valid cache first, then fail rename during force re-preview
            def good_extract(self, bundle_path, output_dir, timeout_sec, export_type=None, include_types=True):
                tex_dir = Path(output_dir) / "Texture2D"
                tex_dir.mkdir(parents=True, exist_ok=True)
                Image.new("RGBA", (8, 8), "red").save(tex_dir / "keep.png")
                return True, "cmd", "ok", ""

            with patch("src.services.resource_browser.AssetStudioService.validate", return_value=True), \
                 patch("src.services.resource_browser.AssetStudioService.extract_bundle", new=good_extract):
                preview_bundle(ab_dir, bundle.name, cfg, out_dir)

            real_rename = Path.rename

            def fail_staging_rename(self, target):
                if self.name.startswith("raw_staging_") and target.name == "raw":
                    raise OSError("locked")
                return real_rename(self, target)

            with patch("src.services.resource_browser.AssetStudioService.validate", return_value=True), \
                 patch("src.services.resource_browser.AssetStudioService.extract_bundle", new=good_extract), \
                 patch.object(Path, "rename", new=fail_staging_rename):
                with self.assertRaises(OSError):
                    preview_bundle(ab_dir, bundle.name, cfg, out_dir, force=True)

            # Existing raw/ and keep.png must be restored intact!
            self.assertTrue((out_dir / PREVIEW_TEMP_REL / key / "raw" / "Texture2D" / "keep.png").is_file())

    def test_resolve_preview_image_allows_png_header_without_png_suffix_and_spine_cli_accepts_json_skeleton(self):
        from src.services.spine_service import SpineService

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out_dir = root / "output"
            key = make_cache_key("raw_png.ab")
            raw = out_dir / PREVIEW_TEMP_REL / key / "raw" / "Texture2D"
            raw.mkdir(parents=True)
            png_bytes_path = raw / "tex_asset.bytes"
            buf_path = raw / "tmp.png"
            Image.new("RGBA", (8, 8), "red").save(buf_path)
            png_bytes_path.write_bytes(buf_path.read_bytes())
            buf_path.unlink()

            self.assertEqual(resolve_preview_image(out_dir, key, "Texture2D/tex_asset.bytes"), png_bytes_path.resolve())

            matched = root / "matched"
            workspace = root / "workspace"
            matched.mkdir()
            (matched / "json_hero.json").write_text('{"skeleton":{},"bones":[],"slots":[],"animations":{}}', encoding="utf-8")
            _write_atlas(matched / "json_hero.atlas", [("json_hero.png", 8, 8)])
            Image.new("RGBA", (8, 8), "red").save(matched / "json_hero.png")

            svc = SpineService("Spine.com", _make_config(out_dir, root / "library"))
            r_root, _r_imgs, errors = svc.prepare_render_workspace("json_hero", matched, None, workspace)
            self.assertEqual(errors, [])
            self.assertEqual(r_root, 1)
            self.assertTrue((workspace / "json_hero.json").is_file())


if __name__ == "__main__":
    unittest.main()
