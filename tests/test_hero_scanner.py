import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from src.services.activity_scanner import find_hero_ab_files
from src.services.asset_matcher import AssetMatcher, classify_candidate_file
from src.services.hero_scanner import HeroScanner, classify_hero_type
from src.services.resource_indexer import classify_file


def _write_atlas(path: Path, page_name: str, w: int = 32, h: int = 32) -> None:
    lines = [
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
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


class HeroScannerTests(unittest.TestCase):
    def test_classify_hero_type_ranges(self):
        self.assertEqual(classify_hero_type("hero1001"), "Original")
        self.assertEqual(classify_hero_type("hero1125"), "Original")
        self.assertEqual(classify_hero_type("hero1201"), "Collab")
        self.assertEqual(classify_hero_type("hero1204"), "Collab")
        self.assertEqual(classify_hero_type("hero5001"), "Unknown")
        self.assertEqual(classify_hero_type("hero9999"), "Unknown")
        self.assertEqual(classify_hero_type("hero10111"), "Skin")
        self.assertEqual(classify_hero_type("hero11251"), "Skin")
        self.assertEqual(classify_hero_type("npc_boss"), "Unknown")

    def test_scan_includes_earlyres_spine_and_merges_cross_prefix_and_excludes_arb(self):
        with tempfile.TemporaryDirectory() as folder:
            ab_dir = Path(folder)
            files = [
                # Standard split spine hero (2 files -> Ready)
                "roles_showroles_spine_hero1005_depend_100.ab",
                "roles_showroles_spine_hero1005_hero1005_depend_101.ab",
                # Earlyres split spine heroes (Original, Collab, Skin)
                "earlyres_roles_showroles_spine_hero1004_depend_200.ab",
                "earlyres_roles_showroles_spine_hero1004_hero1004_depend_201.ab",
                "earlyres_roles_showroles_spine_hero1202_depend_300.ab",
                "earlyres_roles_showroles_spine_hero1202_hero1202_depend_301.ab",
                "earlyres_roles_showroles_spine_hero10341_depend_400.ab",
                "earlyres_roles_showroles_spine_hero10341_hero10341_depend_401.ab",
                # Cross-prefix hero (hero1201 has one std + one earlyres -> merged as 2 files Ready)
                "roles_showroles_spine_hero1201_hero1201_depend_500.ab",
                "earlyres_roles_showroles_spine_hero1201_hero1201_depend_501.ab",
                # Partial split spine hero (only 1 file -> Partial)
                "roles_showroles_spine_hero1099_depend_600.ab",
                # Regional/censored arb_ duplicates must be excluded
                "arb_roles_showroles_spine_hero1005_depend_700.ab",
                "arb_roles_showroles_spine_hero1005_hero1005_depend_701.ab",
                "arb_roles_showroles_spine_hero1004_depend_702.ab",
                "arb_roles_showroles_spine_hero1004_hero1004_depend_703.ab",
            ]
            for name in files:
                (ab_dir / name).write_bytes(b"x" * 1024)

            groups = {g.hero_id: g for g in HeroScanner(str(ab_dir)).scan()}
            self.assertEqual(set(groups.keys()), {"hero1004", "hero1005", "hero1099", "hero1201", "hero1202", "hero10341"})

            self.assertEqual(groups["hero1005"].file_count, 2)
            self.assertEqual(groups["hero1005"].status, "Ready")
            self.assertTrue(all(not f.name.startswith("arb_") for f in groups["hero1005"].bundle_files))

            self.assertEqual(groups["hero1004"].file_count, 2)
            self.assertEqual(groups["hero1004"].status, "Ready")
            self.assertEqual(groups["hero1004"].hero_type, "Original")

            self.assertEqual(groups["hero1201"].file_count, 2)
            self.assertEqual(groups["hero1201"].status, "Ready")
            self.assertEqual(groups["hero1201"].hero_type, "Collab")

            self.assertEqual(groups["hero1202"].file_count, 2)
            self.assertEqual(groups["hero1202"].status, "Ready")
            self.assertEqual(groups["hero1202"].hero_type, "Collab")

            self.assertEqual(groups["hero10341"].hero_type, "Skin")
            self.assertEqual(groups["hero1099"].status, "Partial")

    def test_scan_includes_self_contained_prefab_heroes_and_skips_stubs_and_variants(self):
        with tempfile.TemporaryDirectory() as folder:
            ab_dir = Path(folder)
            # Hero with split spine + stub prefab -> should NOT include prefab stub
            (ab_dir / "roles_showroles_spine_hero1005_depend_1.ab").write_bytes(b"a" * 50_000)
            (ab_dir / "roles_showroles_spine_hero1005_hero1005_depend_2.ab").write_bytes(b"a" * 50_000)
            (ab_dir / "roles_showroles_prefabs_hero1005_3.ab").write_bytes(b"s" * 4_600)

            # Self-contained single-file Spine prefabs (>= 32 KB) -> Ready with 1 file
            (ab_dir / "earlyres_roles_showroles_prefabs_hero1001_10.ab").write_bytes(b"b" * 700_000)
            (ab_dir / "roles_showroles_prefabs_hero1112_11.ab").write_bytes(b"c" * 900_000)
            (ab_dir / "roles_showroles_prefabs_hero9999_12.ab").write_bytes(b"d" * 124_000)

            # Tiny empty stub prefab (< 32 KB) -> ignored
            (ab_dir / "roles_showroles_prefabs_hero1000_13.ab").write_bytes(b"z" * 4_096)

            # Non-primary prefabs (arb_, _sa_, _mall_, dialogue_) -> ignored
            (ab_dir / "arb_roles_showroles_prefabs_hero1012_14.ab").write_bytes(b"x" * 500_000)
            (ab_dir / "earlyres_roles_showroles_prefabs_hero1011_mall_15.ab").write_bytes(b"x" * 900_000)
            (ab_dir / "roles_showroles_prefabs_hero1005_sa_16.ab").write_bytes(b"x" * 50_000)
            (ab_dir / "roles_showroles_prefabs_dialogue_hero13020_17.ab").write_bytes(b"x" * 500_000)

            groups = {g.hero_id: g for g in HeroScanner(str(ab_dir)).scan()}
            self.assertEqual(set(groups.keys()), {"hero1001", "hero1005", "hero1112", "hero9999"})

            self.assertEqual(groups["hero1005"].file_count, 2)
            self.assertEqual(groups["hero1001"].file_count, 1)
            self.assertEqual(groups["hero1001"].status, "Ready")
            self.assertEqual(groups["hero1001"].hero_type, "Original")
            self.assertEqual(groups["hero1112"].file_count, 1)
            self.assertEqual(groups["hero1112"].status, "Ready")
            self.assertEqual(groups["hero9999"].status, "Ready")
            self.assertEqual(groups["hero9999"].hero_type, "Unknown")

    def test_activity_scanner_and_resource_indexer_recognize_earlyres_and_prefab_heroes(self):
        with tempfile.TemporaryDirectory() as folder:
            ab_dir = Path(folder)
            (ab_dir / "earlyres_roles_showroles_spine_hero1202_depend_1.ab").write_bytes(b"a" * 50_000)
            (ab_dir / "earlyres_roles_showroles_spine_hero1202_hero1202_depend_2.ab").write_bytes(b"a" * 50_000)
            (ab_dir / "earlyres_roles_showroles_prefabs_hero1001_3.ab").write_bytes(b"b" * 200_000)
            (ab_dir / "arb_roles_showroles_spine_hero1202_depend_4.ab").write_bytes(b"c" * 50_000)

            found = find_hero_ab_files(str(ab_dir), ["hero1202", "hero1001"])
            self.assertEqual(len(found["hero1202"]), 2)
            self.assertEqual(found["hero1001"], ["earlyres_roles_showroles_prefabs_hero1001_3.ab"])

            self.assertEqual(classify_file("earlyres_roles_showroles_spine_hero1202_depend_1.ab"), "hero")
            self.assertEqual(classify_file("earlyres_roles_showroles_prefabs_hero1001_3.ab"), "hero")
            self.assertEqual(classify_file("roles_showroles_prefabs_hero1112_2531733545.ab"), "hero")


class AssetMatcherPrefabSpineTests(unittest.TestCase):
    def test_matches_skel_prefab_over_monobehaviour_skeletondata_json(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = root / "raw_export" / "earlyres_roles_showroles_prefabs_hero1001_1941463965" / "Convert_with_types"
            matched = root / "matched"
            txt_dir = raw / "TextAsset"
            tex_dir = raw / "Texture2D"
            mono_dir = raw / "MonoBehaviour"
            txt_dir.mkdir(parents=True)
            tex_dir.mkdir(parents=True)
            mono_dir.mkdir(parents=True)

            (mono_dir / "hero1001_SkeletonData.json").write_text(
                json.dumps({"m_Name": "hero1001_SkeletonData", "skeletonJSON": {"m_PathID": 1}}),
                encoding="utf-8",
            )
            (mono_dir / "hero1001_Atlas.json").write_text(
                json.dumps({"m_Name": "hero1001_Atlas", "atlasFile": {"m_PathID": 2}}),
                encoding="utf-8",
            )
            (txt_dir / "hero1001.skel.prefab").write_bytes(b"\x1c" + b"A" * 28 + b"\x063.8.75" + b"\x00" * 20)
            _write_atlas(txt_dir / "hero1001.atlas.prefab", "hero1001.png", 32, 32)
            Image.new("RGBA", (32, 32), "red").save(tex_dir / "hero1001.png")

            self.assertEqual(classify_candidate_file("hero1001", txt_dir / "hero1001.skel.prefab"), "skeleton")

            matcher = AssetMatcher(root / "raw_export", matched, "hero1001")
            skel, atlas, tex = matcher.match_all()
            self.assertIsNotNone(skel)
            self.assertIsNotNone(atlas)
            self.assertIsNotNone(tex)
            self.assertEqual(skel["output"], "matched/hero1001.skel")
            self.assertIn("hero1001.skel.prefab", skel["source"])
            self.assertEqual(atlas["output"], "matched/hero1001.atlas")
            self.assertTrue((matched / "hero1001.skel").is_file())
            self.assertTrue((matched / "hero1001.atlas").is_file())
            self.assertTrue((matched / "hero1001.png").is_file())

    def test_multi_variant_alpha_prefab_pairs_matching_atlas_and_creates_subfolders(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = root / "raw_export" / "earlyres_roles_showroles_prefabs_hero1012_2794765076" / "Convert_with_types"
            matched = root / "matched"
            txt_dir = raw / "TextAsset"
            tex_dir = raw / "Texture2D"
            txt_dir.mkdir(parents=True)
            tex_dir.mkdir(parents=True)

            # Make hero1012_b skeleton larger so it is chosen as primary, while hero1012_a sorts earlier alphabetically
            (txt_dir / "hero1012_a.skel.prefab").write_bytes(b"\x1c" + b"A" * 28 + b"\x063.8.75" + b"\x00" * 20)
            (txt_dir / "hero1012_b.skel.prefab").write_bytes(b"\x1c" + b"B" * 28 + b"\x063.8.75" + b"\x00" * 200)
            _write_atlas(txt_dir / "hero1012_a.atlas.prefab", "hero1012_a.png", 32, 32)
            _write_atlas(txt_dir / "hero1012_b.atlas.prefab", "hero1012_b.png", 32, 32)
            Image.new("RGBA", (32, 32), "red").save(tex_dir / "hero1012_a.png")
            Image.new("RGBA", (32, 32), "blue").save(tex_dir / "hero1012_b.png")

            matcher = AssetMatcher(root / "raw_export", matched, "hero1012")
            skel, atlas, tex = matcher.match_all()
            self.assertIn("hero1012_b.skel.prefab", skel["source"])
            self.assertIn("hero1012_b.atlas.prefab", atlas["source"])
            self.assertEqual(tex["page_name"], "hero1012_b.png")
            self.assertTrue((matched / "hero1012_a" / "hero1012_a.skel").is_file())
            self.assertTrue((matched / "hero1012_a" / "hero1012_a.atlas").is_file())
            self.assertTrue((matched / "hero1012_a" / "hero1012_a.png").is_file())
            self.assertTrue((matched / "hero1012_b" / "hero1012_b.skel").is_file())
            self.assertTrue((matched / "hero1012_b" / "hero1012_b.atlas").is_file())
            self.assertTrue((matched / "hero1012_b" / "hero1012_b.png").is_file())


if __name__ == "__main__":
    unittest.main()
