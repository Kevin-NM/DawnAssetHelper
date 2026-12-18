import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from src.services.hero_preview import (
    HERO_PREVIEW_TEMP_REL,
    delete_hero_preview_temp,
    get_cached_hero_ids,
    get_hero_preview_temp_status,
    is_hero_preview_busy,
    is_hero_preview_cached,
    is_hero_preview_running,
    preview_hero,
    resolve_hero_preview_image,
    validate_hero_preview_id,
)


def _make_config(output_root: Path, ab_folder: Path | None = None):
    return SimpleNamespace(
        asset_bundle_folder=str(ab_folder) if ab_folder else "",
        assetstudio_path="AssetStudio.CLI.exe",
        output_root=str(output_root),
        library_root=str(output_root.parent / "library"),
        timeout_minutes=5,
        assetstudio_cli_profile="Auto",
        assetstudio_game="Normal",
        assetstudio_types=["Texture2D", "TextAsset"],
        assetstudio_export_types=["tex2d", "textasset"],
        assetstudio_group_assets="ByType",
        assetstudio_export_type="Convert",
        assetstudio_fallback_export_types=["Convert", "Raw"],
        assetstudio_try_without_types=True,
        assetstudio_use_absolute_output_path=False,
    )


class HeroPreviewServiceTests(unittest.TestCase):
    def test_validate_hero_preview_id_rejects_traversal(self):
        self.assertEqual(validate_hero_preview_id("hero10341"), "hero10341")
        for bad in ("", "../hero1", "a/b", r"a\b", "hero.1"):
            with self.assertRaises(ValueError):
                validate_hero_preview_id(bad)

    def test_preview_split_two_file_hero_extracts_texture2d_and_reuses_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ab_dir = root / "ab"
            out_dir = root / "output"
            ab_dir.mkdir()

            tex_ab = ab_dir / "earlyres_roles_showroles_spine_hero10341_depend_100.ab"
            atlas_ab = ab_dir / "earlyres_roles_showroles_spine_hero10341_hero10341_depend_101.ab"
            tex_ab.write_bytes(b"tex-bundle-v1")
            atlas_ab.write_bytes(b"atlas-bundle-v1")
            config = _make_config(out_dir, ab_dir)

            calls = []

            def fake_extract(self, bundle_path, output_dir, timeout_sec, export_type=None, include_types=True):
                calls.append((bundle_path.name, list(self.config.assetstudio_types), export_type, include_types))
                if bundle_path.name == tex_ab.name:
                    tex_dir = Path(output_dir) / "Texture2D"
                    tex_dir.mkdir(parents=True, exist_ok=True)
                    Image.new("RGBA", (64, 64), "magenta").save(tex_dir / "hero10341.png")
                    return True, "cmd", "Exported 1 assets", ""
                # Atlas/material bundle contains no Texture2D: must NOT fail the hero preview
                return True, "cmd", "Nothing exported", ""

            with patch("src.services.hero_preview.AssetStudioService.validate", return_value=True), \
                 patch("src.services.hero_preview.AssetStudioService.extract_bundle", new=fake_extract):
                first = preview_hero(ab_dir, "hero10341", config, out_dir)
                self.assertFalse(first["from_cache"])
                self.assertEqual(first["hero_id"], "hero10341")
                self.assertEqual(first["hero_type"], "Skin")
                self.assertEqual(first["image_count"], 1)
                self.assertEqual(len(first["bundle_files"]), 2)
                self.assertEqual(first["images"][0]["name"], "hero10341.png")
                self.assertTrue(first["images"][0]["url"].startswith("/api/heroes/hero10341/preview-image?path="))
                # First pass should request Texture2D only
                self.assertEqual(len(calls), 2)
                self.assertTrue(all(types == ["Texture2D"] and inc is True for _, types, _, inc in calls))
                self.assertTrue(is_hero_preview_cached(ab_dir, "hero10341", out_dir))
                self.assertEqual(get_cached_hero_ids(out_dir), {"hero10341"})
                self.assertFalse(is_hero_preview_running())
                self.assertFalse(is_hero_preview_busy("hero10341"))

                # Cached call skips AssetStudio completely
                second = preview_hero(ab_dir, "hero10341", config, out_dir)
                self.assertTrue(second["from_cache"])
                self.assertEqual(len(calls), 2)
                self.assertEqual(second["image_count"], 1)

                # Changing any source .ab invalidates cache
                tex_ab.write_bytes(b"tex-bundle-v2-updated")
                self.assertFalse(is_hero_preview_cached(ab_dir, "hero10341", out_dir))
                third = preview_hero(ab_dir, "hero10341", config, out_dir)
                self.assertFalse(third["from_cache"])
                self.assertEqual(len(calls), 4)

    def test_preview_single_file_prefab_falls_back_to_without_types_when_tex2d_empty(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ab_dir = root / "ab"
            out_dir = root / "output"
            ab_dir.mkdir()
            prefab_ab = ab_dir / "earlyres_roles_showroles_prefabs_hero1001_1941463965.ab"
            prefab_ab.write_bytes(b"p" * 64_000)
            config = _make_config(out_dir, ab_dir)

            attempts = []

            def fake_extract(self, bundle_path, output_dir, timeout_sec, export_type=None, include_types=True):
                attempts.append((export_type, include_types))
                if include_types:
                    return True, "cmd", "Nothing exported", ""
                tex_dir = Path(output_dir) / "Texture2D"
                tex_dir.mkdir(parents=True, exist_ok=True)
                Image.new("RGBA", (32, 32), "cyan").save(tex_dir / "hero1001.png")
                return True, "cmd", "Exported 1", ""

            with patch("src.services.hero_preview.AssetStudioService.validate", return_value=True), \
                 patch("src.services.hero_preview.AssetStudioService.extract_bundle", new=fake_extract):
                res = preview_hero(ab_dir, "hero1001", config, out_dir)
                self.assertEqual(res["image_count"], 1)
                self.assertEqual(res["images"][0]["name"], "hero1001.png")
                self.assertEqual(attempts, [("Convert", True), ("Convert", False)])

    def test_preview_failure_preserves_existing_cache_and_cleans_orphan(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ab_dir = root / "ab"
            out_dir = root / "output"
            ab_dir.mkdir()
            ab_file = ab_dir / "roles_showroles_prefabs_hero1112_2531733545.ab"
            ab_file.write_bytes(b"p" * 64_000)
            config = _make_config(out_dir, ab_dir)

            with patch("src.services.hero_preview.AssetStudioService.validate", return_value=True), \
                 patch("src.services.hero_preview.AssetStudioService.extract_bundle", side_effect=OSError("crash")):
                with self.assertRaises(OSError):
                    preview_hero(ab_dir, "hero1112", config, out_dir)
            self.assertFalse((out_dir / HERO_PREVIEW_TEMP_REL / "hero1112").exists())

            def good_extract(self, bundle_path, output_dir, timeout_sec, export_type=None, include_types=True):
                tex_dir = Path(output_dir) / "Texture2D"
                tex_dir.mkdir(parents=True, exist_ok=True)
                Image.new("RGBA", (16, 16), "green").save(tex_dir / "keep.png")
                return True, "cmd", "ok", ""

            with patch("src.services.hero_preview.AssetStudioService.validate", return_value=True), \
                 patch("src.services.hero_preview.AssetStudioService.extract_bundle", new=good_extract):
                preview_hero(ab_dir, "hero1112", config, out_dir)

            real_rename = Path.rename

            def fail_rename(self, target):
                if self.name.startswith("raw_staging_") and target.name == "raw":
                    raise OSError("locked")
                return real_rename(self, target)

            with patch("src.services.hero_preview.AssetStudioService.validate", return_value=True), \
                 patch("src.services.hero_preview.AssetStudioService.extract_bundle", new=good_extract), \
                 patch.object(Path, "rename", new=fail_rename):
                with self.assertRaises(OSError):
                    preview_hero(ab_dir, "hero1112", config, out_dir, force=True)

            # Old cache restored intact
            img_path = resolve_hero_preview_image(
                out_dir, "hero1112", "roles_showroles_prefabs_hero1112_2531733545/Texture2D/keep.png"
            )
            self.assertTrue(img_path.is_file())

    def test_resolve_image_and_temp_status_and_delete(self):
        with tempfile.TemporaryDirectory() as folder:
            out_dir = Path(folder) / "output"
            for hid, payload in (("hero1001", b"1" * 100), ("hero1002", b"2" * 200)):
                raw = out_dir / HERO_PREVIEW_TEMP_REL / hid / "raw" / "bundle" / "Texture2D"
                raw.mkdir(parents=True)
                Image.new("RGBA", (8, 8), "red").save(raw / f"{hid}.png")
                (raw / "note.txt").write_bytes(payload)
                (out_dir / HERO_PREVIEW_TEMP_REL / hid / "preview_meta.json").write_text(
                    json.dumps({"hero_id": hid, "bundles": [], "extracted_at": "2026-12-18T15:00:00"}),
                    encoding="utf-8",
                )

            resolved = resolve_hero_preview_image(out_dir, "hero1001", "bundle/Texture2D/hero1001.png")
            self.assertTrue(resolved.is_file())
            for bad_path in ("../preview_meta.json", "bundle/Texture2D/note.txt", "/abs.png"):
                with self.assertRaises(ValueError):
                    resolve_hero_preview_image(out_dir, "hero1001", bad_path)

            status = get_hero_preview_temp_status(out_dir)
            self.assertEqual(status["cache_count"], 2)
            self.assertEqual({i["hero_id"] for i in status["items"]}, {"hero1001", "hero1002"})

            single = delete_hero_preview_temp(out_dir, "hero1001")
            self.assertEqual(single["removed_count"], 1)
            self.assertEqual(get_hero_preview_temp_status(out_dir)["cache_count"], 1)

            all_res = delete_hero_preview_temp(out_dir)
            self.assertEqual(all_res["removed_count"], 1)
            self.assertEqual(get_hero_preview_temp_status(out_dir)["cache_count"], 0)


class HeroPreviewApiTests(unittest.TestCase):
    def test_api_heroes_includes_is_cached_and_hero_name(self):
        import asyncio
        from server import app as server

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ab_dir, out_dir = root / "ab", root / "output"
            ab_dir.mkdir()
            (ab_dir / "roles_showroles_prefabs_hero1001_10.ab").write_bytes(b"a" * 64_000)
            (ab_dir / "roles_showroles_prefabs_hero1112_11.ab").write_bytes(b"b" * 64_000)
            raw = out_dir / HERO_PREVIEW_TEMP_REL / "hero1001" / "raw"
            raw.mkdir(parents=True)
            (out_dir / HERO_PREVIEW_TEMP_REL / "hero1001" / "preview_meta.json").write_text("{}", encoding="utf-8")

            cfg = _make_config(out_dir, ab_dir)
            with patch.object(server, "get_config", return_value=cfg), \
                 patch.object(server, "_load_hero_metadata", return_value={"hero1001": {"hero_name": "凱瑟琳"}}):
                heroes = asyncio.run(server.api_scan_heroes())
                by_id = {h["hero_id"]: h for h in heroes}
                self.assertTrue(by_id["hero1001"]["is_cached"])
                self.assertEqual(by_id["hero1001"]["hero_name"], "凱瑟琳")
                self.assertFalse(by_id["hero1112"]["is_cached"])
                self.assertEqual(by_id["hero1112"]["hero_name"], "")

    def test_api_preview_allowed_during_running_job_for_both_cached_and_uncached(self):
        import asyncio
        from server import app as server

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ab_dir, out_dir = root / "ab", root / "output"
            ab_dir.mkdir()
            cached_ab = ab_dir / "roles_showroles_prefabs_hero1001_10.ab"
            uncached_ab = ab_dir / "roles_showroles_prefabs_hero1112_11.ab"
            cached_ab.write_bytes(b"a" * 64_000)
            uncached_ab.write_bytes(b"b" * 64_000)
            st = cached_ab.stat()
            raw = out_dir / HERO_PREVIEW_TEMP_REL / "hero1001" / "raw" / cached_ab.stem / "Texture2D"
            raw.mkdir(parents=True)
            Image.new("RGBA", (12, 12), "red").save(raw / "hero1001.png")
            (out_dir / HERO_PREVIEW_TEMP_REL / "hero1001" / "preview_meta.json").write_text(
                json.dumps({
                    "hero_id": "hero1001",
                    "bundles": [{"filename": cached_ab.name, "size": st.st_size, "mtime_ns": st.st_mtime_ns}],
                    "extracted_at": "2026-12-18T15:00:00",
                }),
                encoding="utf-8",
            )
            cfg = _make_config(out_dir, ab_dir)

            def fake_extract(self, bundle_path, output_dir, timeout_sec, export_type=None, include_types=True):
                tex_dir = Path(output_dir) / "Texture2D"
                tex_dir.mkdir(parents=True, exist_ok=True)
                Image.new("RGBA", (12, 12), "green").save(tex_dir / "hero1112.png")
                return True, "cmd", "ok", ""

            with patch.object(server, "get_config", return_value=cfg), \
                 patch.object(server, "_load_hero_metadata", return_value={"hero1001": {"hero_name": "凱瑟琳"}}), \
                 patch.dict(server.worker_status, running=True), \
                 patch("src.services.hero_preview.AssetStudioService.validate", return_value=True), \
                 patch("src.services.hero_preview.AssetStudioService.extract_bundle", new=fake_extract):
                # Uncached hero preview must also succeed while a job is running
                uncached_res = asyncio.run(server.api_hero_preview("hero1112", server.HeroPreviewRequest()))
                self.assertFalse(uncached_res["from_cache"])
                self.assertEqual(uncached_res["image_count"], 1)

                res = asyncio.run(server.api_hero_preview("hero1001", server.HeroPreviewRequest()))
                self.assertTrue(res["from_cache"])
                self.assertEqual(res["hero_name"], "凱瑟琳")
                self.assertEqual(res["image_count"], 1)

    def test_api_preview_image_and_active_hero_preview_blocks_cleanup_but_not_run(self):
        import asyncio
        from fastapi import HTTPException
        from server import app as server

        with tempfile.TemporaryDirectory() as folder:
            out_dir = Path(folder) / "output"
            raw = out_dir / HERO_PREVIEW_TEMP_REL / "hero1001" / "raw" / "bundle" / "Texture2D"
            raw.mkdir(parents=True)
            img = raw / "pic.png"
            Image.new("RGBA", (8, 8), "blue").save(img)
            cfg = _make_config(out_dir)

            with patch.object(server, "get_config", return_value=cfg):
                resp = server.api_hero_preview_image("hero1001", path="bundle/Texture2D/pic.png")
                self.assertEqual(Path(resp.path).resolve(), img.resolve())
                with self.assertRaises(HTTPException) as bad:
                    server.api_hero_preview_image("hero1001", path="../preview_meta.json")
                self.assertEqual(bad.exception.status_code, 400)

        started = {}

        class DummyWorker:
            def __init__(self, config, heroes, mode, run_id=None):
                started["mode"] = mode
                started["hero_ids"] = [h.hero_id for h in heroes]
                self.finished = SimpleNamespace(connect=lambda cb: None)

            def isRunning(self):
                return False

            def start(self):
                started["started"] = True

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ab_dir = root / "ab"
            ab_dir.mkdir()
            (ab_dir / "roles_showroles_prefabs_hero1001_10.ab").write_bytes(b"a" * 64_000)
            cfg = _make_config(root / "output", ab_dir)

            with patch.object(server, "get_config", return_value=cfg), \
                 patch.object(server, "active_worker", None), \
                 patch.dict(server.worker_status, running=False), \
                 patch.object(server, "is_preview_running", return_value=False), \
                 patch.object(server, "is_hero_preview_running", return_value=True), \
                 patch.object(server, "OrchestratorWorker", DummyWorker):
                # Starting a hero job while PNG preview is running must be allowed
                run_res = asyncio.run(server.api_run(server.RunRequest(mode="extract_only", hero_ids=["hero1001"])))
                self.assertEqual(run_res["status"], "started")
                self.assertTrue(started.get("started"))

            # Destructive temp cleanup must still be blocked while hero preview is running
            with patch.object(server, "active_worker", None), \
                 patch.dict(server.worker_status, running=False), \
                 patch.object(server, "is_hero_preview_running", return_value=True):
                with self.assertRaises(HTTPException) as err_clean:
                    asyncio.run(server.api_clean_generated())
                self.assertEqual(err_clean.exception.status_code, 409)

                with self.assertRaises(HTTPException) as err_del:
                    asyncio.run(server.api_delete_all_hero_preview_temp())
                self.assertEqual(err_del.exception.status_code, 409)

    def test_gif_only_auto_extracts_when_matched_missing_and_bundles_present(self):
        import sys
        import server.pyside_stubs as _stubs
        sys.modules.setdefault("PySide6", type(sys)("PySide6"))
        sys.modules.setdefault("PySide6.QtCore", type(sys)("PySide6.QtCore"))
        sys.modules["PySide6.QtCore"].QObject = _stubs.QObject
        sys.modules["PySide6.QtCore"].Signal = _stubs.Signal
        sys.modules["PySide6.QtCore"].QThread = _stubs.QThread

        from src.models import HeroBundleGroup
        from src.services.logger_service import logger as app_logger
        from src.services.orchestrator import OrchestratorWorker

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ab_dir, out_dir = root / "ab", root / "output"
            ab_dir.mkdir()
            bundle = ab_dir / "roles_showroles_prefabs_hero11241_1.ab"
            bundle.write_bytes(b"b" * 64_000)

            cfg = _make_config(out_dir, ab_dir)
            cfg.gif_engine = "spine_exporter"
            cfg.spine_exporter_path = "spine-export-cli.cmd"
            cfg.gif_postprocess_enabled = False
            cfg.gif_spinepro_reencode_enabled = False

            hero = HeroBundleGroup(
                hero_id="hero11241", hero_number=11241, hero_type="Skin",
                variant_ids=[], bundle_files=[bundle], file_count=1, total_size=bundle.stat().st_size, status="Ready",
            )
            worker = OrchestratorWorker(cfg, [hero], mode="gif_only")

            def fake_extract(self, bundle_path, output_dir, timeout_sec, export_type=None, include_types=True):
                tex_dir = Path(output_dir) / "Texture2D"
                txt_dir = Path(output_dir) / "TextAsset"
                tex_dir.mkdir(parents=True, exist_ok=True)
                txt_dir.mkdir(parents=True, exist_ok=True)
                Image.new("RGBA", (16, 16), "red").save(tex_dir / "hero11241.png")
                (txt_dir / "hero11241.skel.asset").write_bytes(b"\x1c" + b"A" * 28 + b"\x063.8.75" + b"\x00" * 20)
                (txt_dir / "hero11241.atlas.asset").write_text(
                    "\nhero11241.png\nsize: 16,16\nformat: RGBA8888\nfilter: Linear,Linear\nrepeat: none\nbody\n  rotate: false\n  xy: 0, 0\n  size: 16, 16\n  orig: 16, 16\n  offset: 0, 0\n  index: -1\n",
                    encoding="utf-8",
                )
                return True, "cmd", "Exported 3", ""

            def fake_export_gif(self, hero_id, matched_dir, gif_output_dir, **kwargs):
                gif_output_dir.mkdir(parents=True, exist_ok=True)
                Image.new("RGBA", (16, 16), "red").save(gif_output_dir / "idle.gif")
                return "success", 1, [], [], ["idle.gif"], "ok", "", 0

            try:
                with patch("src.services.orchestrator.AssetStudioService.validate", return_value=True), \
                     patch("src.services.orchestrator.AssetStudioService.extract_bundle", new=fake_extract), \
                     patch("src.services.orchestrator.SpineExporterService.validate", return_value=True), \
                     patch("src.services.orchestrator.SpineExporterService.export_gif", new=fake_export_gif):
                    worker._do_work()

                self.assertEqual(worker.run_summary["gif_success_count"], 1)
                self.assertEqual(worker.run_summary["gif_failed_count"], 0)
            finally:
                if app_logger.file_handler:
                    app_logger.logger.removeHandler(app_logger.file_handler)
                    app_logger.file_handler.close()
                    app_logger.file_handler = None


if __name__ == "__main__":
    unittest.main()
