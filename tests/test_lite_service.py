#!/usr/bin/env python3
"""Automated tests for BazaarSkinLite custom hero retargeting, exclusivity, and UI."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path

LITE_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = LITE_ROOT.parent
if str(LITE_ROOT) not in sys.path:
    sys.path.insert(0, str(LITE_ROOT))
if str(LITE_ROOT / "core") not in sys.path:
    sys.path.insert(0, str(LITE_ROOT / "core"))

from PIL import Image

from core.bazaar_skin_manager import validate_pack
from core.lite_service import LiteSkinService
from core.mod_studio_core import StudioWorkspace, _retarget_audio_manifest_payload
from core.paths import (
    adapters_dir,
    audio_route_catalog_path,
    bepinex_archive_path,
    data_root,
    runtime_dll_path,
    spine_converter_path,
)


def _find_sample_spine_zip(prefer: str = "ines") -> Path | None:
    out_dir = WORKSPACE_ROOT / "output"
    if not out_dir.is_dir():
        return None
    zips = sorted(out_dir.rglob("*.zip"))
    for zp in zips:
        if prefer.casefold() in zp.name.casefold():
            return zp
    return zips[0] if zips else None


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_dummy_wav_bytes() -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        path = Path(tf.name)
    try:
        with wave.open(str(path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(22050)
            wf.writeframes(b"\x00\x00" * 2205)
        return path.read_bytes()
    finally:
        path.unlink(missing_ok=True)


def _make_dummy_png_bytes(size: tuple[int, int] = (256, 256)) -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        path = Path(tf.name)
    try:
        img = Image.new("RGBA", size, (40, 110, 220, 255))
        img.save(path, format="PNG")
        return path.read_bytes()
    finally:
        path.unlink(missing_ok=True)


class LiteSkinServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self._prev_env = os.environ.get("BAZAAR_SKIN_LITE_DATA_DIR")
        self._prev_upd_env = os.environ.get("BAZAAR_SKIN_LITE_DISABLE_UPDATE_CHECK")
        os.environ["BAZAAR_SKIN_LITE_DATA_DIR"] = self._tmp.name
        os.environ["BAZAAR_SKIN_LITE_DISABLE_UPDATE_CHECK"] = "1"
        self.service = LiteSkinService()

    def tearDown(self) -> None:
        from core.app_logging import close_logger

        close_logger()
        if self._prev_env is None:
            os.environ.pop("BAZAAR_SKIN_LITE_DATA_DIR", None)
        else:
            os.environ["BAZAAR_SKIN_LITE_DATA_DIR"] = self._prev_env
        if self._prev_upd_env is None:
            os.environ.pop("BAZAAR_SKIN_LITE_DISABLE_UPDATE_CHECK", None)
        else:
            os.environ["BAZAAR_SKIN_LITE_DISABLE_UPDATE_CHECK"] = self._prev_upd_env
        self._tmp.cleanup()

    def test_bundled_resources_and_eight_hero_options(self) -> None:
        self.assertTrue(runtime_dll_path().is_file())
        self.assertTrue(bepinex_archive_path().is_file())
        self.assertTrue(spine_converter_path().is_file())
        self.assertTrue(audio_route_catalog_path().is_file())
        self.assertTrue(adapters_dir().is_dir())

        options = self.service.hero_options()
        self.assertEqual(len(options), 8)
        heroes = {o.hero for o in options}
        self.assertEqual(
            heroes,
            {"Mak", "Vanessa", "Pygmalien", "Dooley", "Jules", "Stelle", "Karnok", "Hero8"},
        )
        self.assertEqual(data_root(), Path(self._tmp.name).resolve())

    def test_import_spine_pack_and_retarget_to_another_hero(self) -> None:
        archive = _find_sample_spine_zip("ines")
        if archive is None:
            self.skipTest("Sample all-in-one ZIP not present")

        # Import Vanessa Spine pack directly targeting Mak's initial skin
        info, replaced = self.service.import_zip(archive, target_adapter_id="mak-default")
        self.assertIsNone(replaced)
        self.assertEqual(info.source_hero, "Vanessa")
        self.assertEqual(info.assigned_adapter_id, "mak-default")
        self.assertEqual(info.assigned_hero, "Mak")
        self.assertTrue(info.has_spine)
        self.assertTrue(info.enabled)
        self.assertGreaterEqual(info.visual_slot_count, 3)

        # Simulate cross-hero materialization and verify Spine request targets mak-default!
        ws_orig = StudioWorkspace.load(info.workspace_dir)
        mak_adapter = self.service._registry.find_by_id("mak-default")
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "retargeted"
            shutil.copytree(ws_orig.directory, dst)
            ws_mak = StudioWorkspace.load(dst)
            ws_mak.state["target"] = dict(mak_adapter.payload["target"])
            audio = ws_mak.audio_manifest()
            if audio:
                remapped = _retarget_audio_manifest_payload(audio, ws_mak.state["target"])
                ws_mak.audio_manifest_path().write_text(
                    json.dumps(remapped, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            ws_mak.save()
            ws_mak.build_pack()
            self.assertEqual(validate_pack(ws_mak.directory), [])
            req = ws_mak._spine_request(ws_mak.directory)
            self.assertIsNotNone(req)
            self.assertEqual(req["adapter_id"], "mak-default")

    def test_strict_one_skin_per_hero_and_reassignment(self) -> None:
        all_in_one = _find_sample_spine_zip("ines")
        static_only = _find_sample_spine_zip("mlynar")
        if all_in_one is None or static_only is None or all_in_one == static_only:
            self.skipTest("Two distinct sample ZIPs not present")

        # Assign p1 to Mak, then assign p2 to Mak -> p1 must be bumped off Mak
        p1, rep1 = self.service.import_zip(all_in_one, target_adapter_id="mak-default")
        self.assertIsNone(rep1)
        p2, rep2 = self.service.import_zip(static_only, target_adapter_id="mak-default")
        self.assertEqual(rep2, p1.name)

        packs = {p.pack_id: p for p in self.service.list_packs()}
        self.assertIsNone(packs[p1.pack_id].assigned_adapter_id)
        self.assertEqual(packs[p2.pack_id].assigned_adapter_id, "mak-default")

        # Assign p1 to Pygmalien -> both p1 (Pygmalien) and p2 (Mak) active simultaneously!
        rep3 = self.service.assign_pack(p1.pack_id, "pygmalien-default")
        self.assertIsNone(rep3)
        packs = {p.pack_id: p for p in self.service.list_packs()}
        self.assertEqual(packs[p1.pack_id].assigned_adapter_id, "pygmalien-default")
        self.assertEqual(packs[p2.pack_id].assigned_adapter_id, "mak-default")

        # Attempting to move p1 onto Mak while p2 occupies Mak must be rejected without
        # altering either pack's existing assignment!
        with self.assertRaisesRegex(ValueError, "一名角色只能安装一个皮肤"):
            self.service.assign_pack(p1.pack_id, "mak-default")
        packs = {p.pack_id: p for p in self.service.list_packs()}
        self.assertEqual(packs[p1.pack_id].assigned_adapter_id, "pygmalien-default")
        self.assertEqual(packs[p2.pack_id].assigned_adapter_id, "mak-default")

        # Once p2 is unassigned from Mak, p1 can switch to Mak cleanly
        self.service.assign_pack(p2.pack_id, None)
        self.service.assign_pack(p1.pack_id, "mak-default")
        packs = {p.pack_id: p for p in self.service.list_packs()}
        self.assertEqual(packs[p1.pack_id].assigned_adapter_id, "mak-default")
        self.assertIsNone(packs[p2.pack_id].assigned_adapter_id)

        # Unassign p1
        self.service.assign_pack(p1.pack_id, None)
        packs = {p.pack_id: p for p in self.service.list_packs()}
        self.assertIsNone(packs[p1.pack_id].assigned_adapter_id)

    def test_import_audio_pack_and_cross_hero_retarget(self) -> None:
        catalog = json.loads(audio_route_catalog_path().read_text(encoding="utf-8"))
        mak_entry = next(
            h for h in catalog["heroes"] if str(h.get("hero")).casefold() == "mak"
        )
        first_route = mak_entry["routes"][0]

        wav_bytes = _make_dummy_wav_bytes()
        wav_sha = _sha256_bytes(wav_bytes)
        png_bytes = _make_dummy_png_bytes((256, 256))
        audio_manifest = {
            "schema_version": 1,
            "pack_id": "test.mak.audio",
            "target": {"game": "the-bazaar", "hero": "Mak", "skin": "Skin_MAK_01/A"},
            "fallback": "original",
            "routes": [
                {
                    "logical_slot": first_route["logical_slot"],
                    "event_guid": first_route["event_guid"],
                    "event_path": first_route["event_path"],
                    "selectors": first_route.get("selectors") or [],
                    "variants": [
                        {
                            "file": "audio/test_line.wav",
                            "sha256": wav_sha,
                            "weight": 1,
                        }
                    ],
                }
            ],
        }
        audio_manifest_bytes = json.dumps(audio_manifest, indent=2).encode("utf-8")

        mak_adapter = json.loads(
            (adapters_dir() / "mak-default.json").read_text(encoding="utf-8")
        )
        portrait_slot = dict(
            next(
                s
                for s in mak_adapter["visual_replacements"]
                if s["slot"] == "portrait_small"
            )
        )
        portrait_slot["file"] = "assets/portrait_small.png"

        mod_json = {
            "schema_version": 1,
            "id": "test.mak.audio",
            "name": "Mak Voice Test",
            "version": "1.0.0",
            "enabled": True,
            "target": dict(mak_adapter["target"]),
            "adapter": {
                "id": mak_adapter["id"],
                "version": mak_adapter["adapter_version"],
            },
            "visual_replacements": [portrait_slot],
            "audio_manifest": "audio-manifest.json",
        }
        asset_index = {
            "schema_version": 1,
            "files": {
                "assets/portrait_small.png": {
                    "sha256": _sha256_bytes(png_bytes),
                    "bytes": len(png_bytes),
                },
                "audio-manifest.json": {
                    "sha256": _sha256_bytes(audio_manifest_bytes),
                    "bytes": len(audio_manifest_bytes),
                },
                "audio/test_line.wav": {
                    "sha256": wav_sha,
                    "bytes": len(wav_bytes),
                },
            },
        }

        zip_path = Path(self._tmp.name) / "mak_audio_pack.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("mod.json", json.dumps(mod_json, indent=2))
            zf.writestr("asset-index.json", json.dumps(asset_index, indent=2))
            zf.writestr("assets/portrait_small.png", png_bytes)
            zf.writestr("audio-manifest.json", audio_manifest_bytes)
            zf.writestr("audio/test_line.wav", wav_bytes)

        # Assign Mak audio pack to Vanessa!
        info, _ = self.service.import_zip(zip_path, target_adapter_id="vanessa-default")
        self.assertEqual(info.assigned_hero, "Vanessa")
        self.assertEqual(info.audio_route_count, 1)

        vanessa_adapter = self.service._registry.find_by_id("vanessa-default")
        remapped = _retarget_audio_manifest_payload(
            audio_manifest, vanessa_adapter.payload["target"]
        )
        self.assertEqual(remapped["target"]["hero"], "Vanessa")
        self.assertGreaterEqual(len(remapped["routes"]), 1)

    def test_import_non_default_community_pack_retargeted_to_dooley(self) -> None:
        png_bytes = _make_dummy_png_bytes((256, 256))
        mod_json = {
            "schema_version": 1,
            "id": "community.vanessa.17a.custom",
            "name": "Community Skin 17A",
            "version": "1.0.0",
            "target": {
                "game": "the-bazaar",
                "hero": "Vanessa",
                "skin": "Skin_VAN_17/A",
                "skin_name_contains": "VAN_17a",
            },
            "visual_replacements": [
                {
                    "slot": "portrait_small",
                    "match_names": ["Skin_VAN_17a_Portrait"],
                    "file": "assets/portrait_small.png",
                }
            ],
        }
        asset_index = {
            "schema_version": 1,
            "files": {
                "assets/portrait_small.png": {
                    "sha256": _sha256_bytes(png_bytes),
                    "bytes": len(png_bytes),
                }
            },
        }
        zip_path = Path(self._tmp.name) / "non_default_community.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("mod.json", json.dumps(mod_json, indent=2))
            zf.writestr("asset-index.json", json.dumps(asset_index, indent=2))
            zf.writestr("assets/portrait_small.png", png_bytes)

        info, _ = self.service.import_zip(zip_path, target_adapter_id="dooley-default")
        self.assertEqual(info.assigned_adapter_id, "dooley-default")
        self.assertEqual(info.assigned_hero, "Dooley")
        self.assertEqual(validate_pack(info.workspace_dir), [])

    def test_arched_portrait_clipping_geometry(self) -> None:
        from core.portrait_frame import (
            apply_arched_portrait_mask,
            clip_portrait_file_in_place,
            has_transparent_portrait_backdrop,
            render_portrait_preview_with_frame,
        )

        solid = Image.new("RGBA", (1024, 1024), (200, 120, 80, 255))
        self.assertFalse(has_transparent_portrait_backdrop(solid))
        clipped = apply_arched_portrait_mask(solid)
        # Above arch peak & top-left/top-right shoulder corners must be transparent
        self.assertEqual(clipped.getpixel((512, 100))[3], 0)
        self.assertEqual(clipped.getpixel((100, 180))[3], 0)
        self.assertEqual(clipped.getpixel((924, 180))[3], 0)
        # Side & bottom outer borders must be transparent
        self.assertEqual(clipped.getpixel((30, 512))[3], 0)
        self.assertEqual(clipped.getpixel((990, 512))[3], 0)
        self.assertEqual(clipped.getpixel((512, 980))[3], 0)
        # Inside arch peak, middle, and lower body must remain opaque
        self.assertEqual(clipped.getpixel((512, 220))[3], 255)
        self.assertEqual(clipped.getpixel((512, 512))[3], 255)
        self.assertEqual(clipped.getpixel((200, 400))[3], 255)
        self.assertEqual(clipped.getpixel((824, 400))[3], 255)

        # 3D open-top pop-out mode keeps top open while still clipping left/right/bottom
        cutout = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
        from PIL import ImageDraw as _ID
        _ID.Draw(cutout).rectangle((300, 40, 720, 1000), fill=(255, 180, 200, 255))
        self.assertTrue(has_transparent_portrait_backdrop(cutout))
        pop_clipped = apply_arched_portrait_mask(cutout, pop_out_top=True)
        self.assertEqual(pop_clipped.getpixel((512, 80))[3], 255)
        self.assertEqual(pop_clipped.getpixel((512, 980))[3], 0)
        self.assertEqual(pop_clipped.getpixel((30, 512))[3], 0)
        preview_3d = render_portrait_preview_with_frame(
            cutout, pop_out_top=True, background_image=solid, preview_size=256
        )
        self.assertEqual(preview_3d.size, (256, 256))

        # Verify animated portrait sprite-sheet transform & open-top clipping
        from core.portrait_frame import clip_portrait_sheet_in_place

        sheet_p = Path(self._tmp.name) / "anim_sheet.png"
        sheet_img = Image.new("RGBA", (256, 256), (255, 180, 200, 255))
        sheet_img.save(sheet_p, format="PNG")
        self.assertFalse(
            clip_portrait_sheet_in_place(sheet_p, cols=2, rows=2, frames=4, pop_out_top=True)
        )
        self.assertTrue(
            clip_portrait_sheet_in_place(
                sheet_p, cols=2, rows=2, frames=4, offset_y=-10.0, pop_out_top=True
            )
        )
        with Image.open(sheet_p) as s_out:
            # Top of cell (0,0) stays open; bottom border of cell (0,0) clipped
            self.assertEqual(s_out.getpixel((64, 10))[3], 255)
            self.assertEqual(s_out.getpixel((64, 124))[3], 0)

        # Verify file-level clip + build_pack + validate_pack on real pack
        archive = _find_sample_spine_zip("ines")
        if archive is not None:
            info, _ = self.service.import_zip(archive, target_adapter_id="vanessa-default")
            ws = StudioWorkspace.load(info.workspace_dir)
            pg = ws.visual_path("portrait_gameplay")
            self.assertIsNotNone(pg)
            self.assertTrue(clip_portrait_file_in_place(pg))
            ws.build_pack()
            self.assertEqual(validate_pack(ws.directory), [])

    def test_spine_compatibility_mode_allows_new_bundle_hash(self) -> None:
        from unittest.mock import patch
        from core.bazaar_skin_manager import GameInstall
        import core.spine_manager_core as smc

        archive = _find_sample_spine_zip("ines")
        if archive is None:
            self.skipTest("Sample all-in-one ZIP not present")

        info, _ = self.service.import_zip(archive, target_adapter_id="vanessa-default")
        ws = StudioWorkspace.load(info.workspace_dir)
        req = ws._spine_request(ws.directory)
        self.assertIsNotNone(req)

        # Build a fake game dir with a brand-new (unlisted) bundle hash
        fake_game_dir = Path(self._tmp.name) / "fake_game"
        bundle_path = (
            fake_game_dir
            / "TheBazaar_Data"
            / "StreamingAssets"
            / "aa"
            / "StandaloneWindows64"
            / "skin_van_01_assets_all.bundle"
        )
        bundle_path.parent.mkdir(parents=True, exist_ok=True)
        bundle_path.write_bytes(b"new-game-build-1.0.13175-bundle-bytes")
        game = GameInstall(
            game_dir=fake_game_dir,
            manifest=None,
            build_id="99999999",
            complete=True,
        )

        staging = Path(self._tmp.name) / "staging"
        staging.mkdir()

        captured_export_dirs: list[Path | None] = []

        def _fake_patch_bundle(
            source, output, package, bundle_target, placement, orig_export_dir=None
        ):
            captured_export_dirs.append(orig_export_dir)
            output.write_bytes(b"patched-spine-bundle")
            return {
                "source_crc32": 0x11223344,
                "output_crc32": 0x55667788,
                "automatic_scale": 1.0,
                "final_scale": 0.85,
                "output_sha256": _sha256_bytes(b"patched-spine-bundle"),
            }

        with (
            patch.object(smc, "_resolve_contract_prefix", return_value="Skin_VAN_01a"),
            patch.object(smc, "patch_bundle", side_effect=_fake_patch_bundle),
        ):
            combined, normalized = smc.prepare_spine_native_patches(
                [req], game, staging, []
            )
        self.assertEqual(len(combined), 1)
        self.assertEqual(len(normalized), 1)
        self.assertEqual(len(captured_export_dirs), 1)
        self.assertIsNotNone(captured_export_dirs[0])
        self.assertEqual(captured_export_dirs[0].name, "_orig_spine")
        self.assertEqual(combined[0]["mode"], "spine_bundle")
        self.assertEqual(
            combined[0]["original_sha256"],
            _sha256_bytes(b"new-game-build-1.0.13175-bundle-bytes"),
        )

    def test_catalog_patch_zero_crc_bundle_size(self) -> None:
        import struct
        from core.bazaar_skin_manager import GameInstall, prepare_native_catalog_patch

        fake_game_dir = Path(self._tmp.name) / "fake_game_cat"
        aa_dir = fake_game_dir / "TheBazaar_Data" / "StreamingAssets" / "aa"
        aa_dir.mkdir(parents=True, exist_ok=True)
        bname = b"skin_van_01_assets_all.bundle"
        hash_bytes = b"9d024220188ca676564bfdb378b52d79"
        orig_size = 17565764
        new_size = 24000000
        # Build synthetic catalog.bin matching build 26592248 zero-CRC layout
        prefix = b"\x00" * 32
        hash_off = len(prefix) + len(bname) + 4
        cat_bytes = (
            prefix
            + bname
            + struct.pack("<I", len(hash_bytes))
            + hash_bytes
            + struct.pack("<4I", 0x00031401, hash_off, 0, orig_size)
            + b"\x00" * 32
        )
        (aa_dir / "catalog.bin").write_bytes(cat_bytes)

        game = GameInstall(
            game_dir=fake_game_dir,
            manifest=None,
            build_id="26592248",
            complete=True,
        )
        staging = Path(self._tmp.name) / "cat_staging"
        staging.mkdir()
        prepared = [
            {
                "target": str(aa_dir / "StandaloneWindows64" / "skin_van_01_assets_all.bundle"),
                "staged": str(staging / "patched.bundle"),
                "original_crc32": "4ed798d1",
                "patched_crc32": "12345678",
                "original_size": orig_size,
                "patched_size": new_size,
            }
        ]
        result = prepare_native_catalog_patch(prepared, game, staging)
        self.assertIsNotNone(result)
        self.assertEqual(result["entries"][0]["mode"], "zero_crc_bundle_size")
        patched_cat = Path(result["staged"]).read_bytes()
        off = result["entries"][0]["offset"]
        self.assertEqual(struct.unpack_from("<I", patched_cat, off)[0], new_size)
        self.assertEqual(struct.unpack_from("<I", patched_cat, off - 4)[0], 0)

    def test_save_skin_placement_and_spine_preview(self) -> None:
        from core.portrait_frame import render_portrait_preview_with_frame

        archive = _find_sample_spine_zip("ines")
        if archive is None:
            self.skipTest("Sample all-in-one ZIP not present")

        info, _ = self.service.import_zip(archive, target_adapter_id="vanessa-default")
        initial = self.service.get_skin_placement(info.pack_id)
        self.assertTrue(initial["has_spine"])
        self.assertTrue(initial["has_portrait"])
        orig_x = initial["spine"]["root_x_offset"]
        orig_y = initial["spine"]["root_y_offset"]
        orig_s = initial["spine"]["scale_multiplier"]

        updated = self.service.save_skin_placement(
            info.pack_id,
            spine={
                "animation": "Idle",
                "pvp_animation": "Interact,Special",
                "root_x_offset": 42.5,
                "root_y_offset": 120.0,
                "scale_multiplier": 1.15,
            },
            portrait={
                "offset_x": 60.0,
                "offset_y": -40.0,
                "scale": 1.25,
            },
        )
        self.assertEqual(updated["spine"]["animation"], "Idle")
        self.assertEqual(updated["spine"]["pvp_animation"], "Interact,Special")
        self.assertEqual(updated["spine"]["root_x_offset"], 42.5)
        self.assertEqual(updated["spine"]["root_y_offset"], 120.0)
        self.assertEqual(updated["spine"]["scale_multiplier"], 1.15)
        # Default placement preserved for reset button
        self.assertEqual(updated["spine_default"]["root_x_offset"], orig_x)
        self.assertEqual(updated["spine_default"]["root_y_offset"], orig_y)
        self.assertEqual(updated["spine_default"]["scale_multiplier"], orig_s)
        self.assertEqual(updated["portrait"]["offset_x"], 60.0)
        self.assertEqual(updated["portrait"]["offset_y"], -40.0)
        self.assertEqual(updated["portrait"]["scale"], 1.25)

        # Verify updated placement + pvp_animation propagates into Spine request
        ws = StudioWorkspace.load(info.workspace_dir)
        req = ws._spine_request(ws.directory)
        self.assertIsNotNone(req)
        self.assertEqual(req["placement"]["animation"], "Idle")
        self.assertEqual(req["pvp_animation"], "Interact,Special")
        self.assertEqual(req["target"]["prefix"], "Skin_VAN_01a")
        self.assertEqual(req["placement"]["root_x_offset"], 42.5)
        self.assertEqual(req["placement"]["root_y_offset"], 120.0)
        self.assertEqual(req["placement"]["scale_multiplier"], 1.15)

        # Verify sync_spine_trigger_plugin installs DLL + cfg and cleans up when empty
        from core.bazaar_skin_manager import GameInstall, sync_spine_trigger_plugin

        fake_game_dir = Path(self._tmp.name) / "fake_game_trigger"
        fake_game_dir.mkdir(parents=True, exist_ok=True)
        fake_game = GameInstall(
            game_dir=fake_game_dir, manifest=None, build_id="26592248", complete=True
        )
        rec = sync_spine_trigger_plugin(fake_game, [req])
        self.assertIsNotNone(rec)
        dll_p = Path(rec["plugin"])
        cfg_p = Path(rec["config"])
        self.assertTrue(dll_p.is_file())
        self.assertTrue(cfg_p.is_file())
        self.assertIn("Skin_VAN_01a=Interact,Special", cfg_p.read_text(encoding="utf-8"))
        # Clearing rules removes DLL and cfg cleanly
        self.assertIsNone(sync_spine_trigger_plugin(fake_game, []))
        self.assertFalse(dll_p.is_file())
        self.assertFalse(cfg_p.is_file())

        # Verify pvp_player_only=True installs plugin + @pvp_player_only=1 + @orig_dir
        # even when no PvP intro animation or scene placement override is configured
        req_no_pvp = dict(req)
        req_no_pvp["pvp_animation"] = ""
        req_no_pvp.pop("scene_placements", None)
        rec_only = sync_spine_trigger_plugin(
            fake_game, [req_no_pvp], pvp_player_only=True
        )
        self.assertIsNotNone(rec_only)
        self.assertTrue(Path(rec_only["plugin"]).is_file())
        cfg_text = Path(rec_only["config"]).read_text(encoding="utf-8")
        self.assertIn("@pvp_player_only=1", cfg_text)
        self.assertIn("@orig_dir=", cfg_text)
        # Turning pvp_player_only & scene_auto_normalize back off with no rules removes plugin & cfg
        self.assertIsNone(
            sync_spine_trigger_plugin(
                fake_game,
                [req_no_pvp],
                pvp_player_only=False,
                scene_auto_normalize=False,
            )
        )
        self.assertFalse(Path(rec_only["plugin"]).is_file())
        self.assertFalse(Path(rec_only["config"]).is_file())

        # Verify Spine offline pose preview & portrait preview render cleanly
        ctx = self.service.prepare_spine_preview(info.pack_id)
        self.assertGreater(ctx["pose"].image.width, 100)
        self.assertGreater(ctx["pose"].image.height, 100)
        self.assertIn("idle", ctx["animations"])
        with Image.open(updated["portrait_path"]) as pim:
            prev = render_portrait_preview_with_frame(
                pim, offset_x=60.0, offset_y=-40.0, scale=1.25, preview_size=320
            )
            self.assertEqual(prev.size, (320, 320))

    def test_pvp_player_only_setting_persists(self) -> None:
        self.assertFalse(self.service.pvp_player_only)
        self.service.set_pvp_player_only(True)
        self.assertTrue(self.service.pvp_player_only)
        reloaded = LiteSkinService()
        self.assertTrue(reloaded.pvp_player_only)
        reloaded.set_pvp_player_only(False)
        self.assertFalse(LiteSkinService().pvp_player_only)

    def test_spine_runtime_and_live_gl_preview_on_mlynar(self) -> None:
        from core.spine_gl_renderer import SpineGLRenderer

        archive = _find_sample_spine_zip("mlynar")
        if archive is None:
            self.skipTest("Mlynar sample ZIP not present")

        info, _ = self.service.import_zip(archive, target_adapter_id="stelle-default")
        ctx = self.service.prepare_spine_preview(info.pack_id, render_static_pose=False)
        rt = ctx["runtime"]
        self.assertIn("Idle", rt.animation_names)
        # Idle hides off-screen setup slots (331+ null attachments & 279 alpha=0)
        fr0 = rt.evaluate_frame("Idle", 0.0, loop=True)
        fr1 = rt.evaluate_frame("Idle", 1.5, loop=True)
        self.assertGreater(len(fr0.draw_items), 100)
        self.assertLess(len(fr0.draw_items), 450)
        self.assertGreater(len(fr1.draw_items), 100)

        glr = SpineGLRenderer(rt, preloaded_pages=ctx.get("page_images"))
        try:
            img = glr.render_viewport(
                fr0,
                320,
                180,
                root_screen_x=160.0,
                root_screen_y=150.0,
                pixels_per_spine_unit=0.1,
            )
            self.assertEqual(img.size, (320, 180))
        finally:
            glr.close()

    def test_skin_voice_library_discovery_customization_and_retarget(self) -> None:
        # Build a skin pack ZIP carrying default routed voices + extra unmapped voices
        # (including a 44100 Hz stereo WAV) + voice-library.json metadata
        catalog = json.loads(audio_route_catalog_path().read_text(encoding="utf-8"))
        van_entry = next(
            h for h in catalog["heroes"] if str(h.get("hero")).casefold() == "vanessa"
        )
        idle_route = next(r for r in van_entry["routes"] if r["logical_slot"] == "Idle.default")

        wav_mono = _make_dummy_wav_bytes()
        wav_mono_sha = _sha256_bytes(wav_mono)

        # Create a 44100 Hz stereo 16-bit PCM WAV to test auto-normalization
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            stereo_path = Path(tf.name)
        try:
            with wave.open(str(stereo_path), "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(44100)
                wf.writeframes(b"\x10\x00\x20\x00" * 4410)
            wav_stereo = stereo_path.read_bytes()
        finally:
            stereo_path.unlink(missing_ok=True)

        png_bytes = _make_dummy_png_bytes((256, 256))
        audio_manifest = {
            "schema_version": 1,
            "enabled": True,
            "target": {"game": "The Bazaar", "hero": "Vanessa", "steam_build": "25135007"},
            "fallback": "original",
            "audio_format": catalog["audio_format"],
            "playback": catalog["playback"],
            "routes": [
                {
                    "logical_slot": idle_route["logical_slot"],
                    "category": idle_route["category"],
                    "event_guid": idle_route["event_guid"],
                    "event_path": idle_route["event_path"],
                    "selectors": idle_route.get("selectors") or [],
                    "variants": [
                        {
                            "file": "audio/Idle.default-01.wav",
                            "sha256": wav_mono_sha,
                            "weight": 1,
                        }
                    ],
                }
            ],
        }
        am_bytes = json.dumps(audio_manifest, indent=2).encode("utf-8")
        van_adapter = json.loads(
            (adapters_dir() / "vanessa-default.json").read_text(encoding="utf-8")
        )
        portrait_slot = dict(
            next(
                s for s in van_adapter["visual_replacements"] if s["slot"] == "portrait_small"
            )
        )
        portrait_slot["file"] = "assets/portrait_small.png"
        mod_json = {
            "schema_version": 1,
            "id": "test.vanessa.fullvoices",
            "name": "Vanessa Full Voice Library",
            "version": "1.0.0",
            "enabled": True,
            "target": dict(van_adapter["target"]),
            "adapter": {
                "id": van_adapter["id"],
                "version": van_adapter["adapter_version"],
            },
            "visual_replacements": [portrait_slot],
            "audio_manifest": "audio-manifest.json",
        }
        asset_index = {
            "schema_version": 1,
            "files": {
                "assets/portrait_small.png": {
                    "sha256": _sha256_bytes(png_bytes),
                    "bytes": len(png_bytes),
                },
                "audio-manifest.json": {
                    "sha256": _sha256_bytes(am_bytes),
                    "bytes": len(am_bytes),
                },
                "audio/Idle.default-01.wav": {
                    "sha256": wav_mono_sha,
                    "bytes": len(wav_mono),
                },
            },
        }
        voice_lib_meta = {
            "voices": [
                {
                    "file": "voices/CN_001_assistant.wav",
                    "title": "任命助理",
                    "text": "博士，今天的工作安排好了吗？",
                },
                {
                    "file": "voices/CN_002_stereo.wav",
                    "title": "作战中 1（立体声）",
                    "text": "交给我吧。",
                },
            ]
        }

        zip_path = Path(self._tmp.name) / "full_voice_pack.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("mod.json", json.dumps(mod_json, indent=2))
            zf.writestr("asset-index.json", json.dumps(asset_index, indent=2))
            zf.writestr("assets/portrait_small.png", png_bytes)
            zf.writestr("audio-manifest.json", am_bytes)
            zf.writestr("audio/Idle.default-01.wav", wav_mono)
            zf.writestr("voices/CN_001_assistant.wav", wav_mono)
            zf.writestr("voices/CN_002_stereo.wav", wav_stereo)
            zf.writestr("voice-library.json", json.dumps(voice_lib_meta, ensure_ascii=False, indent=2))

        info, _ = self.service.import_zip(zip_path, target_adapter_id="mak-default")
        self.assertEqual(info.voice_file_count, 3)
        self.assertEqual(info.audio_route_count, 1)

        vdata = self.service.get_skin_voices(info.pack_id)
        self.assertEqual(len(vdata["voices"]), 3)
        self.assertGreaterEqual(len(vdata["slots"]), 19)
        by_file = {v.file: v for v in vdata["voices"]}
        self.assertEqual(by_file["voices/CN_001_assistant.wav"].title, "任命助理")
        self.assertEqual(by_file["voices/CN_002_stereo.wav"].title, "作战中 1（立体声）")

        # Customize: clear Idle.default, bind 2 voices (including 44.1kHz stereo) to PvP_Intro.Left
        updated = self.service.save_skin_voices(
            info.pack_id,
            {
                "Idle.default": [],
                "PvP_Intro.Left": [
                    "voices/CN_001_assistant.wav",
                    "voices/CN_002_stereo.wav",
                ],
            },
        )
        slots_by_id = {s["logical_slot"]: s for s in updated["slots"]}
        self.assertEqual(slots_by_id["Idle.default"]["assigned_files"], [])
        self.assertEqual(
            slots_by_id["Idle.default"]["default_files"], ["audio/Idle.default-01.wav"]
        )
        self.assertEqual(
            slots_by_id["PvP_Intro.Left"]["assigned_files"],
            ["voices/CN_001_assistant.wav", "voices/CN_002_stereo.wav"],
        )

        # Verify built pack passes strict validation and normalized WAV is 22050Hz mono 16-bit
        ws = StudioWorkspace.load(info.workspace_dir)
        self.assertEqual(validate_pack(ws.directory), [])
        manifest = ws.audio_manifest()
        pvp_route = next(r for r in manifest["routes"] if r["logical_slot"] == "PvP_Intro.Left")
        self.assertEqual(len(pvp_route["variants"]), 2)
        norm_rel = pvp_route["variants"][1]["file"]
        with wave.open(str(ws.directory / norm_rel), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 22050)

        # Verify cross-hero retargeting to Mak preserves custom PvP_Intro.Left bindings
        mak_adapter = self.service._registry.find_by_id("mak-default")
        remapped = _retarget_audio_manifest_payload(manifest, mak_adapter.payload["target"])
        self.assertEqual(remapped["target"]["hero"], "Mak")
        mak_pvp = next(r for r in remapped["routes"] if r["logical_slot"] == "PvP_Intro.Left")
        self.assertEqual(len(mak_pvp["variants"]), 2)
        self.assertIn("Mak", mak_pvp["event_path"])

    def test_deploy_packs_single_and_multi_selection(self) -> None:
        from unittest.mock import patch
        from core.bazaar_skin_manager import GameInstall
        import core.lite_service as ls

        ines = _find_sample_spine_zip("ines")
        mlynar = _find_sample_spine_zip("mlynar")
        if ines is None or mlynar is None or ines == mlynar:
            self.skipTest("Two distinct sample ZIPs not present")

        p1, _ = self.service.import_zip(ines, target_adapter_id="vanessa-default")
        p2, _ = self.service.import_zip(mlynar, target_adapter_id="mak-default")

        fake_game = GameInstall(
            game_dir=Path(self._tmp.name) / "fake_game",
            manifest=None,
            build_id="26592248",
            complete=True,
        )
        captured_calls: list[list[str]] = []

        def _fake_deploy_assignments(
            assignments, game_dir=None, *, pvp_player_only=False, scene_auto_normalize=True, **_kwargs
        ):
            captured_calls.append([str(ws.state["pack"]["id"]) for ws, _ in assignments])
            return {
                "bepinex": {"installed_by_manager": False, "version": "5.4.23.5"},
                "packs": [
                    {
                        "id": ws.state["pack"]["id"],
                        "source_pack": ws.state["pack"],
                        "target": target,
                    }
                    for ws, target in assignments
                ],
                "deployment_warnings": [],
            }

        with (
            patch.object(ls, "is_game_running", return_value=False),
            patch.object(self.service, "resolve_game", return_value=fake_game),
            patch.object(
                ls.StudioWorkspace, "deploy_assignments", side_effect=_fake_deploy_assignments
            ),
        ):
            # Single pack install only deploys p2
            res_single = self.service.deploy_packs([p2.pack_id])
            self.assertEqual(len(res_single.deployed_packs), 1)
            self.assertEqual(captured_calls[-1], [p2.pack_id])

            # Multi-pack install deploys both p1 and p2 together
            res_multi = self.service.deploy_packs([p1.pack_id, p2.pack_id])
            self.assertEqual(len(res_multi.deployed_packs), 2)
            self.assertEqual(captured_calls[-1], [p1.pack_id, p2.pack_id])

            # Empty list raises clear error
            with self.assertRaises(RuntimeError):
                self.service.deploy_packs([])

            # Unassigned pack raises clear error
            self.service.assign_pack(p2.pack_id, None)
            with self.assertRaises(RuntimeError):
                self.service.deploy_packs([p2.pack_id])

    def test_reimport_preserves_custom_placement_and_voices(self) -> None:
        archive = _find_sample_spine_zip("ines")
        if archive is None:
            self.skipTest("Sample all-in-one ZIP not present")

        self.assertIsNone(self.service.inspect_zip_existing_pack(archive))
        info, _ = self.service.import_zip(archive, target_adapter_id="vanessa-default")
        self.assertEqual(
            self.service.inspect_zip_existing_pack(archive),
            (info.pack_id, info.name),
        )

        # Customize Spine placement, portrait transform, and voice slot
        self.service.save_skin_placement(
            info.pack_id,
            spine={
                "animation": "Idle",
                "pvp_animation": "Interact,Special",
                "root_x_offset": 42.5,
                "root_y_offset": -18.0,
                "scale_multiplier": 1.15,
            },
            portrait={"offset_x": 30.0, "offset_y": -15.0, "scale": 1.25},
        )
        vdata = self.service.get_skin_voices(info.pack_id)
        custom_voice = vdata["voices"][0].file if vdata["voices"] else None
        if custom_voice:
            self.service.save_skin_voices(info.pack_id, {"PvP_Intro.Right": [custom_voice]})

        # Confirm settings_dirty was marked True
        listed = next(p for p in self.service.list_packs() if p.pack_id == info.pack_id)
        self.assertTrue(listed.settings_dirty)

        # Re-import same ZIP with preserve_user_settings=True
        reimported, _ = self.service.import_zip(
            archive, auto_assign=False, preserve_user_settings=True
        )
        self.assertEqual(reimported.pack_id, info.pack_id)
        placement = self.service.get_skin_placement(info.pack_id)
        self.assertEqual(placement["spine"]["root_x_offset"], 42.5)
        self.assertEqual(placement["spine"]["root_y_offset"], -18.0)
        self.assertEqual(placement["spine"]["scale_multiplier"], 1.15)
        self.assertEqual(placement["spine"]["pvp_animation"], "Interact,Special")
        self.assertEqual(placement["portrait"]["offset_x"], 30.0)
        self.assertEqual(placement["portrait"]["offset_y"], -15.0)
        self.assertEqual(placement["portrait"]["scale"], 1.25)
        if custom_voice:
            v_after = self.service.get_skin_voices(info.pack_id)
            pvp_r = next(s for s in v_after["slots"] if s["logical_slot"] == "PvP_Intro.Right")
            self.assertEqual(pvp_r["assigned_files"], [custom_voice])

    def test_logging_and_warning_translation(self) -> None:
        from core.app_logging import get_logger, translate_runtime_warning
        from core.paths import app_log_path

        logger = get_logger()
        marker = "unit-test-log-marker-2026"
        logger.info(marker)
        for h in logger.handlers:
            h.flush()
        log_file = app_log_path()
        self.assertTrue(log_file.is_file())
        self.assertIn(marker, log_file.read_text(encoding="utf-8"))

        en_warn = "Spine compatibility mode: Skin_VAN_01a bundle hash changed after a game update"
        zh_warn = translate_runtime_warning(en_warn)
        self.assertIn("兼容模式", zh_warn)
        bep_warn = "The selected game has a partial BepInEx installation or conflicting loader files. Conflicts: doorstop_config.ini"
        self.assertIn("BepInEx", translate_runtime_warning(bep_warn))
        self.assertIn("doorstop_config.ini", translate_runtime_warning(bep_warn))
        self.assertEqual(translate_runtime_warning("一名角色只能安装一个皮肤"), "一名角色只能安装一个皮肤")

    def test_audio_manifest_steam_build_normalized_for_runtime_dll(self) -> None:
        from unittest.mock import patch
        import core.mod_studio_core as msc

        archive = _find_sample_spine_zip("ines")
        if archive is None:
            self.skipTest("Sample all-in-one ZIP not present")

        info, _ = self.service.import_zip(archive, target_adapter_id="vanessa-default")
        ws = StudioWorkspace.load(info.workspace_dir)
        # Verify save_skin_voices writes runtime-accepted steam_build
        vdata = self.service.get_skin_voices(info.pack_id)
        if vdata["voices"]:
            self.service.save_skin_voices(info.pack_id, {"Idle.default": [vdata["voices"][0].file]})
            saved_manifest = StudioWorkspace.load(info.workspace_dir).audio_manifest()
            self.assertIn(saved_manifest["target"]["steam_build"], ("24001960", "24570932"))

        # Force workspace audio-manifest back to unsupported 25135007 and verify deploy_assignments normalizes it
        ws = StudioWorkspace.load(info.workspace_dir)
        raw_audio = ws.audio_manifest()
        self.assertIsNotNone(raw_audio)
        raw_audio["target"]["steam_build"] = "25135007"
        ws.audio_manifest_path().write_text(
            json.dumps(raw_audio, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        captured_builds: list[str] = []

        def _fake_deploy_many(
            workspaces, game_dir=None, *, pvp_player_only=False, scene_auto_normalize=True, **_kwargs
        ):
            for mat_ws in workspaces:
                mat_ws.build_pack()
                self.assertEqual(validate_pack(mat_ws.directory), [])
                am = mat_ws.audio_manifest()
                captured_builds.append(str(am["target"]["steam_build"]))
            return {"packs": [], "bepinex": {}, "deployment_warnings": []}

        vanessa_target = self.service._registry.find_by_id("vanessa-default").payload["target"]
        mak_target = self.service._registry.find_by_id("mak-default").payload["target"]
        with patch.object(msc.StudioWorkspace, "deploy_many", side_effect=_fake_deploy_many):
            # Same-hero deploy (Vanessa -> Vanessa)
            msc.StudioWorkspace.deploy_assignments([(ws, vanessa_target)])
            # Cross-hero deploy (Vanessa -> Mak)
            msc.StudioWorkspace.deploy_assignments([(ws, mak_target)])

        self.assertEqual(len(captured_builds), 2)
        for b in captured_builds:
            self.assertIn(b, ("24001960", "24570932"))

    def test_updater_version_parsing_sha256_and_download(self) -> None:
        import io
        from unittest.mock import patch
        from core import updater as upd

        self.assertEqual(upd.parse_version("v2.1.0"), (2, 1, 0))
        self.assertTrue(upd.is_version_newer("2.1.1", "2.1.0"))
        self.assertTrue(upd.is_version_newer("v2.10.0", "2.2.9"))
        self.assertFalse(upd.is_version_newer("2.1.0", "2.1.0"))
        self.assertFalse(upd.is_version_newer("2.0.9", "2.1.0"))

        fake_exe_bytes = b"MZ" + (b"\x00" * (upd._MIN_VALID_EXE_BYTES + 1024))
        good_sha = _sha256_bytes(fake_exe_bytes)
        payload = {
            "tag_name": "v9.9.9",
            "name": "大巴扎Mod皮肤管理器 v9.9.9",
            "html_url": "https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases/tag/v9.9.9",
            "body": f"## 更新内容\n- SHA-256：`{good_sha}`\n",
            "assets": [
                {
                    "name": "notes.txt",
                    "size": 120,
                    "browser_download_url": "https://example.invalid/notes.txt",
                },
                {
                    "name": "BazaarSkinManagerLite-v9.9.9.exe",
                    "size": len(fake_exe_bytes),
                    "browser_download_url": "https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases/download/v9.9.9/BazaarSkinManagerLite-v9.9.9.exe",
                },
            ],
        }
        info = upd.parse_release_payload(payload, current_version="2.1.0")
        self.assertTrue(info.is_newer)
        self.assertEqual(info.asset_name, "BazaarSkinManagerLite-v9.9.9.exe")
        self.assertEqual(info.expected_sha256, good_sha)

        class _FakeResp(io.BytesIO):
            def __init__(self, raw: bytes) -> None:
                super().__init__(raw)
                self.headers = {"Content-Length": str(len(raw))}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        progress_ticks: list[tuple[int, int]] = []
        with patch.object(
            upd.urllib.request, "urlopen", return_value=_FakeResp(fake_exe_bytes)
        ):
            out = upd.download_release_exe(
                info, progress_cb=lambda d, t: progress_ticks.append((d, t))
            )
        self.assertTrue(out.is_file())
        self.assertEqual(out.name, "BazaarSkinManagerLite-v9.9.9.exe")
        self.assertEqual(out.stat().st_size, len(fake_exe_bytes))
        self.assertGreater(len(progress_ticks), 0)

        # Bad SHA-256 must reject and clean up partial file
        bad_info = upd.parse_release_payload(
            {**payload, "body": f"SHA-256: {'0' * 64}"},
            current_version="2.1.0",
        )
        with patch.object(
            upd.urllib.request, "urlopen", return_value=_FakeResp(fake_exe_bytes)
        ):
            with self.assertRaises(RuntimeError):
                upd.download_release_exe(bad_info)

        # Verify web-first HTML parsing (rate-limit-free expanded_assets & release page)
        sample_assets_html = (
            '<li><a href="/Kienan-Mengxi/bazaar-skin-manager-lite/releases/download/'
            'v9.9.9/BazaarSkinManagerLite-v9.9.9.exe">EXE</a><span>27.1 MB</span></li>'
        )
        aname, aurl, asize = upd.parse_expanded_assets_html(sample_assets_html)
        self.assertEqual(aname, "BazaarSkinManagerLite-v9.9.9.exe")
        self.assertTrue(aurl.startswith("https://github.com/"))
        self.assertGreater(asize, 25 * 1024 * 1024)

        sample_page_html = (
            '<html><body><div class="markdown-body my-3"><h2>v9.9.9</h2>'
            f'<ul><li>修复限流</li><li>SHA-256: <code>{good_sha}</code></li></ul>'
            '</div></body></html>'
        )
        notes = upd.parse_release_notes_html(sample_page_html)
        self.assertIn("修复限流", notes)
        self.assertEqual(upd.extract_sha256_from_notes(notes), good_sha)

        # End-to-end test of PowerShell self-replace helper: renames to BazaarSkinManagerLite-v<ver>.exe and removes old EXE
        if os.name == "nt":
            import time

            cn_dir = Path(self._tmp.name) / "皮肤管理器测试目录"
            cn_dir.mkdir(parents=True, exist_ok=True)
            old_exe = cn_dir / "大巴扎Mod皮肤管理器.exe"
            old_exe.write_bytes(b"OLD_EXE_CONTENT_V1")
            new_exe = upd.updates_dir() / "BazaarSkinManagerLite-v9.9.9.exe"
            new_exe.parent.mkdir(parents=True, exist_ok=True)
            new_exe.write_bytes(b"NEW_EXE_CONTENT_V2")
            expected_dst = cn_dir / "BazaarSkinManagerLite-v9.9.9.exe"

            script = upd.launch_self_replace_updater(
                new_exe,
                target_exe_override=old_exe,
                relaunch=False,
                wait_pids_override=[],
                new_version="9.9.9",
            )
            deadline = time.time() + 12.0
            while time.time() < deadline:
                try:
                    if (
                        expected_dst.is_file()
                        and expected_dst.read_bytes() == b"NEW_EXE_CONTENT_V2"
                        and not old_exe.exists()
                        and not script.exists()
                    ):
                        break
                except OSError:
                    pass
                time.sleep(0.2)
            self.assertTrue(expected_dst.is_file())
            self.assertEqual(expected_dst.read_bytes(), b"NEW_EXE_CONTENT_V2")
            self.assertFalse(old_exe.exists())
            self.assertFalse(new_exe.exists())
            self.assertFalse(script.exists())
            # Verify PowerShell self-updater wrote post_update_notice.json and one-shot consumption works
            self.assertTrue(upd.post_update_notice_path().is_file())
            ps_notice = upd.consume_post_update_notice(current_version="9.9.9")
            self.assertIsNotNone(ps_notice)
            assert ps_notice is not None
            self.assertEqual(ps_notice.source, "marker")
            self.assertEqual(ps_notice.to_version, "9.9.9")
            self.assertEqual(ps_notice.from_version, upd.APP_VERSION)
            self.assertIsNone(upd.consume_post_update_notice(current_version="9.9.9"))

        # Verify _clean_env_for_relaunch strips stale PYFMODEX_DLL_PATH and _MEI* vars
        with patch.dict(
            os.environ,
            {"PYFMODEX_DLL_PATH": r"C:\Temp\_MEI99999\fmod_toolkit\libfmod\Windows\x64\fmod.dll"},
            clear=False,
        ):
            cleaned_env = upd._clean_env_for_relaunch()
            self.assertNotIn("PYFMODEX_DLL_PATH", cleaned_env)
            from core import spine_manager_core as smc

            smc._unitypy("6000.3.11f1")
            self.assertNotIn("_MEI99999", os.environ.get("PYFMODEX_DLL_PATH", ""))

    def test_cleanup_redundant_installers_safety_and_thoroughness(self) -> None:
        from core import updater as upd

        # Populate data/updates/ with stale files + log
        udir = upd.updates_dir()
        udir.mkdir(parents=True, exist_ok=True)
        stale_exe = udir / "BazaarSkinManagerLite-2.1.2.exe"
        stale_part = udir / "BazaarSkinManagerLite-2.1.3.exe.part"
        stale_ps1 = udir / "apply_update.ps1"
        keep_log = udir / "last_update.log"
        stale_exe.write_bytes(b"A" * 2048)
        stale_part.write_bytes(b"B" * 1024)
        stale_ps1.write_text("# old script", encoding="utf-8")
        keep_log.write_text("log line", encoding="utf-8")

        # Populate simulated app_dir with mix of old, current, newer, and unrelated EXEs
        sim_app_dir = Path(self._tmp.name) / "sim_app"
        sim_app_dir.mkdir(parents=True, exist_ok=True)
        running_exe = sim_app_dir / "大巴扎Mod皮肤管理器.exe"
        old_ver_exe = sim_app_dir / "BazaarSkinManagerLite-v2.1.1.exe"
        same_ver_dup = sim_app_dir / "BazaarSkinManagerLite-2.1.4.exe"
        newer_ver_exe = sim_app_dir / "BazaarSkinManagerLite-v2.2.0.exe"
        unrelated_exe = sim_app_dir / "OtherTool.exe"
        for f in (running_exe, old_ver_exe, same_ver_dup, newer_ver_exe, unrelated_exe):
            f.write_bytes(b"X" * 1024)

        report = upd.cleanup_redundant_installers(
            current_version="2.1.4",
            scan_app_dir=True,
            current_exe_override=running_exe,
            app_dir_override=sim_app_dir,
        )
        removed_names = {p.name for p in report.removed_files}
        self.assertIn("BazaarSkinManagerLite-2.1.2.exe", removed_names)
        self.assertIn("BazaarSkinManagerLite-2.1.3.exe.part", removed_names)
        self.assertIn("apply_update.ps1", removed_names)
        self.assertIn("BazaarSkinManagerLite-v2.1.1.exe", removed_names)
        self.assertIn("BazaarSkinManagerLite-2.1.4.exe", removed_names)
        self.assertGreater(report.freed_bytes, 0)

        # Verify safety guards kept all protected files intact
        self.assertTrue(keep_log.is_file())
        self.assertTrue(running_exe.is_file())
        self.assertTrue(newer_ver_exe.is_file())
        self.assertTrue(unrelated_exe.is_file())

        # Also verify when running directly from a versioned EXE, it cleans legacy Chinese EXE and never deletes itself
        self_ver_exe = sim_app_dir / "BazaarSkinManagerLite-v2.1.4.exe"
        self_ver_exe.write_bytes(b"SELF")
        report2 = upd.cleanup_redundant_installers(
            current_version="2.1.4",
            scan_app_dir=True,
            current_exe_override=self_ver_exe,
            app_dir_override=sim_app_dir,
        )
        self.assertEqual({p.name for p in report2.removed_files}, {"大巴扎Mod皮肤管理器.exe"})
        self.assertTrue(self_ver_exe.is_file())
        self.assertFalse(running_exe.exists())

    def test_ui_smoke_custom_target_dropdown(self) -> None:
        from unittest.mock import patch
        import app as lite_app
        from ui.card_render import short_hero_label, skin_card_title
        from ui.theme import truncate_display_text

        self.assertEqual(truncate_display_text("短名称", 10), "短名称")
        self.assertTrue(truncate_display_text("A" * 40, 20).endswith("…"))
        self.assertEqual(
            skin_card_title("Angelina the Mellow Wish - Elite 2（予愿安洁莉娜 - 精二动态）"),
            "予愿安洁莉娜 - 精二动态",
        )
        self.assertEqual(skin_card_title("Custom Skin"), "Custom Skin")
        self.assertEqual(short_hero_label("Vanessa-瓦内莎（海盗）"), "Vanessa · 瓦内莎")
        self.assertEqual(short_hero_label("The Dragons（Rin&Jin）-双龙"), "双龙 · The Dragons")

        window = lite_app.BazaarSkinLiteApp()
        try:
            window.withdraw()
            window.update_idletasks()
            self.assertEqual(len(window._hero_card_ui), 8)
            self.assertTrue(hasattr(window, "pvp_player_only_switch"))
            self.assertTrue(hasattr(window, "update_banner"))
            self.assertTrue(hasattr(window, "hero_panel"))
            self.assertTrue(hasattr(window, "skin_panel"))
            self.assertTrue(hasattr(window, "loading_overlay"))
            self.assertFalse(window.loading_overlay.is_visible)
            window.loading_overlay.show("正在导入皮肤包…", "测试字幕")
            self.assertTrue(window.loading_overlay.is_visible)
            window.loading_overlay.update_text("正在一键安装 1 套皮肤…", "测试安装")
            window.loading_overlay.hide()
            self.assertFalse(window.loading_overlay.is_visible)

            # Verify close is blocked when busy=True
            window.busy = True
            with patch.object(lite_app.messagebox, "showwarning") as mock_warn:
                self.assertFalse(window._on_close_requested())
                mock_warn.assert_called_once()
            window.busy = False

            self.assertFalse(window.pvp_player_only_var.get())
            window.pvp_player_only_var.set(True)
            window._on_pvp_player_only_toggled()
            self.assertTrue(window.service.pvp_player_only)
            self.assertIn("一键安装", window.status_label.cget("text"))
            window.pvp_player_only_var.set(False)
            window._on_pvp_player_only_toggled()
            self.assertFalse(window.service.pvp_player_only)

            archive1 = _find_sample_spine_zip("ines")
            archive2 = _find_sample_spine_zip("mlynar")
            if archive1 is not None:
                # Default import leaves pack unassigned in the right skin pool
                info1, _ = window.service.import_zip(archive1)
                self.assertIsNone(info1.assigned_adapter_id)
                info2 = None
                if archive2 is not None and archive2 != archive1:
                    info2, _ = window.service.import_zip(archive2)
                window.refresh_all()
                window.update_idletasks()
                self.assertIn(info1.pack_id, window._skin_tile_widgets)
                self.assertIsNone(window._hero_card_ui["mak-default"]["pack_id"])

                # Drag/drop skin 1 onto Mak hero slot -> binds on left AND stays visible in right library!
                window._assign_pack_to_hero(info1.pack_id, "mak-default", skip_replace_prompt=True)
                window.update_idletasks()
                self.assertIn(info1.pack_id, window._skin_tile_widgets)
                self.assertEqual(window._hero_card_ui["mak-default"]["pack_id"], info1.pack_id)
                self.assertEqual(window.hero_summary_label.cget("text"), "1 / 8")
                self.assertIn("1", window.btn_deploy.cget("text"))

                # Reuse skin 1 onto Vanessa default AND add custom native skin sub-slot on Mak!
                window._assign_pack_to_hero(info1.pack_id, "vanessa-default", skip_replace_prompt=True)
                window.service.add_custom_skin_slot("mak-skin_mak_02a")
                window._render_all_hero_slots()
                window.update_idletasks()
                self.assertEqual(window._hero_card_ui["mak-default"]["pack_id"], info1.pack_id)
                self.assertEqual(window._hero_card_ui["vanessa-default"]["pack_id"], info1.pack_id)
                # Sub-slots start collapsed by default (0 lazy sub-slot widgets until expanded)
                self.assertNotIn("mak-skin_mak_02a", window._hero_card_ui)
                self.assertTrue(bool(window._hero_card_ui["mak-default"]["sub_toggle_btn"].winfo_manager()))
                window._toggle_hero_sub_slots("mak-default")
                window.update_idletasks()
                self.assertIn("mak-skin_mak_02a", window._hero_card_ui)
                self.assertTrue(window._hero_card_ui["mak-skin_mak_02a"]["is_sub_slot"])
                self.assertIn("2", window.btn_deploy.cget("text"))

                # Verify context menu entries (equipped pack includes unassign, settings, export, delete)
                p1_cur = window._pack_by_id(info1.pack_id)
                self.assertIsNotNone(p1_cur)
                menu = window._build_skin_context_menu(p1_cur)
                labels = [
                    str(menu.entrycget(i, "label")).strip()
                    for i in range(menu.index("end") + 1)
                    if menu.type(i) == "command"
                ]
                menu.destroy()
                self.assertTrue(any("设置" in lb for lb in labels))
                self.assertTrue(any("导出" in lb for lb in labels))
                self.assertTrue(any("取消" in lb and "绑定" in lb for lb in labels))
                self.assertTrue(any("删除" in lb for lb in labels))

                # Bind skin 2 onto Mak custom sub-slot, then clean up extra slots
                if info2 is not None:
                    window._assign_pack_to_hero(info2.pack_id, "mak-skin_mak_02a", skip_replace_prompt=True)
                    window.update_idletasks()
                    self.assertEqual(window._hero_card_ui["mak-skin_mak_02a"]["pack_id"], info2.pack_id)
                    self.assertIn(info1.pack_id, window._skin_tile_widgets)
                    self.assertIn(info2.pack_id, window._skin_tile_widgets)
                    self.assertIn("3", window.btn_deploy.cget("text"))

                    window._remove_custom_skin_slot("mak-skin_mak_02a")
                    window._unassign_slot("vanessa-default")
                    window.update_idletasks()
                    self.assertNotIn("mak-skin_mak_02a", window._hero_card_ui)
                    self.assertIsNone(window._hero_card_ui["vanessa-default"]["pack_id"])
                    self.assertEqual(window._hero_card_ui["mak-default"]["pack_id"], info1.pack_id)

                # Smoke test NativeSkinPickerDialog continuous multi-add mode
                from ui.native_skin_picker import NativeSkinPickerDialog
                added_in_picker = []
                picker = NativeSkinPickerDialog(
                    window,
                    window.service,
                    hero="Vanessa",
                    hero_display="Vanessa-瓦内莎（海盗）",
                    multi_add=True,
                    on_add=lambda entry: (added_in_picker.append(entry.adapter_id) or True),
                )
                picker.update_idletasks()
                self.assertGreater(len(picker.scroll.winfo_children()), 0)
                picker._on_close()

                # Smoke test unified SkinSettingsDialog (立绘调整 + 语音调整 + 微调 + 数值输入 + 防误关)
                saved_flag = []
                p1_now = window._pack_by_id(info1.pack_id)
                self.assertIsNotNone(p1_now)
                placement = window.service.get_skin_placement(p1_now.pack_id)
                vdata = window.service.get_skin_voices(p1_now.pack_id)
                dlg = lite_app.SkinSettingsDialog(
                    window,
                    window.service,
                    p1_now,
                    placement,
                    vdata,
                    on_saved=lambda: saved_flag.append(True),
                )
                dlg.withdraw()
                dlg.update_idletasks()
                self.assertFalse(dlg.has_unsaved_changes())
                dlg._rebuild_pvp_choices(["Idle", "Interact", "Special", "idle"])
                dlg._on_slider_x(30.0)
                dlg._on_slider_y(-20.0)
                dlg.nudge_active(5.0, 0.0)  # -> x = 35.0
                self.assertEqual(dlg.spine_x, 35.0)
                dlg.val_scale_var.set("1.10")
                dlg._commit_numeric_entry("scale")
                self.assertEqual(dlg.spine_scale, 1.1)
                self.assertTrue(dlg.has_unsaved_changes())
                dlg._on_pvp_anim_changed("随机 (Interact / Special)")
                dlg._on_scene_changed("对战开始(PvP)")
                dlg._on_slider_y(-65.0)
                dlg._on_slider_scale(0.9)
                dlg._on_scene_changed("主界面")
                dlg._on_slider_x(18.0)
                dlg._on_scene_changed("全局基准")
                dlg._switch_tab(lite_app.SkinSettingsDialog.TAB_PORTRAIT)
                dlg._on_slider_x(25.0)
                dlg._on_slider_scale(1.2)
                first_voice = None
                if vdata["voices"]:
                    dlg._switch_section(lite_app.SkinSettingsDialog.SECTION_VOICE)
                    dlg._select_slot("PvP_Intro.Right")
                    first_voice = vdata["voices"][0].file
                    dlg._on_voice_toggled(first_voice, True)
                dlg._save_and_close()
                self.assertEqual(saved_flag, [True])
                reloaded = window.service.get_skin_placement(p1_now.pack_id)
                self.assertEqual(reloaded["spine"]["root_x_offset"], 35.0)
                self.assertEqual(reloaded["spine"]["root_y_offset"], -20.0)
                self.assertEqual(reloaded["spine"]["scale_multiplier"], 1.1)
                self.assertEqual(reloaded["spine"]["pvp_animation"], "Interact,Special")
                self.assertEqual(reloaded["scene_placements"]["MainMenu"]["offset_x"], 18.0)
                self.assertEqual(reloaded["scene_placements"]["PvpScreen"]["offset_y"], -65.0)
                self.assertEqual(reloaded["scene_placements"]["PvpScreen"]["scale_multiplier"], 0.9)
                self.assertEqual(reloaded["portrait"]["offset_x"], 25.0)
                self.assertEqual(reloaded["portrait"]["scale"], 1.2)
                if first_voice is not None:
                    v_reloaded = window.service.get_skin_voices(p1_now.pack_id)
                    pvp_r = next(
                        s for s in v_reloaded["slots"] if s["logical_slot"] == "PvP_Intro.Right"
                    )
                    self.assertIn(first_voice, pvp_r["assigned_files"])
        finally:
            window.destroy()

    def test_universal_placement_across_heroes_and_export_pack_zip(self) -> None:
        mlynar_zip = _find_sample_spine_zip("mlynar")
        if mlynar_zip is None:
            self.skipTest("No sample Mlynar ZIP available")
        svc = self.service
        pack, _ = svc.import_zip(mlynar_zip, target_adapter_id="stelle-default")

        # Tune once -> applies universally across all 8 heroes
        svc.save_skin_placement(
            pack.pack_id,
            spine={
                "animation": "idle",
                "pvp_animation": "Interact,Special",
                "root_x_offset": -63.8,
                "root_y_offset": -260.9,
                "scale_multiplier": 0.95,
            },
        )
        # Verify mod.json stayed in sync with studio.json
        ws_mod = json.loads((pack.workspace_dir / "mod.json").read_text(encoding="utf-8"))
        self.assertEqual(ws_mod["animation"]["placement"]["scale_multiplier"], 0.95)

        # Switch to Dooley and then back to Stelle -> universal coordinates remain intact
        svc.assign_pack(pack.pack_id, "dooley-default", allow_replace=True)
        pl_dooley = svc.get_skin_placement(pack.pack_id)["spine"]
        self.assertEqual(pl_dooley["root_x_offset"], -63.8)
        self.assertEqual(pl_dooley["root_y_offset"], -260.9)
        self.assertEqual(pl_dooley["scale_multiplier"], 0.95)

        svc.assign_pack(pack.pack_id, "stelle-default", allow_replace=True)
        pl_stelle = svc.get_skin_placement(pack.pack_id)["spine"]
        self.assertEqual(pl_stelle["scale_multiplier"], 0.95)

        # Export self-contained ZIP and clean-room re-import into a fresh data dir
        exported_zip = Path(self._tmp.name) / "exported_universal.zip"
        svc.export_pack_zip(pack.pack_id, exported_zip)
        self.assertTrue(exported_zip.is_file())

        with zipfile.ZipFile(exported_zip, "r") as zf:
            self.assertIsNone(zf.testzip())
            names = set(zf.namelist())
            self.assertIn("mod.json", names)
            self.assertIn("asset-index.json", names)
            self.assertIn("audio/voice-catalog.json", names)
            exp_mod = json.loads(zf.read("mod.json").decode("utf-8"))
            self.assertEqual(exp_mod["animation"]["placement"]["scale_multiplier"], 0.95)

        # Verify exported ZIP imports cleanly into a brand-new environment
        fresh_data = Path(self._tmp.name) / "fresh_export_verify"
        prev_env = os.environ.get("BAZAAR_SKIN_LITE_DATA_DIR")
        os.environ["BAZAAR_SKIN_LITE_DATA_DIR"] = str(fresh_data)
        try:
            fresh_svc = LiteSkinService()
            reimp, _ = fresh_svc.import_zip(exported_zip)
            self.assertEqual(validate_pack(reimp.workspace_dir), [])
            re_pl = fresh_svc.get_skin_placement(reimp.pack_id)["spine"]
            self.assertEqual(re_pl["root_x_offset"], -63.8)
            self.assertEqual(re_pl["root_y_offset"], -260.9)
            self.assertEqual(re_pl["scale_multiplier"], 0.95)
        finally:
            if prev_env is None:
                os.environ.pop("BAZAAR_SKIN_LITE_DATA_DIR", None)
            else:
                os.environ["BAZAAR_SKIN_LITE_DATA_DIR"] = prev_env

    def test_universal_preview_metrics_independent_of_hero(self) -> None:
        from core.bazaar_skin_manager import GameInstall
        from spine_manager_core import UNIVERSAL_REFERENCE_HEIGHT, SpineTarget
        from spine_static_preview import calculate_preview_metrics, fallback_preview_metrics

        mlynar_zip = _find_sample_spine_zip("mlynar")
        if mlynar_zip is None:
            self.skipTest("No sample Mlynar ZIP available")
        svc = self.service
        pack, _ = svc.import_zip(mlynar_zip)
        ctx = svc.prepare_spine_preview(pack.pack_id, render_static_pose=False)
        self.assertFalse(ctx["has_assigned_hero"])
        self.assertIsNone(ctx["metrics_warning"])

        fake_game_dir = Path(self._tmp.name) / "fake_game"
        fake_game_dir.mkdir(exist_ok=True)
        fake_game = GameInstall(
            game_dir=fake_game_dir,
            manifest=fake_game_dir / "appmanifest.acf",
            build_id="test",
            complete=True,
        )
        t_dooley = SpineTarget(
            adapter_id="dooley-default",
            hero="Dooley",
            skin="Skin_DOO_01/A",
            prefix="Skin_DOO_01a",
            bundle_relative="missing_doo.bundle",
            unity_version="6000.3.11f1",
            supported_original_sha256=(),
            supported_builds=(),
        )
        t_karnok = SpineTarget(
            adapter_id="karnok-default",
            hero="Karnok",
            skin="Skin_KAR_01/A",
            prefix="Skin_KAR_01a",
            bundle_relative="missing_kar.bundle",
            unity_version="6000.3.11f1",
            supported_original_sha256=(),
            supported_builds=(),
        )
        m_doo = calculate_preview_metrics(fake_game, ctx["package"], t_dooley)
        m_kar = calculate_preview_metrics(fake_game, ctx["package"], t_karnok)
        m_fb = fallback_preview_metrics(ctx["package"])
        repl_h = float(json.loads(ctx["package"].json_path.read_text(encoding="utf-8-sig"))["skeleton"]["height"])
        expected_scale = 0.01 * UNIVERSAL_REFERENCE_HEIGHT / (repl_h / ctx["package"].atlas_scale)
        self.assertAlmostEqual(m_doo.skeleton_data_scale, expected_scale, places=6)
        self.assertAlmostEqual(m_kar.skeleton_data_scale, expected_scale, places=6)
        self.assertAlmostEqual(m_fb.skeleton_data_scale, expected_scale, places=6)

    def test_scene_placements_persist_export_and_hot_reload_cfg(self) -> None:
        from core.bazaar_skin_manager import (
            GameInstall,
            SPINE_TRIGGER_CONFIG_FILENAME,
            manager_root,
            sync_spine_trigger_plugin,
        )

        mlynar_zip = _find_sample_spine_zip("mlynar")
        if mlynar_zip is None:
            self.skipTest("No sample Mlynar ZIP available")
        svc = self.service
        pack, _ = svc.import_zip(mlynar_zip, target_adapter_id="dooley-default")

        # Save per-scene placements
        res = svc.save_skin_placement(
            pack.pack_id,
            scene_placements={
                "PvpScreen": {"offset_x": 12.5, "offset_y": -75.0, "scale_multiplier": 0.92},
                "EndOfDayScreen": {"offset_x": -10.0, "offset_y": 5.0, "scale_multiplier": 0.85},
                "EndOfGameScreen": {"offset_x": 0.0, "offset_y": 0.0, "scale_multiplier": 1.0},
            },
        )
        self.assertEqual(res["scene_placements"]["PvpScreen"]["offset_y"], -75.0)
        self.assertEqual(res["scene_placements"]["PvpScreen"]["scale_multiplier"], 0.92)
        self.assertEqual(res["scene_placements"]["EndOfDayScreen"]["scale_multiplier"], 0.85)
        self.assertEqual(res["scene_placements"]["EndOfGameScreen"]["scale_multiplier"], 1.0)

        # Verify workspace mod.json includes only non-identity scene_placements
        ws_mod = json.loads((pack.workspace_dir / "mod.json").read_text(encoding="utf-8"))
        self.assertIn("PvpScreen", ws_mod["animation"]["scene_placements"])
        self.assertIn("EndOfDayScreen", ws_mod["animation"]["scene_placements"])
        self.assertNotIn("EndOfGameScreen", ws_mod["animation"]["scene_placements"])

        # Verify sync_spine_trigger_plugin emits @scene_auto_normalize, @active_prefixes, @scene.*
        fake_game_dir = Path(self._tmp.name) / "fake_game_scene"
        fake_game_dir.mkdir(exist_ok=True)
        fake_game = GameInstall(
            game_dir=fake_game_dir,
            manifest=fake_game_dir / "appmanifest.acf",
            build_id="test",
            complete=True,
        )
        ws = StudioWorkspace.load(pack.workspace_dir)
        req = ws._spine_request(pack.workspace_dir)
        req["target"]["prefix"] = "Skin_DOO_01a"
        sync_res = sync_spine_trigger_plugin(
            fake_game,
            [req],
            pvp_player_only=True,
            scene_auto_normalize=True,
        )
        self.assertIsNotNone(sync_res)
        cfg_path = fake_game_dir / "BepInEx" / "config" / SPINE_TRIGGER_CONFIG_FILENAME
        cfg_text = cfg_path.read_text(encoding="utf-8")
        self.assertIn("@scene_auto_normalize=1", cfg_text)
        self.assertIn("@active_prefixes=Skin_DOO_01a", cfg_text)
        self.assertIn("@scene.Skin_DOO_01a.PvpScreen=12.5,-75.0,0.920", cfg_text)
        self.assertIn("@scene.Skin_DOO_01a.EndOfDayScreen=-10.0,5.0,0.850", cfg_text)

        # Simulate deployed install record -> live hot-reload without setting dirty!
        ws.state["lite_settings_dirty"] = False
        ws.save()
        rec_path = manager_root() / "install-manifest.json"
        rec_path.parent.mkdir(parents=True, exist_ok=True)
        rec_path.write_text(
            json.dumps(
                {
                    "game": {"game_dir": str(fake_game_dir), "complete": True},
                    "packs": [
                        {
                            "id": f"{pack.pack_id}.dooley",
                            "source_pack": {"id": pack.pack_id, "name": pack.name},
                            "target": {"hero": "Dooley", "skin": "Skin_DOO_01/A"},
                        }
                    ],
                    "spine_replacements": [
                        {
                            "target": {"adapter_id": "dooley-default", "prefix": "Skin_DOO_01a"},
                            "pvp_animation": "",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        live_res = svc.save_skin_placement(
            pack.pack_id,
            scene_placements={
                "MainMenu": {"offset_x": 25.0, "offset_y": -15.0, "scale_multiplier": 1.05},
                "PvpScreen": {"offset_x": 0.0, "offset_y": -90.0, "scale_multiplier": 0.88},
            },
        )
        self.assertTrue(live_res["live_synced"])
        self.assertFalse(live_res["requires_reinstall"])
        updated_cfg = cfg_path.read_text(encoding="utf-8")
        self.assertIn("@scene.Skin_DOO_01a.MainMenu=25.0,-15.0,1.050", updated_cfg)
        self.assertIn("@scene.Skin_DOO_01a.PvpScreen=0.0,-90.0,0.880", updated_cfg)
        self.assertNotIn("EndOfDayScreen", updated_cfg)
        reloaded_ws = StudioWorkspace.load(pack.workspace_dir)
        self.assertFalse(bool(reloaded_ws.state.get("lite_settings_dirty")))

        # Toggling scene_auto_normalize live-updates config too
        self.assertTrue(svc.set_scene_auto_normalize(False))
        self.assertIn("@scene_auto_normalize=0", cfg_path.read_text(encoding="utf-8"))

        # Export ZIP -> clean-room import preserves scene_placements
        exported_zip = Path(self._tmp.name) / "exported_scenes.zip"
        svc.export_pack_zip(pack.pack_id, exported_zip)
        fresh_data = Path(self._tmp.name) / "fresh_scene_verify"
        prev_env = os.environ.get("BAZAAR_SKIN_LITE_DATA_DIR")
        os.environ["BAZAAR_SKIN_LITE_DATA_DIR"] = str(fresh_data)
        try:
            fresh_svc = LiteSkinService()
            reimp, _ = fresh_svc.import_zip(exported_zip)
            self.assertEqual(validate_pack(reimp.workspace_dir), [])
            re_pl = fresh_svc.get_skin_placement(reimp.pack_id)
            self.assertEqual(re_pl["scene_placements"]["PvpScreen"]["offset_y"], -90.0)
            self.assertEqual(re_pl["scene_placements"]["PvpScreen"]["scale_multiplier"], 0.88)
        finally:
            if prev_env is None:
                os.environ.pop("BAZAAR_SKIN_LITE_DATA_DIR", None)
            else:
                os.environ["BAZAAR_SKIN_LITE_DATA_DIR"] = prev_env

    def test_spine_pma_normalization(self) -> None:
        from PIL import Image
        from core.spine_manager_core import _ensure_single_pma, _premultiply

        # 1. Straight-alpha texture -> premultiplied once
        straight = Image.new("RGBA", (64, 64), (240, 200, 160, 128))
        out_from_straight = _ensure_single_pma(straight, "page.png\nsize:64,64\n")
        r, g, b, a = out_from_straight.getpixel((10, 10))
        self.assertEqual(a, 128)
        self.assertAlmostEqual(r, round(240 * 128 / 255), delta=2)
        self.assertAlmostEqual(g, round(200 * 128 / 255), delta=2)

        # 2. Already single-PMA texture -> kept untouched (NO double-premultiply!)
        single_pma = _premultiply(straight)
        out_from_single = _ensure_single_pma(single_pma, "page.png\npma:true\n")
        self.assertEqual(out_from_single.getpixel((10, 10)), single_pma.getpixel((10, 10)))

        # 3. Corrupted double-PMA texture (a^2) -> repaired back to single-PMA (a^1)
        double_pma = _premultiply(single_pma)
        out_from_double = _ensure_single_pma(double_pma, "page.png\npma:true\n")
        r2, g2, b2, a2 = out_from_double.getpixel((10, 10))
        self.assertEqual(a2, 128)
        self.assertAlmostEqual(r2, single_pma.getpixel((10, 10))[0], delta=3)
        self.assertAlmostEqual(g2, single_pma.getpixel((10, 10))[1], delta=3)
        self.assertLessEqual(max(r2, g2, b2), a2)

    def test_spine_bundle_cache_roundtrip_and_invalidation(self) -> None:
        from core.spine_manager_core import (
            _compute_spine_bundle_cache_key,
            _store_cached_spine_bundle,
            _try_load_cached_spine_bundle,
        )

        normalized = {
            "adapter_id": "vanessa-default",
            "package": {
                "json_sha256": "a" * 64,
                "atlas_sha256": "b" * 64,
                "texture_sha256": "c" * 64,
            },
            "placement": {
                "animation": "Idle",
                "root_x_offset": 0.0,
                "root_y_offset": 300.0,
                "scale_multiplier": 1.0,
            },
        }
        key1 = _compute_spine_bundle_cache_key(
            source_sha256="1" * 64,
            bundle_name="skin_van_01_assets_all.bundle",
            contract_prefix="Skin_VAN_01a",
            unity_version="6000.3.11f1",
            normalized=normalized,
        )
        # Changing placement must invalidate the cache key
        normalized_moved = json.loads(json.dumps(normalized))
        normalized_moved["placement"]["root_x_offset"] = 12.5
        key2 = _compute_spine_bundle_cache_key(
            source_sha256="1" * 64,
            bundle_name="skin_van_01_assets_all.bundle",
            contract_prefix="Skin_VAN_01a",
            unity_version="6000.3.11f1",
            normalized=normalized_moved,
        )
        self.assertNotEqual(key1, key2)

        sample_bundle = Path(self._tmp.name) / "patched.bundle"
        sample_bytes = b"UnityFS-fake-cached-bundle-payload"
        sample_bundle.write_bytes(sample_bytes)
        expected_sha = _sha256_bytes(sample_bytes)

        _store_cached_spine_bundle(
            key1,
            "Skin_VAN_01a",
            sample_bundle,
            {
                "source_crc32": 0x11223344,
                "output_crc32": 0x55667788,
                "output_sha256": expected_sha,
                "automatic_scale": 0.85,
                "final_scale": 0.85,
            },
        )

        # Without _orig_spine export present when orig_export_dir is required -> cache miss
        orig_dir = Path(self._tmp.name) / "orig_spine"
        out_bundle = Path(self._tmp.name) / "reused.bundle"
        self.assertIsNone(_try_load_cached_spine_bundle(key1, out_bundle, orig_dir))

        # Once real _orig_spine export files exist -> store with orig_export_dir
        orig_sub = orig_dir / "Skin_VAN_01a"
        orig_sub.mkdir(parents=True, exist_ok=True)
        (orig_sub / "orig.skel").write_bytes(b"skel")
        (orig_sub / "orig.atlas").write_text("atlas", encoding="utf-8")
        (orig_sub / "orig.png").write_bytes(b"png")
        (orig_sub / "meta.json").write_text('{"prefix":"Skin_VAN_01a","scale":0.01}\n', encoding="utf-8")

        _store_cached_spine_bundle(
            key1,
            "Skin_VAN_01a",
            sample_bundle,
            {
                "source_crc32": 0x11223344,
                "output_crc32": 0x55667788,
                "output_sha256": expected_sha,
                "automatic_scale": 0.85,
                "final_scale": 0.85,
            },
            source_sha256="1" * 64,
            orig_export_dir=orig_dir,
        )

        # Simulate uninstall() wiping mods/_orig_spine before reinstall:
        # cache hit MUST still succeed by restoring orig.* from persistent orig cache!
        import shutil
        shutil.rmtree(orig_dir)
        self.assertFalse(orig_dir.exists())

        hit = _try_load_cached_spine_bundle(
            key1,
            out_bundle,
            orig_dir,
            source_sha256="1" * 64,
        )
        self.assertIsNotNone(hit)
        prefix, res = hit
        self.assertEqual(prefix, "Skin_VAN_01a")
        self.assertTrue(res["cache_hit"])
        self.assertEqual(res["output_crc32"], 0x55667788)
        self.assertEqual(out_bundle.read_bytes(), sample_bytes)
        self.assertTrue((orig_dir / "Skin_VAN_01a" / "orig.skel").is_file())

    def test_export_diagnostics_zip(self) -> None:
        from unittest.mock import patch
        from core.bazaar_skin_manager import GameInstall

        fake_game_dir = Path(self._tmp.name) / "fake_diag_game"
        (fake_game_dir / "BepInEx" / "config").mkdir(parents=True, exist_ok=True)
        plugin_dir = fake_game_dir / "BepInEx" / "plugins" / "BazaarSkinManagerRuntime"
        plugin_dir.mkdir(parents=True, exist_ok=True)
        (plugin_dir / "BazaarSkinManager.Runtime.dll").write_bytes(b"RT")
        (plugin_dir / "BazaarSpineTrigger.dll").write_bytes(b"TRG")
        (fake_game_dir / "winhttp.dll").write_bytes(b"WH")
        (fake_game_dir / "doorstop_config.ini").write_text("[General]\nenabled=true\n", encoding="utf-8")
        (fake_game_dir / "BepInEx" / "LogOutput.log").write_text("BepInEx test log\n", encoding="utf-8")
        (fake_game_dir / "BepInEx" / "config" / "bazaar-spine-triggers.cfg").write_text(
            "@pvp_player_only=1\n", encoding="utf-8"
        )
        fake_game = GameInstall(
            game_dir=fake_game_dir,
            manifest=None,
            build_id="26592248",
            complete=True,
        )
        dest_zip = Path(self._tmp.name) / "diag.zip"
        with patch.object(self.service, "resolve_game", return_value=fake_game):
            out = self.service.export_diagnostics_zip(dest_zip)
        self.assertEqual(out, dest_zip)
        self.assertTrue(dest_zip.is_file())
        with zipfile.ZipFile(dest_zip, "r") as zf:
            names = set(zf.namelist())
            self.assertIn("diagnostics-summary.json", names)
            self.assertIn("bepinex/LogOutput.log", names)
            self.assertIn("bepinex/bazaar-spine-triggers.cfg", names)
            summary = json.loads(zf.read("diagnostics-summary.json").decode("utf-8"))
            self.assertEqual(summary["game"]["build_id"], "26592248")
            self.assertTrue(summary["plugins"]["BazaarSkinManager.Runtime.dll"]["exists"])
            self.assertTrue(summary["plugins"]["BazaarSpineTrigger.dll"]["exists"])
            self.assertTrue(summary["plugins"]["winhttp.dll"]["exists"])
            self.assertTrue(summary["plugins"]["doorstop_config.ini"]["exists"])

    def test_save_portrait_background_and_generate_3d_portrait(self) -> None:
        from PIL import Image

        archive = _find_sample_spine_zip("ines")
        if archive is None:
            self.skipTest("Sample Spine ZIP not present")

        info, _ = self.service.import_zip(archive, target_adapter_id="vanessa-default")

        # 1. Custom portrait background replacement
        custom_bg = Path(self._tmp.name) / "custom_bg.png"
        Image.new("RGB", (600, 400), (40, 90, 160)).save(custom_bg, format="PNG")
        saved_bg = self.service.save_portrait_background(info.pack_id, custom_bg)
        self.assertTrue(saved_bg.is_file())
        with Image.open(saved_bg) as bg_im:
            self.assertEqual(bg_im.size, (1024, 1024))

        # 2. Built-in 1-click 3D animated portrait generator from Spine
        meta = self.service.generate_3d_animated_portrait(info.pack_id)
        self.assertGreaterEqual(meta["frames"], 16)
        self.assertEqual(meta["cell_size"], 256)
        pl = self.service.get_skin_placement(info.pack_id)
        self.assertIsNotNone(pl["portrait_animation"])
        self.assertTrue(pl["portrait_anim_path"] and Path(pl["portrait_anim_path"]).is_file())
        with Image.open(pl["portrait_anim_path"]) as sheet:
            self.assertLessEqual(sheet.width, 4096)
            self.assertLessEqual(sheet.height, 4096)
            self.assertEqual(sheet.width // meta["cols"], 256)
            self.assertEqual(sheet.height // meta["rows"], 256)
        self.assertEqual(validate_pack(info.workspace_dir), [])

    def test_skin_store_mirrors_sha256_and_import(self) -> None:
        from unittest.mock import patch
        from core import skin_store as store_mod
        from core.skin_store import (
            CHINA_MIRROR_PREFIXES,
            DEFAULT_CATALOG_CDN_URL,
            DEFAULT_CATALOG_RAW_URL,
            StoreSkinItem,
            build_candidate_download_urls,
            download_skin_zip,
            fetch_skin_catalog,
            parse_catalog_payload,
        )

        # 0. Catalog fetch tries real-time China raw mirrors BEFORE jsDelivr CDN fallback
        tried_urls: list[str] = []

        def _fake_urlopen(req, timeout=10.0):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            tried_urls.append(url)
            if url == DEFAULT_CATALOG_CDN_URL:
                class _Resp:
                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False

                    def read(self):
                        return json.dumps({"catalog_name": "ok", "packs": []}).encode("utf-8")

                return _Resp()
            raise OSError("simulated mirror miss")

        with patch.object(store_mod.urllib.request, "urlopen", side_effect=_fake_urlopen):
            fetch_skin_catalog(use_mirror=True)
        self.assertGreaterEqual(len(tried_urls), 3)
        self.assertIn(DEFAULT_CATALOG_RAW_URL, tried_urls[0])
        self.assertEqual(tried_urls[-1], DEFAULT_CATALOG_CDN_URL)

        # 1. Default setting: China mirror enabled and persists
        self.assertTrue(self.service.store_use_mirror)
        self.service.set_store_use_mirror(False)
        self.assertFalse(LiteSkinService().store_use_mirror)
        self.service.set_store_use_mirror(True)
        self.assertTrue(LiteSkinService().store_use_mirror)

        # 2. Candidate URL ordering: China mirrors first + direct fallback
        raw = "https://github.com/Kienan-Mengxi/bazaar-skin-packs/releases/download/skins-v1/arknights-vanessa_ines.zip"
        with_mirror = build_candidate_download_urls(raw, use_mirror=True)
        self.assertEqual(len(with_mirror), len(CHINA_MIRROR_PREFIXES) + 1)
        self.assertTrue(with_mirror[0].startswith(CHINA_MIRROR_PREFIXES[0]))
        self.assertEqual(with_mirror[-1], raw)
        self.assertEqual(build_candidate_download_urls(raw, use_mirror=False), [raw])

        # 3. Parse catalog payload
        cat = parse_catalog_payload(
            {
                "schema_version": 1,
                "catalog_name": "测试皮肤源",
                "repo": "Kienan-Mengxi/bazaar-skin-packs",
                "release_tag": "skins-v1",
                "packs": [
                    {
                        "pack_id": "test.store.pack",
                        "slug": "test_pack",
                        "name": "测试干员 · 皮肤",
                        "operator": "测试干员",
                        "skin_subtitle": "皮肤",
                        "download_url": raw,
                        "sha256": "a" * 64,
                        "size": 10240,
                        "tags": ["全动态", "3D动态头像"],
                    }
                ],
            }
        )
        self.assertEqual(len(cat.items), 1)
        self.assertEqual(cat.items[0].pack_id, "test.store.pack")

        # 4. SHA-256 mismatch is strictly rejected; valid SHA-256 downloads & imports cleanly
        archive = _find_sample_spine_zip("ines")
        if archive is None:
            self.skipTest("Sample Spine ZIP not present")
        zip_bytes = archive.read_bytes()
        good_sha = _sha256_bytes(zip_bytes)

        class _FakeResp:
            def __init__(self, data: bytes) -> None:
                self._data = data
                self._pos = 0
                self.headers = {"Content-Length": str(len(data))}

            def read(self, n: int = -1) -> bytes:
                if self._pos >= len(self._data):
                    return b""
                chunk = self._data[self._pos : (len(self._data) if n < 0 else self._pos + n)]
                self._pos += len(chunk)
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        bad_item = StoreSkinItem(
            pack_id="local.vanessa.ines.boc8.planb",
            slug="vanessa_ines",
            name="伊内丝 · 燃烧天穹下",
            operator="伊内丝",
            skin_subtitle="燃烧天穹下",
            display_name="Ines",
            series="明日方舟",
            version="2.5.1",
            asset_name="arknights-vanessa_ines.zip",
            download_url=raw,
            sha256="0" * 64,
            size=len(zip_bytes),
            thumb_url="",
            thumb_fallback_url="",
        )
        with patch("urllib.request.urlopen", side_effect=lambda *a, **k: _FakeResp(zip_bytes)):
            with self.assertRaises(RuntimeError):
                download_skin_zip(bad_item, Path(self._tmp.name) / "bad.zip", use_mirror=False)

        good_item = StoreSkinItem(**{**bad_item.__dict__, "sha256": good_sha})
        with patch("urllib.request.urlopen", side_effect=lambda *a, **k: _FakeResp(zip_bytes)):
            imported = self.service.download_and_import_store_skin(good_item, use_mirror=False)
        self.assertEqual(imported.pack_id, "local.vanessa.ines.boc8.planb")
        hashes = self.service.get_local_pack_hashes()
        self.assertEqual(hashes.get("local.vanessa.ines.boc8.planb"), good_sha)

    def test_single_instance_guard_blocks_duplicate_and_releases(self) -> None:
        from core.single_instance import SingleInstanceGuard

        state_file = Path(self._tmp.name) / ".test_instance.json"
        mutex_name = f"Local\\BazaarSkinManagerLite_Test_{os.getpid()}_{id(self)}"
        g1 = SingleInstanceGuard(mutex_name=mutex_name, state_file=state_file)
        g2 = SingleInstanceGuard(mutex_name=mutex_name, state_file=state_file)
        g3 = SingleInstanceGuard(mutex_name=mutex_name, state_file=state_file)
        try:
            self.assertTrue(g1.acquire())
            self.assertFalse(g2.acquire())
            g1.register_window(987654)
            self.assertTrue(state_file.is_file())
            saved = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["hwnd"], 987654)
            self.assertEqual(saved["pid"], os.getpid())

            g1.release()
            self.assertFalse(state_file.exists())
            self.assertTrue(g3.acquire())
        finally:
            g1.release()
            g2.release()
            g3.release()

    def test_startup_update_check_prompts_dialog_only_when_newer(self) -> None:
        import app as app_mod
        from core.updater import ReleaseUpdateInfo

        newer_info = ReleaseUpdateInfo(
            tag_name="v9.9.9",
            version="9.9.9",
            title="v9.9.9",
            body="测试更新日志",
            html_url="https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases/tag/v9.9.9",
            asset_name="BazaarSkinManagerLite-v9.9.9.exe",
            download_url="https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases/download/v9.9.9/BazaarSkinManagerLite-v9.9.9.exe",
            asset_size=28 * 1024 * 1024,
            expected_sha256=None,
            is_newer=True,
        )
        same_info = ReleaseUpdateInfo(**{**newer_info.__dict__, "tag_name": "v2.6.1", "version": "2.6.1", "is_newer": False})

        shown_calls: list[tuple[ReleaseUpdateInfo, bool]] = []

        class _DummyWidget:
            def __init__(self) -> None:
                self._packed = False
                self.cfg: dict = {}

            def configure(self, **kw) -> None:
                self.cfg.update(kw)

            def winfo_manager(self) -> str:
                return "pack" if self._packed else ""

            def pack(self, **kw) -> None:
                self._packed = True

        dummy = object.__new__(app_mod.BazaarSkinLiteApp)
        dummy.winfo_exists = lambda: True  # type: ignore[method-assign]
        dummy._update_poll_job = None
        dummy._checking_update = False
        dummy._available_update = None
        dummy.btn_check_update = _DummyWidget()
        dummy.update_pill = _DummyWidget()
        dummy.deploy_badge = _DummyWidget()
        dummy.status_label = _DummyWidget()
        dummy._update_buttons = lambda: None  # type: ignore[method-assign]
        dummy._show_update_dialog = lambda info, *, startup_prompt=False: shown_calls.append((info, startup_prompt))  # type: ignore[method-assign]

        # 1. Startup silent check with newer release -> MUST prompt update dialog with startup_prompt=True
        dummy._pending_update_result = (True, True, newer_info, None)
        app_mod.BazaarSkinLiteApp._poll_update_check(dummy)
        self.assertEqual(len(shown_calls), 1)
        self.assertEqual(shown_calls[0][0].tag_name, "v9.9.9")
        self.assertTrue(shown_calls[0][1])

        # 2. Startup silent check when already up-to-date -> stays quiet (no popup)
        shown_calls.clear()
        dummy._pending_update_result = (True, True, same_info, None)
        app_mod.BazaarSkinLiteApp._poll_update_check(dummy)
        self.assertEqual(len(shown_calls), 0)

        # 3. Startup silent check on network error -> stays quiet (no popup)
        dummy._pending_update_result = (True, True, None, "network timeout")
        app_mod.BazaarSkinLiteApp._poll_update_check(dummy)
        self.assertEqual(len(shown_calls), 0)

    def test_summarize_release_notes_keeps_only_features_and_fixes(self) -> None:
        from core.updater import extract_sha256_from_notes, summarize_release_notes

        raw_body = (
            "## 新增内容\n"
            "- **启动自动更新弹窗**：启动时直接检测新版本并弹窗询问取消或立即更新。\n"
            "    - 内部实现细节：使用 200ms 延迟与线程轮询。\n"
            "\n"
            "## 修复问题\n"
            "- 修复重复双击 EXE 会打开多个窗口的问题，改为激活已有窗口。\n"
            "\n"
            "## 安装说明与文件校验\n"
            "- 下载 `BazaarSkinManagerLite-v2.6.1.exe` 直接运行即可。\n"
            "- SHA-256: `5926e352f87b078ddc87c55ce698977262d154e3dd732f91711d0a05244adb1c`\n"
            "**Full Changelog**: https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/compare/v2.6.0...v2.6.1\n"
        )
        # Raw body still retains SHA-256 for security verification
        self.assertEqual(
            extract_sha256_from_notes(raw_body),
            "5926e352f87b078ddc87c55ce698977262d154e3dd732f91711d0a05244adb1c",
        )
        summary = summarize_release_notes(raw_body)
        self.assertIn("【新增内容】", summary)
        self.assertIn("启动自动更新弹窗", summary)
        self.assertIn("【修复问题】", summary)
        self.assertIn("修复重复双击 EXE 会打开多个窗口的问题", summary)
        self.assertNotIn("内部实现细节", summary)
        self.assertNotIn("安装说明", summary)
        self.assertNotIn("SHA-256", summary)
        self.assertNotIn("5926e352", summary)
        self.assertNotIn("Full Changelog", summary)

    def test_smooth_scroll_ignores_wheel_when_occluded_by_other_window(self) -> None:
        import types
        from unittest.mock import patch
        import ui.animations as anim_mod

        class _FakeRoot:
            def __init__(self) -> None:
                self.bound = False

            def bind_all(self, *_a, **_k) -> None:
                self.bound = True

            def after(self, _ms, _cb):
                return "job1"

            def after_cancel(self, _job) -> None:
                pass

            def winfo_exists(self) -> bool:
                return True

        class _FakeCanvas:
            def winfo_exists(self) -> bool:
                return True

            def winfo_ismapped(self) -> bool:
                return True

            def winfo_rootx(self) -> int:
                return 100

            def winfo_rooty(self) -> int:
                return 100

            def winfo_width(self) -> int:
                return 600

            def winfo_height(self) -> int:
                return 500

            def yview(self) -> tuple[float, float]:
                return (0.0, 0.4)

            def bbox(self, _tag: str) -> tuple[int, int, int, int]:
                return (0, 0, 600, 1200)

        class _FakeScrollFrame:
            def __init__(self, canvas) -> None:
                self._parent_canvas = canvas

        root = _FakeRoot()
        canvas = _FakeCanvas()
        ctrl = anim_mod.SmoothScrollController(root)  # type: ignore[arg-type]
        ctrl.register(_FakeScrollFrame(canvas))
        evt = types.SimpleNamespace(x_root=250, y_root=250, delta=-120)

        # 1. Covered by an external application window -> blocked with "break" and zero velocity
        with (
            patch.object(anim_mod, "_widget_top_level_hwnd", return_value=0x1111),
            patch.object(anim_mod, "_top_level_hwnd_at_point", return_value=0x9999),
            patch.object(anim_mod, "_hwnd_belongs_to_current_process", return_value=False),
        ):
            res = ctrl._on_mouse_wheel(evt)
            self.assertEqual(res, "break")
            self.assertEqual(ctrl._velocity, {})

        # 2. Covered by another dialog in our own process -> main canvas does NOT scroll, event passes to dialog
        with (
            patch.object(anim_mod, "_widget_top_level_hwnd", return_value=0x1111),
            patch.object(anim_mod, "_top_level_hwnd_at_point", return_value=0x2222),
            patch.object(anim_mod, "_hwnd_belongs_to_current_process", return_value=True),
        ):
            res = ctrl._on_mouse_wheel(evt)
            self.assertIsNone(res)
            self.assertEqual(ctrl._velocity, {})

        # 3. Directly uncovered on top -> smooth scrolls normally
        with (
            patch.object(anim_mod, "_widget_top_level_hwnd", return_value=0x1111),
            patch.object(anim_mod, "_top_level_hwnd_at_point", return_value=0x1111),
        ):
            res = ctrl._on_mouse_wheel(evt)
            self.assertEqual(res, "break")
            self.assertIn(id(canvas), ctrl._velocity)
            self.assertGreater(ctrl._velocity[id(canvas)], 0.0)

    def _make_minimal_pack_zip(self, dest_zip: Path, *, pack_id: str, name: str) -> Path:
        from mod_studio_core import StudioWorkspace

        stage = Path(self._tmp.name) / f"stage_{pack_id.replace('.', '_')}"
        ws = StudioWorkspace.create(
            pack_id,
            root=stage,
            name=name,
            version="1.0.0",
            hero="Vanessa",
            skin="Skin_VAN_01/A",
            skin_name_contains="VAN_01a",
        )
        pg = ws.directory / "assets" / "portrait_gameplay.png"
        pg.parent.mkdir(parents=True, exist_ok=True)
        pg.write_bytes(_make_dummy_png_bytes((256, 256)))
        ws.state["visual_slots"] = {"portrait_gameplay": "assets/portrait_gameplay.png"}
        ws.save()
        ws.build_pack()
        with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel in ("mod.json", "asset-index.json", "assets/portrait_gameplay.png"):
                zf.write(ws.directory / rel, rel)
        return dest_zip

    def test_undeploy_all_unassigns_all_hero_slots_and_batch_delete(self) -> None:
        from unittest.mock import patch
        import core.lite_service as ls_mod

        tmp_root = Path(self._tmp.name)
        z1 = self._make_minimal_pack_zip(tmp_root / "p1.zip", pack_id="local.test.p1", name="测试皮肤一")
        z2 = self._make_minimal_pack_zip(tmp_root / "p2.zip", pack_id="local.test.p2", name="测试皮肤二")
        z3 = self._make_minimal_pack_zip(tmp_root / "p3.zip", pack_id="local.test.p3", name="测试皮肤三")

        p1, _ = self.service.import_zip(z1)
        p2, _ = self.service.import_zip(z2)
        p3, _ = self.service.import_zip(z3)

        self.service.add_custom_skin_slot("vanessa-skin_van_02a")
        self.service.add_custom_skin_slot("mak-skin_mak_02a")
        self.service.assign_pack(p1.pack_id, "vanessa-default")
        self.service.assign_pack(p2.pack_id, "vanessa-skin_van_02a")
        self.service.assign_pack(p3.pack_id, "mak-default")
        assigned = [p for p in self.service.list_packs() if p.enabled]
        self.assertEqual(len(assigned), 3)

        # 1. undeploy_all restores game files (mocked) AND unassigns all left-side hero slots
        #    while preserving user-added custom skin slots (both previously bound and empty)
        with (
            patch.object(ls_mod, "is_game_running", return_value=False),
            patch.object(ls_mod, "installation_diagnostics", return_value={"installed": True}),
            patch.object(ls_mod, "uninstall", return_value=["dummy.bundle"]),
        ):
            removed = self.service.undeploy_all()
            self.assertEqual(removed, ["dummy.bundle"])

        packs_after = self.service.list_packs()
        self.assertEqual(len(packs_after), 3)
        self.assertTrue(all(not p.enabled and p.assigned_adapter_id is None for p in packs_after))
        self.assertEqual(
            self.service._settings.get("custom_skin_slots"),
            ["vanessa-skin_van_02a", "mak-skin_mak_02a"],
        )
        # Reload from disk to confirm custom_skin_slots persisted cleanly with no bindings
        self.service.load_settings()
        van_slots = self.service.list_hero_skin_slots("vanessa-default")
        mak_slots = self.service.list_hero_skin_slots("mak-default")
        self.assertEqual([s.adapter_id for s in van_slots], ["vanessa-default", "vanessa-skin_van_02a"])
        self.assertEqual([s.adapter_id for s in mak_slots], ["mak-default", "mak-skin_mak_02a"])
        self.assertTrue(all(s.assigned_pack_id is None for s in van_slots + mak_slots))

        # 2. Batch delete removes multiple selected packs in one call
        deleted = self.service.delete_packs([p1.pack_id, p2.pack_id])
        self.assertEqual(deleted, 2)
        remaining = [p.pack_id for p in self.service.list_packs()]
        self.assertEqual(remaining, [p3.pack_id])

    def test_duplicate_import_same_name_preserve_vs_reset_settings(self) -> None:
        tmp_root = Path(self._tmp.name)
        z_orig = self._make_minimal_pack_zip(
            tmp_root / "same_orig.zip",
            pack_id="local.test.same.v1",
            name="同名测试皮肤",
        )
        z_same_name_new_id = self._make_minimal_pack_zip(
            tmp_root / "same_new_id.zip",
            pack_id="local.test.same.v2",
            name="同名测试皮肤",
        )

        p1, _ = self.service.import_zip(z_orig)
        self.service.assign_pack(p1.pack_id, "vanessa-default")
        # Customize portrait transform so we can tell preserved vs reset
        self.service.save_skin_placement(
            p1.pack_id,
            portrait={"offset_x": 42.0, "offset_y": -18.0, "scale": 1.25},
        )

        # inspect_zip_existing_pack matches BOTH same pack_id AND different pack_id with same display name
        m_id = self.service.inspect_zip_existing_pack(z_orig)
        self.assertIsNotNone(m_id)
        self.assertEqual(m_id[1], "同名测试皮肤")
        m_name = self.service.inspect_zip_existing_pack(z_same_name_new_id)
        self.assertIsNotNone(m_name)
        self.assertEqual(m_name[0], "local.test.same.v1")

        # 1. Re-import with preserve_user_settings=True -> keeps custom portrait transform
        self.service.import_zip(z_orig, preserve_user_settings=True)
        pl_preserved = self.service.get_skin_placement(p1.pack_id)
        self.assertAlmostEqual(pl_preserved["portrait"]["offset_x"], 42.0, places=1)
        self.assertAlmostEqual(pl_preserved["portrait"]["scale"], 1.25, places=2)

        # 2. Re-import with preserve_user_settings=False -> resets to new ZIP defaults
        self.service.import_zip(z_orig, preserve_user_settings=False)
        pl_reset = self.service.get_skin_placement(p1.pack_id)
        self.assertAlmostEqual(pl_reset["portrait"]["offset_x"], 0.0, places=1)
        self.assertAlmostEqual(pl_reset["portrait"]["scale"], 1.0, places=2)

        # 3. Overwrite by same display name (different pack_id) cleanly replaces old workspace & migrates assignment
        p2, _ = self.service.import_zip(z_same_name_new_id, preserve_user_settings=False)
        self.assertEqual(p2.pack_id, "local.test.same.v2")
        all_packs = self.service.list_packs()
        self.assertEqual([p.pack_id for p in all_packs], ["local.test.same.v2"])
        self.assertEqual(all_packs[0].assigned_adapter_id, "vanessa-default")

    def test_atomic_copy_tree_preserves_inherited_acl_and_repairs_legacy(self) -> None:
        import subprocess
        from core.bazaar_skin_manager import atomic_copy_tree, repair_inherited_acl

        if os.name != "nt":
            self.skipTest("Windows NTFS ACL test")

        # Create a parent directory with normal inherited ACLs (NOT inside TemporaryDirectory 0o700)
        parent = Path.home() / f".bazaar-acl-test-{os.getpid()}"
        if parent.exists():
            shutil.rmtree(parent, ignore_errors=True)
        try:
            src = parent / "src_pack"
            mods = parent / "mods"
            src.mkdir(parents=True)
            mods.mkdir(parents=True)
            (src / "mod.json").write_text('{"id":"test"}', encoding="utf-8")

            # 1. atomic_copy_tree must preserve inherited ACLs (no OWNER RIGHTS protected DACL)
            dest = mods / "deployed_pack"
            atomic_copy_tree(src, dest)
            self.assertTrue((dest / "mod.json").is_file())
            acl_out = subprocess.check_output(["icacls", str(dest)], text=True)
            self.assertNotIn("OWNER RIGHTS", acl_out)
            self.assertIn("(I)", acl_out)

            # 2. repair_inherited_acl heals legacy folders created by Python 3.12 TemporaryDirectory + shutil.move
            legacy_dest = mods / "legacy_locked_pack"
            with tempfile.TemporaryDirectory(dir=mods) as td:
                staged = Path(td) / "legacy_locked_pack"
                staged.mkdir()
                (staged / "mod.json").write_text("{}", encoding="utf-8")
                shutil.move(str(staged), str(legacy_dest))
            before = subprocess.check_output(["icacls", str(legacy_dest)], text=True)
            self.assertIn("OWNER RIGHTS", before)
            repair_inherited_acl(mods)
            after = subprocess.check_output(["icacls", str(legacy_dest)], text=True)
            self.assertNotIn("OWNER RIGHTS", after)
            self.assertIn("(I)", after)
        finally:
            shutil.rmtree(parent, ignore_errors=True)

    def test_stale_modded_bundle_detection_and_per_hero_spine_isolation(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch
        from core.app_logging import translate_runtime_warning
        from core.spine_manager_core import (
            StaleModdedBundleError,
            _find_original_skel_asset,
        )

        # 1. Fake environment containing Skin_JUL_01a.json (already modded) instead of .skel
        class _FakeItem:
            def __init__(self, m_name: str):
                self.type = SimpleNamespace(name="TextAsset")
                self._name = m_name

            def read(self):
                return SimpleNamespace(m_Name=self._name)

        stale_env = SimpleNamespace(objects=[_FakeItem("Skin_JUL_01a.json")])
        with self.assertRaises(StaleModdedBundleError) as ctx:
            _find_original_skel_asset(stale_env, "Skin_JUL_01a", hero_label="Jules")
        err_msg = str(ctx.exception)
        self.assertIn("STALE_MODDED_BUNDLE:Skin_JUL_01a:", err_msg)
        zh = translate_runtime_warning(
            "Spine slots kept their current visuals (Jules); other skin features continue: " + err_msg
        )
        self.assertIn("Jules（朱尔斯）", zh)
        self.assertIn("验证游戏文件的完整性", zh)
        self.assertNotIn("STALE_MODDED_BUNDLE", zh)

        # Legacy raw English error also translates cleanly to Steam-verify Chinese guidance
        legacy_zh = translate_runtime_warning(
            "Spine slots kept their current visuals; other skin features continue: "
            "Expected one TextAsset named 'Skin_JUL_01a.skel'; found 0."
        )
        self.assertIn("验证游戏文件的完整性", legacy_zh)

        # 2. Per-hero isolation in install_many: Jules fails with StaleModdedBundleError,
        #    while Mak succeeds independently and keeps its Spine replacement + trigger prefix.
        from core import bazaar_skin_manager as bsm

        def _fake_prepare_spine(reqs, game, staging, prepared):
            assert len(reqs) == 1
            req = reqs[0]
            if req.get("adapter_id") == "jules-default":
                raise StaleModdedBundleError(err_msg)
            norm = dict(req)
            norm["deployed_bundles"] = [{"target": "fake.bundle", "prefix": "Skin_MAK_01a", "final_scale": 0.02}]
            return list(prepared), [norm]

        fake_game_dir = Path(self._tmp.name) / "fake_game_iso"
        (fake_game_dir / "BepInEx" / "core").mkdir(parents=True, exist_ok=True)
        (fake_game_dir / "BepInEx" / "plugins").mkdir(parents=True, exist_ok=True)
        (fake_game_dir / "BepInEx" / "config").mkdir(parents=True, exist_ok=True)
        (fake_game_dir / "TheBazaar_Data" / "Managed").mkdir(parents=True, exist_ok=True)
        (fake_game_dir / "TheBazaar_Data" / "StreamingAssets" / "aa").mkdir(parents=True, exist_ok=True)
        (fake_game_dir / "TheBazaar.exe").write_bytes(b"MZ")
        (fake_game_dir / "TheBazaar_Data" / "Managed" / "TheBazaarRuntime.dll").write_bytes(b"DLL")
        (fake_game_dir / "TheBazaar_Data" / "StreamingAssets" / "aa" / "catalog.hash").write_text("h", encoding="utf-8")
        (fake_game_dir / "winhttp.dll").write_bytes(b"W")
        (fake_game_dir / "doorstop_config.ini").write_text("[General]\nenabled=true\n", encoding="utf-8")
        (fake_game_dir / "BepInEx" / "core" / "BepInEx.dll").write_bytes(b"B")
        (fake_game_dir / "BepInEx" / "core" / "BepInEx.Preloader.dll").write_bytes(b"P")

        from core.bazaar_skin_manager import GameInstall
        fake_game = GameInstall(
            game_dir=fake_game_dir,
            manifest=fake_game_dir / "appmanifest_1617400.acf",
            build_id="26592248",
            complete=True,
        )

        # Build two minimal valid packs (jules-default + mak-default)
        packs_dir = Path(self._tmp.name) / "iso_packs"
        pack_paths = []
        for pid, adapter_id, hero, skin, token in (
            ("local.test.jules", "jules-default", "Jules", "Skin_JUL_01/A", "JUL_01a"),
            ("local.test.mak", "mak-default", "Mak", "Skin_MAK_01/A", "MAK_01a"),
        ):
            pdir = packs_dir / pid
            (pdir / "assets").mkdir(parents=True, exist_ok=True)
            mod = {
                "schema_version": 1,
                "id": pid,
                "name": pid,
                "version": "1.0.0",
                "enabled": True,
                "target": {"game": "the-bazaar", "hero": hero, "skin": skin, "skin_name_contains": token},
                "adapter": {"id": adapter_id},
                "visual_replacements": [],
                "animation": {"runtime_ready": False},
            }
            (pdir / "mod.json").write_text(json.dumps(mod), encoding="utf-8")
            (pdir / "asset-index.json").write_text(json.dumps({"files": {}}), encoding="utf-8")
            pack_paths.append(pdir)

        spine_reqs = [
            {"adapter_id": "jules-default", "target": {"hero": "Jules", "skin": "Skin_JUL_01/A", "prefix": "Skin_JUL_01a"}},
            {"adapter_id": "mak-default", "target": {"hero": "Mak", "skin": "Skin_MAK_01/A", "prefix": "Skin_MAK_01a"}},
        ]
        runtime_dll = Path(self._tmp.name) / "BazaarSkinManager.Runtime.dll"
        runtime_dll.write_bytes(b"RT")
        fake_spine_mod = SimpleNamespace(
            prepare_spine_native_patches=_fake_prepare_spine,
            spine_patch_plan_issues=lambda reqs, game: [],
        )

        with patch.object(bsm, "_spine_module", return_value=fake_spine_mod), \
             patch.object(bsm, "ensure_bepinex", return_value={"version": "5.4.23.5", "source": "existing", "installed_by_manager": False}), \
             patch.object(bsm, "validate_pack", return_value=[]), \
             patch.object(bsm, "prepare_native_patches_many", return_value=[]), \
             patch.object(bsm, "prepare_native_catalog_patch", return_value=None), \
             patch.object(bsm, "apply_native_patches", return_value=[]), \
             patch.object(bsm, "apply_native_catalog_patch", return_value=None):
            rec = bsm.install_many(runtime_dll, pack_paths, fake_game, spine_requests=spine_reqs)

        # Jules failed with clear warning, while Mak succeeded independently!
        self.assertEqual(len(rec["spine_replacements"]), 1)
        self.assertEqual(rec["spine_replacements"][0]["adapter_id"], "mak-default")
        self.assertEqual(rec["spine_trigger"]["active_prefixes"], ["Skin_MAK_01a"])
        self.assertEqual(len(rec["deployment_warnings"]), 1)
        self.assertIn("STALE_MODDED_BUNDLE:Skin_JUL_01a:", rec["deployment_warnings"][0])
        # Installed mod.json runtime_ready flags reflect exact per-hero status
        jules_mod = json.loads((bsm.mods_root() / "local.test.jules" / "mod.json").read_text(encoding="utf-8"))
        mak_mod = json.loads((bsm.mods_root() / "local.test.mak" / "mod.json").read_text(encoding="utf-8"))
        self.assertFalse(jules_mod["animation"]["runtime_ready"])
        self.assertTrue(mak_mod["animation"]["runtime_ready"])

    def test_multi_skin_per_hero_reusable_pack_and_owned_sorting(self) -> None:
        from unittest.mock import patch
        from core.adapter_registry import AdapterRegistry
        from core.native_skins import discover_hero_native_skins
        from core.spine_manager_core import target_for_adapter_id

        # 1. Dynamic adapter synthesis works for both find_by_id and find(hero, skin) + SpineTarget
        reg = AdapterRegistry.load()
        dyn = reg.find_by_id("vanessa-skin_van_02a")
        self.assertIsNotNone(dyn)
        self.assertEqual(dyn.hero, "Vanessa")
        self.assertEqual(dyn.skin, "Skin_VAN_02/A")
        self.assertEqual(dyn.skin_name_contains, "VAN_02a")
        self.assertEqual(reg.find("Vanessa", "Skin_VAN_02/A").adapter_id, "vanessa-skin_van_02a")
        st = target_for_adapter_id("vanessa-skin_van_02a", reg)
        self.assertIsNotNone(st)
        self.assertEqual(st.prefix, "Skin_VAN_02a")
        self.assertTrue(st.bundle_relative.endswith("skin_van_02_assets_all.bundle"))
        # Dragons (Hero8 / hyphenated slug the-dragons) also synthesizes cleanly!
        dra_dyn = reg.find_by_id("the-dragons-skin_dra_02a")
        self.assertIsNotNone(dra_dyn)
        self.assertEqual(dra_dyn.hero, "Hero8")
        self.assertEqual(dra_dyn.skin, "Skin_DRA_02/A")
        self.assertEqual(target_for_adapter_id("the-dragons-skin_dra_02a", reg).prefix, "Skin_DRA_02a")

        # 2. Owned-skin snapshot pins equipped & owned skins above unowned skins
        snap = Path(self._tmp.name) / "owned-hero-skins.json"
        snap.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "owned_item_ids": [],
                    "hero_skins": [
                        {"hero": "Vanessa", "collection_item_id": "", "internal_name": "Skin_VAN_08a", "name": "Sea Scourge", "is_default": False, "equipped": False},
                        {"hero": "Vanessa", "collection_item_id": "", "internal_name": "Skin_VAN_03b", "name": "Owned Equipped", "is_default": False, "equipped": True},
                    ],
                }
            ),
            encoding="utf-8",
        )
        fake_scanned = [
            {"internal_name": "Skin_VAN_01a", "bundle_name": "skin_van_01_assets_all.bundle", "bundle_display_en": "VAN 01a"},
            {"internal_name": "Skin_VAN_02a", "bundle_name": "skin_van_02_assets_all.bundle", "bundle_display_en": "Pillager Vanessa"},
            {"internal_name": "Skin_VAN_03b", "bundle_name": "skin_van_03_assets_all.bundle", "bundle_display_en": "Skin 03b"},
            {"internal_name": "Skin_VAN_08a", "bundle_name": "skin_van_08_assets_all.bundle", "bundle_display_en": "Sea Scourge"},
        ]
        with patch("core.native_skins._scan_hero_bundles", return_value=fake_scanned):
            entries, synced = discover_hero_native_skins(
                "Vanessa",
                None,
                extract_thumbs=False,
                owned_snapshot_path=snap,
            )
        self.assertTrue(synced)
        self.assertEqual(
            [e.internal_name for e in entries],
            ["Skin_VAN_01a", "Skin_VAN_03b", "Skin_VAN_08a", "Skin_VAN_02a"],
        )
        self.assertTrue(entries[0].owned and entries[0].is_default)
        self.assertTrue(entries[1].owned and entries[1].equipped)
        self.assertTrue(entries[2].owned and not entries[2].equipped)
        self.assertFalse(entries[3].owned)

        # 3. Same pack assigned to multiple heroes + multiple native skins of the SAME hero
        z1 = _find_sample_spine_zip("ines")
        z2 = _find_sample_spine_zip("mlynar")
        if z1 is None or z2 is None:
            self.skipTest("Sample Spine ZIPs not present")
        p1, _ = self.service.import_zip(z1)
        p2, _ = self.service.import_zip(z2)

        self.service.add_custom_skin_slot("vanessa-skin_van_02a")
        self.service.assign_pack_to_slot(p1.pack_id, "vanessa-default")
        self.service.assign_pack_to_slot(p2.pack_id, "vanessa-skin_van_02a")
        # Reuse p1 on Mak simultaneously!
        self.service.assign_pack_to_slot(p1.pack_id, "mak-default")

        # Reload settings from disk to confirm persistence of dynamic slots & duplicate pack bindings
        self.service.load_settings()
        packs = {p.pack_id: p for p in self.service.list_packs()}
        self.assertEqual(set(packs[p1.pack_id].assigned_adapter_ids), {"vanessa-default", "mak-default"})
        self.assertEqual(packs[p2.pack_id].assigned_adapter_ids, ("vanessa-skin_van_02a",))
        van_slots = self.service.list_hero_skin_slots("vanessa-default")
        self.assertEqual([s.adapter_id for s in van_slots], ["vanessa-default", "vanessa-skin_van_02a"])

        # Deploy captures all 3 distinct (hero, skin) assignments including reused p1!
        captured = {}

        def _fake_deploy(assignments, game_dir=None, **_kw):
            captured["targets"] = [
                (ws.state["pack"]["id"], tgt["hero"], tgt["skin"], tgt["skin_name_contains"])
                for ws, tgt in assignments
            ]
            return {"packs": [], "bepinex": {}, "deployment_warnings": []}

        fake_game = type("G", (), {"complete": True, "game_dir": Path(self._tmp.name)})()
        with patch.object(self.service, "resolve_game", return_value=fake_game), \
             patch("core.lite_service.is_game_running", return_value=False), \
             patch("core.lite_service.StudioWorkspace.deploy_assignments", side_effect=_fake_deploy):
            self.service.deploy_enabled()

        self.assertEqual(
            set(captured["targets"]),
            {
                (p1.pack_id, "Vanessa", "Skin_VAN_01/A", "VAN_01a"),
                (p2.pack_id, "Vanessa", "Skin_VAN_02/A", "VAN_02a"),
                (p1.pack_id, "Mak", "Skin_MAK_01/A", "MAK_01a"),
            },
        )

        # Unassigning a single slot leaves p1's other binding intact!
        self.service.unassign_slot("mak-default")
        packs_after = {p.pack_id: p for p in self.service.list_packs()}
        self.assertEqual(packs_after[p1.pack_id].assigned_adapter_ids, ("vanessa-default",))

        # Removing custom sub-slot unbinds and removes it from left hero slots
        self.service.remove_custom_skin_slot("vanessa-skin_van_02a")
        self.assertEqual([s.adapter_id for s in self.service.list_hero_skin_slots("vanessa-default")], ["vanessa-default"])

        # 4. Verify deployed_adapter_ids accurately matches multi-hero install (no false "需重装"!)
        import app as lite_app
        self.service.assign_pack_to_slot(p1.pack_id, "vanessa-default")
        self.service.assign_pack_to_slot(p1.pack_id, "mak-default")
        self.service.assign_pack_to_slot(p1.pack_id, "dooley-default")
        fake_record = {
            "packs": [
                {"id": f"{p1.pack_id}.for.vanessa", "source_pack": {"id": p1.pack_id, "name": p1.name}, "target": {"hero": "Vanessa", "skin": "Skin_VAN_01/A"}},
                {"id": f"{p1.pack_id}.for.mak", "source_pack": {"id": p1.pack_id, "name": p1.name}, "target": {"hero": "Mak", "skin": "Skin_MAK_01/A"}},
                {"id": f"{p1.pack_id}.for.dooley", "source_pack": {"id": p1.pack_id, "name": p1.name}, "target": {"hero": "Dooley", "skin": "Skin_DOO_01/A"}},
            ]
        }
        with patch("core.lite_service.existing_install_record", return_value=fake_record):
            p1_deployed = next(p for p in self.service.list_packs() if p.pack_id == p1.pack_id)
        self.assertEqual(
            set(p1_deployed.deployed_adapter_ids),
            {"vanessa-default", "mak-default", "dooley-default"},
        )
        self.assertIsNone(lite_app._reinstall_badge_text(p1_deployed))
        self.assertEqual(lite_app._slot_status_badge("vanessa-default", p1_deployed)[0], "已安装")
        self.assertEqual(lite_app._slot_status_badge("mak-default", p1_deployed)[0], "已安装")
        self.assertEqual(lite_app._slot_status_badge("dooley-default", p1_deployed)[0], "已安装")
        self.assertEqual(lite_app._slot_status_badge("jules-default", p1_deployed)[0], "待安装")
        self.assertEqual(lite_app._tile_status_badge(p1_deployed)[0], "已装·3槽")

    def test_p0_non_default_and_karnok_validate_pack_and_slot_isolation(self) -> None:
        """P0-1 & P0-2 regression: non-default synthesized adapters + karnok-default pass validate_pack,
        non-default adapters omit hero-global hero_select/hero_icon_small, and native patch errors
        are isolated per bundle."""
        from PIL import Image
        from core.adapter_registry import AdapterRegistry
        from core.bazaar_skin_manager import GameInstall, prepare_native_patches_many
        from core.mod_studio_core import StudioWorkspace
        from core.paths import adapters_dir

        reg = AdapterRegistry.load(adapters_dir())
        van_02a = reg.find_by_id("vanessa-skin_van_02a")
        self.assertIsNotNone(van_02a)
        slot_names = {r["slot"] for r in van_02a.payload["visual_replacements"]}
        self.assertNotIn("hero_select", slot_names)
        self.assertNotIn("hero_icon_small", slot_names)
        self.assertIn("store_image", slot_names)

        # Build & validate real packs with store_image for vanessa-skin_van_02a and karnok-default
        store_img = Path(self._tmp.name) / "store_2048.png"
        Image.new("RGBA", (2048, 2048), (120, 40, 60, 255)).save(store_img, format="PNG")
        hero_btn_img = Path(self._tmp.name) / "hero_512.png"
        Image.new("RGBA", (512, 512), (40, 120, 60, 255)).save(hero_btn_img, format="PNG")

        built_dirs: list[Path] = []
        for adapter_id, pack_slug in (("vanessa-skin_van_02a", "p_van02a"), ("karnok-default", "p_kar01a")):
            rec = reg.find_by_id(adapter_id)
            self.assertIsNotNone(rec)
            ws_dir = Path(self._tmp.name) / pack_slug
            tgt = rec.payload["target"]
            ws = StudioWorkspace.create(
                pack_id=f"test.{pack_slug}",
                root=ws_dir,
                name=pack_slug,
                version="1.0.0",
                hero=tgt["hero"],
                skin=tgt["skin"],
                skin_name_contains=tgt["skin_name_contains"],
            )
            ws.import_visual("store_image", store_img)
            if adapter_id == "karnok-default":
                ws.import_visual("hero_select", hero_btn_img)
            ws.build_pack()
            errors = validate_pack(ws.directory)
            self.assertEqual(errors, [], f"validate_pack failed for {adapter_id}: {errors}")
            built_dirs.append(ws.directory)

        # Verify per-bundle isolation in prepare_native_patches_many when warnings list is passed
        fake_game = GameInstall(
            game_dir=Path(self._tmp.name) / "missing_bundles_game",
            manifest=None,
            build_id="26592248",
            complete=True,
        )
        fake_game.game_dir.mkdir(parents=True, exist_ok=True)
        warnings: list[str] = []
        prepared = prepare_native_patches_many(
            built_dirs,
            fake_game,
            Path(self._tmp.name) / "staging_iso",
            warnings=warnings,
        )
        self.assertEqual(prepared, [])
        self.assertGreaterEqual(len(warnings), 2)

        # Verify vanessa-skin_van_01a normalizes cleanly to vanessa-default without duplicate custom slot
        slot = self.service.add_custom_skin_slot("vanessa-skin_van_01a")
        self.assertEqual(slot.adapter_id, "vanessa-default")
        self.assertEqual(self.service._settings.get("custom_skin_slots") or [], [])

    def test_p0_shared_bundle_staging_isolation_and_rollback(self) -> None:
        """P0-3 regression: two skins sharing skin_van_01_assets_all.bundle (01a + 01b) never
        overwrite source == output, and failure on 01b leaves 01a's staged bundle intact."""
        from unittest.mock import patch
        from core import spine_manager_core as smc
        from core.bazaar_skin_manager import GameInstall, sha256_file

        fake_game_dir = Path(self._tmp.name) / "shared_bundle_game"
        bundle_rel = "TheBazaar_Data/StreamingAssets/aa/StandaloneWindows64/skin_van_01_assets_all.bundle"
        bundle_path = fake_game_dir / Path(bundle_rel)
        bundle_path.parent.mkdir(parents=True, exist_ok=True)
        bundle_path.write_bytes(b"ORIG_SHARED_BUNDLE_CONTENT")
        fake_game = GameInstall(game_dir=fake_game_dir, manifest=None, build_id="26592248", complete=True)

        from PIL import Image
        pkg_root = Path(self._tmp.name) / "dummy_pkg"
        pkg_root.mkdir(parents=True, exist_ok=True)
        (pkg_root / "char.json").write_text('{"skeleton":{"height":1000},"bones":[{"name":"root"}],"animations":{"idle":{}}}', encoding="utf-8")
        (pkg_root / "char.atlas").write_text("char.png\nsize: 64,64\n", encoding="utf-8")
        Image.new("RGBA", (64, 64), (255, 0, 0, 255)).save(pkg_root / "char.png", format="PNG")
        pkg_dict = {
            "root": str(pkg_root),
            "json_path": str(pkg_root / "char.json"),
            "atlas_path": str(pkg_root / "char.atlas"),
            "texture_path": str(pkg_root / "char.png"),
            "spine_version": "4.2.43",
            "animations": ["idle"],
            "atlas_scale": 1.0,
            "json_sha256": sha256_file(pkg_root / "char.json"),
            "atlas_sha256": sha256_file(pkg_root / "char.atlas"),
            "texture_sha256": sha256_file(pkg_root / "char.png"),
        }

        def _make_req(adapter_id: str, prefix: str, skin: str) -> dict:
            return {
                "schema_version": 1,
                "adapter_id": adapter_id,
                "package": dict(pkg_dict),
                "target": {
                    "adapter_id": adapter_id,
                    "hero": "Vanessa",
                    "skin": skin,
                    "prefix": prefix,
                    "bundle_relative": bundle_rel,
                    "unity_version": "6000.3.11f1",
                    "supported_original_sha256": [],
                    "additional_bundles": [],
                },
                "placement": {"animation": "idle", "root_x_offset": 0.0, "root_y_offset": 0.0, "scale_multiplier": 1.0},
            }

        req_01a = _make_req("vanessa-default", "Skin_VAN_01a", "Skin_VAN_01/A")
        req_01b = _make_req("vanessa-skin_van_01b", "Skin_VAN_01b", "Skin_VAN_01/B")
        staging = Path(self._tmp.name) / "shared_staging"
        staging.mkdir(parents=True, exist_ok=True)
        calls: list[tuple[Path, Path]] = []

        def _fake_patch_bundle(source, output, package, bundle_target, placement, orig_export_dir=None):
            calls.append((Path(source), Path(output)))
            self.assertNotEqual(Path(source).resolve(), Path(output).resolve())
            if bundle_target.adapter_id == "vanessa-default":
                data = b"PATCHED_01A_VALID_BYTES"
                Path(output).write_bytes(data)
                return {
                    "source_crc32": 0x11111111,
                    "output_crc32": 0x22222222,
                    "output_sha256": sha256_file(Path(output)),
                    "automatic_scale": 1.0,
                    "final_scale": 1.0,
                    "resolved_prefix": "Skin_VAN_01a",
                }
            # Simulate second skin failing after partially writing its own output
            Path(output).write_bytes(b"CORRUPTED_01B")
            raise RuntimeError("simulated 01b verification failure")

        with patch.object(smc, "_resolve_contract_prefix", side_effect=lambda src, c: c.prefix), \
             patch.object(smc, "patch_bundle", side_effect=_fake_patch_bundle):
            prepared, _ = smc.prepare_spine_native_patches([req_01a], fake_game, staging, [])
            staged_01a = Path(prepared[0]["staged"])
            expected_sha_01a = prepared[0]["patched_sha256"]
            self.assertEqual(sha256_file(staged_01a), expected_sha_01a)

            with self.assertRaises(RuntimeError):
                smc.prepare_spine_native_patches([req_01b], fake_game, staging, prepared)

            # 01a's staged file MUST still be completely untouched on disk!
            self.assertEqual(sha256_file(staged_01a), expected_sha_01a)
            self.assertEqual(staged_01a.read_bytes(), b"PATCHED_01A_VALID_BYTES")

    def test_p0_prefix_alias_trigger_cfg_and_live_hot_reload(self) -> None:
        """P0-5 regression: resolved prefix alias (Skin_DOO_4a for dooley-skin_doo_04a) propagates to
        normalized.target.prefix, sync_spine_trigger_plugin(), and sync_live_trigger_config()."""
        from unittest.mock import patch
        from core import spine_manager_core as smc
        from core.bazaar_skin_manager import GameInstall, sha256_file, sync_spine_trigger_plugin

        fake_game_dir = Path(self._tmp.name) / "alias_game"
        bundle_rel = "TheBazaar_Data/StreamingAssets/aa/StandaloneWindows64/skin_doo_04_assets_all.bundle"
        bundle_path = fake_game_dir / Path(bundle_rel)
        bundle_path.parent.mkdir(parents=True, exist_ok=True)
        bundle_path.write_bytes(b"ORIG_DOO_04")
        fake_game = GameInstall(game_dir=fake_game_dir, manifest=None, build_id="26592248", complete=True)

        from PIL import Image
        pkg_root = Path(self._tmp.name) / "alias_pkg"
        pkg_root.mkdir(parents=True, exist_ok=True)
        (pkg_root / "c.json").write_text('{"skeleton":{"height":1000},"bones":[{"name":"root"}],"animations":{"idle":{}}}', encoding="utf-8")
        (pkg_root / "c.atlas").write_text("c.png\nsize: 64,64\n", encoding="utf-8")
        Image.new("RGBA", (64, 64), (0, 255, 0, 255)).save(pkg_root / "c.png", format="PNG")
        req = {
            "schema_version": 1,
            "adapter_id": "dooley-skin_doo_04a",
            "pvp_animation": "attack",
            "scene_placements": {"PvpScreen": {"offset_x": 12.0, "offset_y": -5.0, "scale": 1.1}},
            "package": {
                "root": str(pkg_root),
                "json_path": str(pkg_root / "c.json"),
                "atlas_path": str(pkg_root / "c.atlas"),
                "texture_path": str(pkg_root / "c.png"),
                "spine_version": "4.2.43",
                "animations": ["idle", "attack"],
                "atlas_scale": 1.0,
                "json_sha256": sha256_file(pkg_root / "c.json"),
                "atlas_sha256": sha256_file(pkg_root / "c.atlas"),
                "texture_sha256": sha256_file(pkg_root / "c.png"),
            },
            "target": {
                "adapter_id": "dooley-skin_doo_04a",
                "hero": "Dooley",
                "skin": "Skin_DOO_04/A",
                "prefix": "Skin_DOO_04a",
                "bundle_relative": bundle_rel,
                "unity_version": "6000.3.11f1",
                "supported_original_sha256": [],
                "additional_bundles": [],
            },
            "placement": {"animation": "idle", "root_x_offset": 0.0, "root_y_offset": 0.0, "scale_multiplier": 1.0},
        }

        def _fake_patch_alias(source, output, package, bundle_target, placement, orig_export_dir=None):
            Path(output).parent.mkdir(parents=True, exist_ok=True)
            Path(output).write_bytes(b"PATCHED_DOO_4A")
            return {
                "source_crc32": 0x10101010,
                "output_crc32": 0x20202020,
                "output_sha256": sha256_file(Path(output)),
                "automatic_scale": 1.0,
                "final_scale": 1.0,
                "resolved_prefix": "Skin_DOO_4a",
            }

        with patch.object(smc, "_resolve_contract_prefix", return_value="Skin_DOO_04a"), \
             patch.object(smc, "patch_bundle", side_effect=_fake_patch_alias):
            _prep, norms = smc.prepare_spine_native_patches([req], fake_game, Path(self._tmp.name) / "alias_stg", [])

        self.assertEqual(norms[0]["target"]["prefix"], "Skin_DOO_4a")
        self.assertEqual(norms[0]["deployed_bundles"][0]["prefix"], "Skin_DOO_4a")

        sync_spine_trigger_plugin(fake_game, norms, pvp_player_only=True, scene_auto_normalize=True)
        cfg_path = fake_game_dir / "BepInEx" / "config" / "bazaar-spine-triggers.cfg"
        cfg_text = cfg_path.read_text(encoding="utf-8")
        self.assertIn("@active_prefixes=Skin_DOO_4a", cfg_text)
        self.assertIn("Skin_DOO_4a=attack", cfg_text)
        self.assertIn("@scene.Skin_DOO_4a.PvpScreen=", cfg_text)
        self.assertNotIn("Skin_DOO_04a", cfg_text)

        # Verify sync_live_trigger_config also resolves top-level adapter_id + deployed_bundles -> Skin_DOO_4a
        fake_record = {
            "game": {"game_dir": str(fake_game_dir)},
            "packs": [],
            "spine_replacements": norms,
        }
        with patch("core.lite_service.existing_install_record", return_value=fake_record):
            self.assertTrue(self.service.sync_live_trigger_config())
        cfg_live = cfg_path.read_text(encoding="utf-8")
        self.assertIn("@active_prefixes=Skin_DOO_4a", cfg_live)
        self.assertIn("Skin_DOO_4a=attack", cfg_live)
        self.assertIn("@scene.Skin_DOO_4a.PvpScreen=", cfg_live)

    def test_lightweight_diagnostics_and_get_game_status_avoids_deep_hashing(self) -> None:
        """Startup/refresh get_game_status() must use deep_verify=False, skip validate_pack &
        bundle/catalog SHA-256, avoid duplicate bepinex_status/detect_installs/fingerprint calls,
        while still detecting game updates accurately."""
        from unittest.mock import patch
        import bazaar_skin_manager as bsm
        from core import lite_service as ls_mod

        fake_game_dir = Path(self._tmp.name) / "fast_status_game"
        (fake_game_dir / "TheBazaar_Data" / "Managed").mkdir(parents=True, exist_ok=True)
        (fake_game_dir / "TheBazaar_Data" / "StreamingAssets" / "aa").mkdir(parents=True, exist_ok=True)
        (fake_game_dir / "BepInEx" / "core").mkdir(parents=True, exist_ok=True)
        (fake_game_dir / "BepInEx" / "plugins" / "BazaarSkinManagerRuntime").mkdir(parents=True, exist_ok=True)

        exe_file = fake_game_dir / "TheBazaar.exe"
        exe_file.write_bytes(b"EXE_V1")
        (fake_game_dir / "TheBazaar_Data" / "Managed" / "TheBazaarRuntime.dll").write_bytes(b"DLL_V1")
        (fake_game_dir / "TheBazaar_Data" / "StreamingAssets" / "aa" / "catalog.hash").write_bytes(b"HASH_V1")
        plugin_file = fake_game_dir / "BepInEx" / "plugins" / "BazaarSkinManagerRuntime" / "BazaarSkinManager.Runtime.dll"
        plugin_file.write_bytes(b"RUNTIME_DLL")
        bundle_file = fake_game_dir / "TheBazaar_Data" / "StreamingAssets" / "aa" / "skin_van_01_assets_all.bundle"
        bundle_file.write_bytes(b"PATCHED_BUNDLE")
        backup_bundle = bsm.manager_root() / "native-backups" / "orig_bundle.bundle"
        backup_bundle.parent.mkdir(parents=True, exist_ok=True)
        backup_bundle.write_bytes(b"ORIG_BUNDLE")
        catalog_file = fake_game_dir / "TheBazaar_Data" / "StreamingAssets" / "aa" / "catalog.bin"
        catalog_file.write_bytes(b"PATCHED_CATALOG")
        backup_catalog = bsm.manager_root() / "native-backups" / "orig_catalog.bin"
        backup_catalog.write_bytes(b"ORIG_CATALOG")

        # Minimal BepInEx loader files so bepinex_status returns ready=True
        for rel in bsm.BEPINEX_REQUIRED_PATHS:
            p = fake_game_dir / Path(rel)
            p.parent.mkdir(parents=True, exist_ok=True)
            if p.name == "doorstop_config.ini":
                p.write_text("enabled=true\ntarget_assembly=BepInEx\\core\\BepInEx.Preloader.dll\n", encoding="utf-8")
            else:
                p.write_bytes(b"BEP")

        pack_dir = bsm.mods_root() / "test.fast.pack"
        pack_dir.mkdir(parents=True, exist_ok=True)
        (pack_dir / "mod.json").write_text('{"id":"test.fast.pack"}\n', encoding="utf-8")

        fake_game = bsm.GameInstall(
            game_dir=fake_game_dir,
            manifest=None,
            build_id="26592248",
            complete=True,
        )
        fp = bsm.fingerprint(fake_game)
        compat_payload = bsm.runtime_compatibility_payload(fake_game)
        compat_path = bsm.runtime_compatibility_path()
        compat_path.parent.mkdir(parents=True, exist_ok=True)
        compat_path.write_text(bsm.serialized_json(compat_payload), encoding="utf-8")

        record = {
            "schema_version": 4,
            "game": {"game_dir": str(fake_game_dir), "manifest": None, "build_id": "26592248", "complete": True},
            "game_fingerprint": fp,
            "plugin": {"path": str(plugin_file), "sha256": bsm.sha256_file(plugin_file)},
            "packs": [{"path": str(pack_dir), "id": "test.fast.pack", "version": "1.0.0"}],
            "runtime_compatibility": {"path": str(compat_path), "sha256": bsm.sha256_file(compat_path)},
            "native_patches": [
                {
                    "target": str(bundle_file),
                    "backup": str(backup_bundle),
                    "original_sha256": "0" * 64,  # intentionally mismatched to prove deep_verify=False skips hashing
                    "patched_sha256": "f" * 64,
                }
            ],
            "native_catalog_patch": {
                "target": str(catalog_file),
                "backup": str(backup_catalog),
                "original_sha256": "1" * 64,
                "patched_sha256": "e" * 64,
            },
        }
        (bsm.manager_root() / "install-manifest.json").write_text(
            bsm.serialized_json(record), encoding="utf-8"
        )

        hashed_paths: list[str] = []
        orig_sha256 = bsm.sha256_file

        def _track_sha(p: Path) -> str:
            hashed_paths.append(str(Path(p).name))
            return orig_sha256(p)

        with (
            patch.object(self.service, "resolve_game", return_value=fake_game),
            patch.object(bsm, "recorded_install", side_effect=AssertionError("should reuse passed game")),
            patch.object(bsm, "validate_pack", side_effect=AssertionError("should not validate_pack in lightweight mode")),
            patch.object(bsm, "sha256_file", side_effect=_track_sha),
            patch.object(bsm, "bepinex_status", wraps=bsm.bepinex_status) as mock_bep,
            patch.object(ls_mod, "bepinex_status", wraps=ls_mod.bepinex_status) as mock_ls_bep,
            patch.object(bsm, "fingerprint", wraps=bsm.fingerprint) as mock_fp,
        ):
            status = self.service.get_game_status()

        self.assertTrue(status.found)
        self.assertTrue(status.deployed)
        self.assertTrue(status.bepinex_ready)
        self.assertFalse(status.game_update_detected)
        self.assertEqual(mock_bep.call_count, 1)
        self.assertEqual(mock_ls_bep.call_count, 0)
        self.assertEqual(mock_fp.call_count, 1)
        self.assertNotIn(bundle_file.name, hashed_paths)
        self.assertNotIn(backup_bundle.name, hashed_paths)
        self.assertNotIn(catalog_file.name, hashed_paths)
        self.assertNotIn(backup_catalog.name, hashed_paths)

        # Updating TheBazaar.exe must still trigger game_update_detected in lightweight mode!
        exe_file.write_bytes(b"EXE_V2_UPDATED")
        with patch.object(self.service, "resolve_game", return_value=fake_game):
            status_updated = self.service.get_game_status()
        self.assertTrue(status_updated.game_update_detected)

        # deep_verify=True still catches the intentionally mismatched bundle/catalog hashes!
        deep = bsm.installation_diagnostics(deep_verify=True, game=fake_game)
        self.assertTrue(deep["deep_verified"])
        self.assertFalse(deep["checks"]["native_patch_targets_patched"])
        self.assertFalse(deep["checks"]["addressables_catalog_patched"])

    def test_skin_store_thumb_sha256_cache_busting(self) -> None:
        """download_thumbnail must invalidate stale local thumbs and bypass stale CDN bytes
        when thumb_sha256 is supplied in catalog.json."""
        import hashlib
        from unittest.mock import patch
        from core import skin_store as ss

        stale_bytes = b"STALE_JPEG_DATA" * 120
        fresh_bytes = b"FRESH_ARCHED_3D_JPEG" * 120
        fresh_sha = hashlib.sha256(fresh_bytes).hexdigest().lower()

        payload = {
            "catalog_name": "测试皮肤库",
            "repo": "Kienan-Mengxi/bazaar-skin-packs",
            "release_tag": "skins-v2",
            "updated_at_utc": "2026-12-16T08:00:00Z",
            "packs": [
                {
                    "pack_id": "test.vvana",
                    "slug": "vvana_epoque59",
                    "name": "薇薇安娜",
                    "download_url": "https://example.com/vvana.zip",
                    "sha256": "a" * 64,
                    "size": 1024,
                    "thumb_url": "https://cdn.example.com/thumbs/vvana_epoque59.jpg",
                    "thumb_fallback_url": "https://raw.example.com/thumbs/vvana_epoque59.jpg",
                    "thumb_sha256": fresh_sha,
                }
            ],
        }
        cat = ss.parse_catalog_payload(payload)
        item = cat.items[0]
        self.assertEqual(item.thumb_sha256, fresh_sha)

        # Pre-seed stale cached thumbnail on disk
        cached_path = ss.store_thumbs_dir() / "vvana_epoque59.jpg"
        cached_path.write_bytes(stale_bytes)

        requested_urls: list[str] = []

        class _FakeResp:
            def __init__(self, body: bytes):
                self._body = body

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        def _fake_urlopen(req, timeout=8.0):
            url = req.full_url
            requested_urls.append(url)
            if "cdn.example.com" in url:
                return _FakeResp(stale_bytes)
            return _FakeResp(fresh_bytes)

        with patch("core.skin_store.urllib.request.urlopen", side_effect=_fake_urlopen):
            out = ss.download_thumbnail(item, use_mirror=False)

        self.assertEqual(out, cached_path)
        self.assertEqual(cached_path.read_bytes(), fresh_bytes)
        self.assertEqual(len(requested_urls), 2)

        # Subsequent call with matching hash must hit disk cache with zero network requests!
        with patch("core.skin_store.urllib.request.urlopen", side_effect=AssertionError("should use cache")):
            out2 = ss.download_thumbnail(item, use_mirror=False)
        self.assertEqual(out2, cached_path)

    def test_skin_store_dialog_multi_select_and_cancel(self) -> None:
        """SkinStoreDialog supports entering multi-select, selecting/deselecting downloadable cards,
        canceling multi-select, and batch-enqueuing selected packs."""
        from unittest.mock import patch
        import customtkinter as ctk
        from core.skin_store import StoreCatalog, StoreSkinItem
        from ui.skin_store_dialog import SkinStoreDialog

        item_installed = StoreSkinItem(
            pack_id="pack.installed",
            slug="vanessa_ines",
            name="伊内丝",
            operator="伊内丝",
            skin_subtitle="燃烧天穹下",
            display_name="伊内丝 · 燃烧天穹下",
            series="测试",
            version="1.0.0",
            asset_name="ines.zip",
            download_url="https://example.com/ines.zip",
            sha256="1" * 64,
            size=10 * 1024 * 1024,
            thumb_url="",
            thumb_fallback_url="",
        )
        item_avail = StoreSkinItem(
            pack_id="pack.avail",
            slug="vvana_epoque59",
            name="薇薇安娜",
            operator="薇薇安娜",
            skin_subtitle="还愿礼",
            display_name="薇薇安娜 · 还愿礼",
            series="测试",
            version="1.0.0",
            asset_name="vvana.zip",
            download_url="https://example.com/vvana.zip",
            sha256="2" * 64,
            size=20 * 1024 * 1024,
            thumb_url="",
            thumb_fallback_url="",
        )
        item_update = StoreSkinItem(
            pack_id="pack.update",
            slug="talulah_e2",
            name="塔露拉",
            operator="塔露拉",
            skin_subtitle="精二动态",
            display_name="塔露拉 · 精二动态",
            series="测试",
            version="1.0.0",
            asset_name="talulah.zip",
            download_url="https://example.com/talulah.zip",
            sha256="3" * 64,
            size=30 * 1024 * 1024,
            thumb_url="",
            thumb_fallback_url="",
        )
        catalog = StoreCatalog(
            catalog_name="测试库",
            repo="Kienan-Mengxi/bazaar-skin-packs",
            release_tag="skins-v2",
            updated_at_utc="2026-12-16T08:00:00Z",
            items=(item_installed, item_avail, item_update),
        )

        root = ctk.CTk()
        root.withdraw()
        enqueued: list[str] = []
        try:
            with (
                patch.object(SkinStoreDialog, "_refresh_catalog_async", lambda self: None),
                patch.object(SkinStoreDialog, "_start_thumb_loader", lambda self, _items: None),
                patch.object(
                    self.service,
                    "get_local_pack_hashes",
                    return_value={"pack.installed": "1" * 64, "pack.update": "9" * 64},
                ),
            ):
                dlg = SkinStoreDialog(root, self.service)
                dlg.withdraw()
                dlg._on_catalog_loaded(catalog)

                # 1. Enter multi-select mode
                self.assertFalse(dlg._multi_select_mode)
                dlg._toggle_multi_select_mode()
                self.assertTrue(dlg._multi_select_mode)
                self.assertEqual(dlg.btn_multi_select.cget("text"), "取消多选")
                self.assertEqual(dlg.btn_download_selected.cget("state"), "disabled")

                # 2. Clicking installed card does not select it; clicking available & update toggles selection
                dlg._on_card_action(item_installed)
                self.assertNotIn("pack.installed", dlg._selected_ids)
                dlg._on_card_action(item_avail)
                self.assertIn("pack.avail", dlg._selected_ids)
                self.assertEqual(dlg.btn_download_selected.cget("text"), "↓ 下载所选（1）")
                self.assertEqual(dlg.btn_download_selected.cget("state"), "normal")

                # 3. Select all downloadable picks both available + update, never installed
                dlg._select_all_downloadable()
                self.assertEqual(dlg._selected_ids, {"pack.avail", "pack.update"})
                self.assertEqual(dlg.btn_download_selected.cget("text"), "↓ 下载所选（2）")

                # 4. Cancel multi-select clears selection and exits cleanly
                dlg._exit_multi_select()
                self.assertFalse(dlg._multi_select_mode)
                self.assertEqual(dlg._selected_ids, set())
                self.assertEqual(dlg.btn_multi_select.cget("text"), "多选下载")
                self.assertEqual(dlg._cards_by_id["pack.avail"]["btn"].cget("text"), "↓ 下载并导入")
                self.assertEqual(dlg._cards_by_id["pack.update"]["btn"].cget("text"), "↑ 更新皮肤")

                # 4b. Single-card update click prompts whether to preserve settings; cancel aborts
                single_calls: list[tuple[str, bool]] = []
                with (
                    patch.object(dlg, "_ask_update_preserve_settings", return_value=None) as mock_ask,
                    patch.object(
                        dlg,
                        "_enqueue_download",
                        side_effect=lambda it, preserve_user_settings=True: single_calls.append(
                            (it.pack_id, preserve_user_settings)
                        ),
                    ),
                ):
                    dlg._on_card_action(item_update)
                    self.assertEqual(mock_ask.call_count, 1)
                    self.assertEqual(single_calls, [])

                with (
                    patch.object(dlg, "_ask_update_preserve_settings", return_value=False) as mock_ask,
                    patch.object(
                        dlg,
                        "_enqueue_download",
                        side_effect=lambda it, preserve_user_settings=True: single_calls.append(
                            (it.pack_id, preserve_user_settings)
                        ),
                    ),
                ):
                    dlg._on_card_action(item_update)
                    self.assertEqual(mock_ask.call_count, 1)
                    self.assertEqual(single_calls, [("pack.update", False)])

                # 4c. Brand-new skin card download does NOT prompt preserve-settings
                single_calls.clear()
                with (
                    patch.object(dlg, "_ask_update_preserve_settings", return_value=False) as mock_ask,
                    patch.object(
                        dlg,
                        "_enqueue_download",
                        side_effect=lambda it, preserve_user_settings=True: single_calls.append(
                            (it.pack_id, preserve_user_settings)
                        ),
                    ),
                ):
                    dlg._on_card_action(item_avail)
                    self.assertEqual(mock_ask.call_count, 0)
                    self.assertEqual(single_calls, [("pack.avail", True)])

                # 5. Re-enter, select both, cancel keeps selection; confirm triggers batch download with choice
                dlg._enter_multi_select()
                dlg._on_card_surface_click(item_update)
                dlg._on_card_surface_click(item_avail)
                with (
                    patch.object(dlg, "_ask_update_preserve_settings", return_value=None),
                    patch.object(
                        dlg,
                        "_enqueue_download",
                        side_effect=lambda it, preserve_user_settings=True: enqueued.append(
                            (it.pack_id, preserve_user_settings)
                        ),
                    ),
                ):
                    dlg._download_selected()
                self.assertTrue(dlg._multi_select_mode)
                self.assertEqual(enqueued, [])

                with (
                    patch.object(dlg, "_ask_update_preserve_settings", return_value=False),
                    patch.object(
                        dlg,
                        "_enqueue_download",
                        side_effect=lambda it, preserve_user_settings=True: enqueued.append(
                            (it.pack_id, preserve_user_settings)
                        ),
                    ),
                ):
                    dlg._download_selected()

                self.assertFalse(dlg._multi_select_mode)
                self.assertEqual(dlg._selected_ids, set())
                self.assertEqual(enqueued, [("pack.avail", False), ("pack.update", False)])
                dlg.destroy()

                # 6. Verify StoreDownloadManager forwards preserve_user_settings to download_and_import_fn
                import threading
                from core.skin_store import StoreDownloadManager

                seen_preserve: list[tuple[str, bool]] = []
                done_ev = threading.Event()

                def _capture_dl(item, *, use_mirror=True, progress_cb=None, cancel_event=None, preserve_user_settings=True):
                    seen_preserve.append((item.pack_id, preserve_user_settings))
                    if len(seen_preserve) >= 2:
                        done_ev.set()

                dm = StoreDownloadManager(_capture_dl, use_mirror_fn=lambda: True)
                dm.enqueue(item_update, preserve_user_settings=False)
                dm.enqueue(item_avail, preserve_user_settings=True)
                self.assertTrue(done_ev.wait(timeout=3.0))
                self.assertEqual(seen_preserve, [("pack.update", False), ("pack.avail", True)])
        finally:
            root.destroy()

        # 7. Verify count_outdated_local_skins & main-window red dot badge on btn_skin_store
        import app as app_mod
        from core.skin_store import count_outdated_local_skins

        self.assertEqual(count_outdated_local_skins(catalog, {}), 0)
        self.assertEqual(
            count_outdated_local_skins(
                catalog,
                {"pack.installed": "1" * 64, "pack.update": "3" * 64},
            ),
            0,
        )
        self.assertEqual(
            count_outdated_local_skins(
                catalog,
                {"PACK.INSTALLED": "1" * 64, "PACK.UPDATE": "9" * 64},
            ),
            1,
        )

        win = app_mod.BazaarSkinLiteApp()
        try:
            win.withdraw()
            with patch.object(
                win.service,
                "get_local_pack_hashes",
                return_value={"pack.installed": "1" * 64, "pack.update": "9" * 64},
            ):
                win._on_store_catalog_synced(catalog)
                win.update_idletasks()
                self.assertEqual(win._store_update_count, 1)
                self.assertIs(win.btn_skin_store.cget("image"), win._store_red_dot_img)

            # Once local skin is updated to match remote SHA-256, red dot clears automatically
            with patch.object(
                win.service,
                "get_local_pack_hashes",
                return_value={"pack.installed": "1" * 64, "pack.update": "3" * 64},
            ):
                win._recompute_store_update_count()
                win.update_idletasks()
                self.assertEqual(win._store_update_count, 0)
                self.assertIsNone(win.btn_skin_store.cget("image"))
        finally:
            win.destroy()

    def test_skin_store_background_download_close_prompt_and_reopen(self) -> None:
        """Closing SkinStoreDialog mid-download prompts stay/background/cancel; choosing
        background closes the dialog while downloads continue and can be reattached on reopen."""
        import threading
        import time
        from unittest.mock import patch
        import customtkinter as ctk
        from core.skin_store import (
            DownloadCancelledError,
            StoreCatalog,
            StoreDownloadManager,
            StoreSkinItem,
        )
        from ui.skin_store_dialog import SkinStoreDialog

        item1 = StoreSkinItem(
            pack_id="pack.bg.1",
            slug="vvana_epoque59",
            name="薇薇安娜 · 还愿礼",
            operator="薇薇安娜",
            skin_subtitle="还愿礼",
            display_name="薇薇安娜 · 还愿礼",
            series="测试",
            version="1.0.0",
            asset_name="vvana.zip",
            download_url="https://example.com/vvana.zip",
            sha256="a" * 64,
            size=20 * 1024 * 1024,
            thumb_url="",
            thumb_fallback_url="",
        )
        item2 = StoreSkinItem(
            pack_id="pack.bg.2",
            slug="talulah_e2",
            name="塔露拉 · 精二动态",
            operator="塔露拉",
            skin_subtitle="精二动态",
            display_name="塔露拉 · 精二动态",
            series="测试",
            version="1.0.0",
            asset_name="talulah.zip",
            download_url="https://example.com/talulah.zip",
            sha256="b" * 64,
            size=30 * 1024 * 1024,
            thumb_url="",
            thumb_fallback_url="",
        )
        catalog = StoreCatalog(
            catalog_name="测试库",
            repo="Kienan-Mengxi/bazaar-skin-packs",
            release_tag="skins-v2",
            updated_at_utc="2026-12-16T08:00:00Z",
            items=(item1, item2),
        )

        started_ev = threading.Event()
        release_ev = threading.Event()
        finished_statuses: list[tuple[str, str]] = []

        def _fake_download(item, *, use_mirror=True, progress_cb=None, cancel_event=None):
            if progress_cb is not None:
                progress_cb(10 * 1024 * 1024, item.size, 5 * 1024 * 1024.0, "测试节点")
            started_ev.set()
            while not release_ev.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCancelledError("cancelled")
                release_ev.wait(0.02)

        dm = StoreDownloadManager(_fake_download, use_mirror_fn=lambda: True)
        dm.subscribe(
            lambda ev: finished_statuses.append((ev[1].pack_id, ev[2]))
            if ev[0] == "dl_done"
            else None
        )

        root = ctk.CTk()
        root.withdraw()
        bg_called = []
        try:
            with (
                patch.object(SkinStoreDialog, "_refresh_catalog_async", lambda self: None),
                patch.object(SkinStoreDialog, "_start_thumb_loader", lambda self, _items: None),
                patch.object(self.service, "get_local_pack_hashes", return_value={}),
            ):
                dlg = SkinStoreDialog(
                    root,
                    self.service,
                    download_manager=dm,
                    on_background_download=lambda: bg_called.append(True),
                )
                dlg.withdraw()
                dlg._on_catalog_loaded(catalog)

                dlg._enqueue_download(item1)
                dlg._enqueue_download(item2)
                self.assertTrue(started_ev.wait(timeout=3.0))

                # 1. Choosing "stay" keeps dialog open and download running
                with patch.object(dlg, "_ask_close_while_downloading", return_value="stay"):
                    dlg._on_close_requested()
                self.assertTrue(dlg.winfo_exists())
                self.assertTrue(dm.is_running)

                # 2. Choosing "background" closes dialog while keeping download alive!
                with patch.object(dlg, "_ask_close_while_downloading", return_value="background"):
                    dlg._on_close_requested()
                self.assertFalse(dlg.winfo_exists())
                self.assertEqual(len(bg_called), 1)
                self.assertTrue(dm.is_running)
                self.assertEqual(dm.pending_count, 2)

                # 3. Reopening a fresh dialog immediately restores live downloading + queued state!
                dlg2 = SkinStoreDialog(root, self.service, download_manager=dm)
                dlg2.withdraw()
                dlg2._on_catalog_loaded(catalog)
                self.assertEqual(dlg2._item_status(item1), "downloading")
                self.assertEqual(dlg2._item_status(item2), "queued")
                self.assertEqual(dlg2._cards_by_id[item1.pack_id]["btn"].cget("text"), "✕ 取消下载")
                self.assertIn("50%", dlg2._cards_by_id[item1.pack_id]["plbl"].cget("text"))

                # 4. Choosing "cancel" cancels active + queued downloads and closes dialog
                with patch.object(dlg2, "_ask_close_while_downloading", return_value="cancel"):
                    dlg2._on_close_requested()
                self.assertFalse(dlg2.winfo_exists())

                deadline = time.time() + 3.0
                while dm.is_running and time.time() < deadline:
                    time.sleep(0.02)
                self.assertFalse(dm.is_running)
                self.assertEqual(finished_statuses, [("pack.bg.1", "cancelled")])
        finally:
            release_ev.set()
            dm.cancel_all()
            root.destroy()

    def test_owned_skin_sync_bootstrap_without_installing_skin(self) -> None:
        """Users can enable owned-skin reading with zero custom skins installed and zero
        game bundle/catalog modifications, and NativeSkinPickerDialog transitions cleanly."""
        from unittest.mock import patch
        import customtkinter as ctk
        import bazaar_skin_manager as bsm
        from core.native_skins import NativeSkinEntry, owned_skins_snapshot_path
        from ui.native_skin_picker import NativeSkinPickerDialog

        fake_game_dir = Path(self._tmp.name) / "zero_skin_sync_game"
        (fake_game_dir / "TheBazaar_Data" / "Managed").mkdir(parents=True, exist_ok=True)
        (fake_game_dir / "TheBazaar_Data" / "StreamingAssets" / "aa").mkdir(parents=True, exist_ok=True)
        (fake_game_dir / "TheBazaar.exe").write_bytes(b"EXE")
        (fake_game_dir / "TheBazaar_Data" / "Managed" / "TheBazaarRuntime.dll").write_bytes(b"DLL")
        (fake_game_dir / "TheBazaar_Data" / "StreamingAssets" / "aa" / "catalog.hash").write_bytes(b"HASH")

        fake_game = bsm.GameInstall(
            game_dir=fake_game_dir,
            manifest=None,
            build_id="26592248",
            complete=True,
        )

        # 1. Initially runtime_ready=False, snapshot_synced=False
        with patch.object(self.service, "resolve_game", return_value=fake_game), \
             patch("core.lite_service.is_game_running", return_value=False):
            st0 = self.service.owned_skin_sync_status()
            self.assertTrue(st0["game_found"])
            self.assertFalse(st0["runtime_ready"])
            self.assertFalse(st0["snapshot_synced"])

        # 2. If game is running before bootstrap, raise friendly guidance
        with patch.object(self.service, "resolve_game", return_value=fake_game), \
             patch("core.lite_service.is_game_running", return_value=True):
            with self.assertRaises(RuntimeError) as ctx:
                self.service.enable_owned_skin_sync()
            self.assertIn("请先关闭游戏", str(ctx.exception))

        # 3. Real end-to-end bootstrap with ZERO skins installed and ZERO pre-existing BepInEx:
        #    must deploy BepInEx + runtime DLL + config + compat (no install-manifest!)
        with patch.object(self.service, "resolve_game", return_value=fake_game), \
             patch("core.lite_service.is_game_running", return_value=False):
            res = self.service.enable_owned_skin_sync()
            self.assertFalse(res["already_ready"])
            self.assertTrue(bsm.bepinex_status(fake_game_dir)["ready"])
            self.assertTrue(Path(res["plugin"]).is_file())
            self.assertTrue(Path(res["runtime_config"]).is_file())
            self.assertFalse((bsm.manager_root() / "install-manifest.json").exists())

            st1 = self.service.owned_skin_sync_status()
            self.assertTrue(st1["runtime_ready"])
            self.assertFalse(st1["snapshot_synced"])
            # Game status must still show deployed=False (no custom skin installed)
            gs = self.service.get_game_status()
            self.assertFalse(gs.deployed)

            # Repair path: if config had Enabled = false, enable_owned_skin_sync re-enables it
            cfg_path = Path(res["runtime_config"])
            cfg_path.write_text(
                cfg_path.read_text(encoding="utf-8").replace("Enabled = true", "Enabled = false"),
                encoding="utf-8",
            )
            self.assertFalse(self.service.owned_skin_sync_status()["runtime_ready"])
            res_repaired = self.service.enable_owned_skin_sync()
            self.assertFalse(res_repaired["already_ready"])
            self.assertTrue(self.service.owned_skin_sync_status()["runtime_ready"])

            # Second call is idempotent even if game is now running!
            with patch("core.lite_service.is_game_running", return_value=True):
                res2 = self.service.enable_owned_skin_sync()
                self.assertTrue(res2["already_ready"])
                self.assertTrue(res2["game_running"])

        # 4. NativeSkinPickerDialog UI state transitions: not-ready -> ready -> synced via snapshot watcher
        sample_entry = NativeSkinEntry(
            adapter_id="vanessa-skin_van_02a",
            base_adapter_id="vanessa-default",
            hero="Vanessa",
            hero_code="VAN",
            internal_name="Skin_VAN_02a",
            skin_key="Skin_VAN_02/A",
            skin_name_contains="VAN_02a",
            bundle_name="skin_van_02_assets_all.bundle",
            display_name_zh="劫掠者瓦内莎",
            display_name_en="Pillager Vanessa",
            owned=None,
        )
        root = ctk.CTk()
        root.withdraw()
        try:
            with patch.object(NativeSkinPickerDialog, "_start_thumb_worker", lambda self, extract_thumbs=True: None):
                dlg = NativeSkinPickerDialog(
                    root,
                    self.service,
                    hero="Vanessa",
                    hero_display="Vanessa",
                    multi_add=True,
                )
                dlg.withdraw()
                dlg._apply_loaded_entries(
                    [sample_entry],
                    False,
                    {"runtime_ready": False, "snapshot_mtime_ns": 0},
                )
                self.assertEqual(dlg.btn_sync_primary.cget("text"), "一键启用读取")
                self.assertIn("无需先安装皮肤", dlg.sync_status_lbl.cget("text"))

                dlg._apply_loaded_entries(
                    [sample_entry],
                    False,
                    {"runtime_ready": True, "snapshot_mtime_ns": 0},
                )
                self.assertEqual(dlg.btn_sync_primary.winfo_manager(), "")
                self.assertEqual(dlg.btn_sync_refresh.cget("text"), "刷新")
                self.assertIn("保持本软件运行时启动游戏本体", dlg.sync_status_lbl.cget("text"))

                # Simulate game writing owned-hero-skins.json -> watcher triggers reload!
                snap_path = owned_skins_snapshot_path()
                snap_path.parent.mkdir(parents=True, exist_ok=True)
                snap_path.write_text('{"schema_version":1,"owned_item_ids":[],"hero_skins":[]}\n', encoding="utf-8")
                reloaded: list[bool] = []
                with patch.object(dlg, "_reload_owned_snapshot_async", side_effect=lambda: reloaded.append(True)):
                    dlg._poll_snapshot_watch()
                self.assertEqual(reloaded, [True])
                dlg._on_close()
        finally:
            root.destroy()

    def test_external_manager_restore_and_own_sync_no_false_conflict(self) -> None:
        """1) Own read-only owned-skin sync runtime must NOT trigger external_manager_conflict.
        2) External manager conflict restores verified native bundle + catalog backups, removes
           external skin plugins/configs while preserving BepInEx core & unrelated plugins."""
        from unittest.mock import patch
        import bazaar_skin_manager as bsm

        fake_game_dir = Path(self._tmp.name) / "ext_restore_game"
        aa_dir = fake_game_dir / "TheBazaar_Data" / "StreamingAssets" / "aa"
        bundles_dir = aa_dir / "StandaloneWindows64"
        (fake_game_dir / "TheBazaar_Data" / "Managed").mkdir(parents=True, exist_ok=True)
        bundles_dir.mkdir(parents=True, exist_ok=True)
        (fake_game_dir / "TheBazaar.exe").write_bytes(b"EXE")
        (fake_game_dir / "TheBazaar_Data" / "Managed" / "TheBazaarRuntime.dll").write_bytes(b"DLL")
        (aa_dir / "catalog.hash").write_bytes(b"HASH")
        for rel in bsm.BEPINEX_REQUIRED_PATHS:
            p = fake_game_dir / Path(rel)
            p.parent.mkdir(parents=True, exist_ok=True)
            if p.name == "doorstop_config.ini":
                p.write_text("enabled=true\ntarget_assembly=BepInEx\\core\\BepInEx.Preloader.dll\n", encoding="utf-8")
            else:
                p.write_bytes(b"BEP")

        # Unrelated user mod (e.g. BazaarPlusPlus) must NEVER be touched!
        other_mod = fake_game_dir / "BepInEx" / "plugins" / "BazaarPlusPlus" / "BazaarPlusPlus.dll"
        other_mod.parent.mkdir(parents=True, exist_ok=True)
        other_mod.write_bytes(b"OTHER_MOD")

        fake_game = bsm.GameInstall(
            game_dir=fake_game_dir,
            manifest=None,
            build_id="26592248",
            complete=True,
        )

        # Part A: Our own zero-skin owned-skin sync must NOT raise external_manager_conflict!
        with patch.object(self.service, "resolve_game", return_value=fake_game), \
             patch("core.lite_service.is_game_running", return_value=False), \
             patch.object(bsm, "ensure_bepinex", return_value={"version": "5.4.23.5", "source": "existing", "installed_by_manager": False}):
            self.service.enable_owned_skin_sync()
            gs_own = self.service.get_game_status()
            self.assertFalse(gs_own.deployed)
            self.assertFalse(gs_own.external_manager_conflict)

        # Part B: Simulate an external manager installed in another directory with backups!
        ext_root = Path(self._tmp.name) / "other_skin_manager_data"
        ext_mods = ext_root / "mods"
        ext_mgr = ext_root / "manager"
        ext_backups = ext_mgr / "native-backups"
        ext_pack = ext_mods / "ext.pack.1"
        ext_pack.mkdir(parents=True, exist_ok=True)
        ext_backups.mkdir(parents=True, exist_ok=True)
        (ext_pack / "mod.json").write_text('{"id":"ext.pack.1"}\n', encoding="utf-8")

        bundle_target = bundles_dir / "skin_van_01_assets_all.bundle"
        catalog_target = aa_dir / "catalog.bin"
        bundle_backup = ext_backups / "skin_van_01_orig.bundle"
        catalog_backup = ext_backups / "catalog_orig.bin"
        orig_bundle_bytes = b"ORIGINAL_VAN_BUNDLE_BYTES"
        patched_bundle_bytes = b"MODDED_BY_EXTERNAL_MANAGER"
        orig_cat_bytes = b"ORIGINAL_CATALOG_BYTES"
        patched_cat_bytes = b"PATCHED_CATALOG_BYTES"
        bundle_backup.write_bytes(orig_bundle_bytes)
        bundle_target.write_bytes(patched_bundle_bytes)
        catalog_backup.write_bytes(orig_cat_bytes)
        catalog_target.write_bytes(patched_cat_bytes)

        # External manager plugins & config pointing ModsRoot to ext_mods
        rt_plugin = fake_game_dir / "BepInEx" / "plugins" / "BazaarSkinManagerRuntime" / "BazaarSkinManager.Runtime.dll"
        rt_plugin.parent.mkdir(parents=True, exist_ok=True)
        rt_plugin.write_bytes(b"EXT_RUNTIME_DLL")
        trig_plugin = fake_game_dir / "BepInEx" / "plugins" / "BazaarSpineTrigger" / "BazaarSpineTrigger.dll"
        trig_plugin.parent.mkdir(parents=True, exist_ok=True)
        trig_plugin.write_bytes(b"EXT_TRIGGER_DLL")
        cfg_dir = fake_game_dir / "BepInEx" / "config"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / bsm.RUNTIME_CONFIG_FILENAME).write_text(
            f"[General]\nEnabled = true\nModsRoot = {ext_mods}\n",
            encoding="utf-8",
        )
        (cfg_dir / bsm.SPINE_TRIGGER_CONFIG_FILENAME).write_text("@active_prefixes=Skin_VAN_01a\n", encoding="utf-8")

        ext_manifest = {
            "schema_version": 4,
            "game": {"game_dir": str(fake_game_dir)},
            "plugin": {"path": str(rt_plugin)},
            "packs": [{"id": "ext.pack.1", "path": str(ext_pack)}],
            "native_patches": [
                {
                    "target": str(bundle_target),
                    "backup": str(bundle_backup),
                    "original_sha256": bsm.sha256_file(bundle_backup),
                    "patched_sha256": bsm.sha256_file(bundle_target),
                }
            ],
            "native_catalog_patch": {
                "target": str(catalog_target),
                "backup": str(catalog_backup),
                "original_sha256": bsm.sha256_file(catalog_backup),
                "patched_sha256": bsm.sha256_file(catalog_target),
            },
        }
        (ext_mgr / "install-manifest.json").write_text(json.dumps(ext_manifest), encoding="utf-8")

        with patch.object(self.service, "resolve_game", return_value=fake_game), \
             patch("core.lite_service.is_game_running", return_value=False):
            gs_ext = self.service.get_game_status()
            self.assertTrue(gs_ext.external_manager_conflict)

            info = self.service.inspect_external_manager_conflict()
            self.assertTrue(info["has_manifest"])
            self.assertEqual(info["restorable_bundles"], 1)
            self.assertTrue(info["has_catalog_backup"])

            report = self.service.restore_external_manager_skins()
            self.assertFalse(report["needs_steam_verify"])
            self.assertEqual(report["restored_bundles"], ["skin_van_01_assets_all.bundle"])
            self.assertTrue(report["restored_catalog"])
            self.assertEqual(bundle_target.read_bytes(), orig_bundle_bytes)
            self.assertEqual(catalog_target.read_bytes(), orig_cat_bytes)
            self.assertFalse(rt_plugin.exists())
            self.assertFalse(trig_plugin.exists())
            self.assertFalse(ext_pack.exists())
            self.assertFalse((ext_mgr / "install-manifest.json").exists())
            # Unrelated mod & BepInEx core MUST remain completely untouched!
            self.assertTrue(other_mod.is_file())
            self.assertTrue(bsm.bepinex_status(fake_game_dir)["ready"])

            gs_clean = self.service.get_game_status()
            self.assertFalse(gs_clean.external_manager_conflict)

    def test_incremental_deploy_skips_unchanged_and_handles_shared_bundles(self) -> None:
        """Incremental one-click install skips already-installed clean slots, only installs
        dirty/new slots, propagates co-resident shared-bundle slots, removes unassigned
        slots cleanly, and cleanly falls back on game updates."""
        import struct
        import zlib
        from unittest.mock import patch
        import bazaar_skin_manager as bsm
        import core.lite_service as cls_mod
        import lite_service as ls
        import mod_studio_core as msc
        import spine_manager_core as smc

        ines = _find_sample_spine_zip("ines")
        mlynar = _find_sample_spine_zip("mlynar")
        if ines is None or mlynar is None or ines == mlynar:
            self.skipTest("Two distinct sample ZIPs not present")

        # Build a realistic fake Steam game dir with distinct bundles for Vanessa & Mak
        fake_game_dir = Path(self._tmp.name) / "inc_game"
        fake_game_dir.mkdir(parents=True, exist_ok=True)
        (fake_game_dir / "TheBazaar.exe").write_bytes(b"FAKE_EXE_V1")
        aa_root = fake_game_dir / "TheBazaar_Data" / "StreamingAssets" / "aa"
        sa_dir = aa_root / "StandaloneWindows64"
        sa_dir.mkdir(parents=True, exist_ok=True)
        # BepInEx core ready (real files matching bepinex_status)
        (fake_game_dir / "winhttp.dll").write_bytes(b"WINHTTP")
        (fake_game_dir / "doorstop_config.ini").write_text(
            "[General]\nenabled=true\ntarget_assembly=BepInEx\\core\\BepInEx.Preloader.dll\n",
            encoding="utf-8",
        )
        core_dir = fake_game_dir / "BepInEx" / "core"
        core_dir.mkdir(parents=True, exist_ok=True)
        for dll_name in ("BepInEx.dll", "BepInEx.Preloader.dll", "0Harmony.dll"):
            (core_dir / dll_name).write_bytes(b"BEPINEX")

        van_target = smc.target_for_adapter_id("vanessa-default")
        mak_target = smc.target_for_adapter_id("mak-default")
        self.assertIsNotNone(van_target)
        self.assertIsNotNone(mak_target)
        assert van_target is not None and mak_target is not None
        van_bundle = smc._bundle_path(bsm.GameInstall(fake_game_dir, None, "26592248", True), smc._bundle_contracts(van_target)[0])
        mak_bundle = smc._bundle_path(bsm.GameInstall(fake_game_dir, None, "26592248", True), smc._bundle_contracts(mak_target)[0])
        van_bundle.parent.mkdir(parents=True, exist_ok=True)
        mak_bundle.parent.mkdir(parents=True, exist_ok=True)
        orig_van_bytes = b"ORIG_VAN_BUNDLE_BYTES_001"
        orig_mak_bytes = b"ORIG_MAK_BUNDLE_BYTES_002"
        van_bundle.write_bytes(orig_van_bytes)
        mak_bundle.write_bytes(orig_mak_bytes)

        # Build valid catalog.bin with CRC32 entries for both bundles
        van_crc = zlib.crc32(orig_van_bytes) & 0xFFFFFFFF
        mak_crc = zlib.crc32(orig_mak_bytes) & 0xFFFFFFFF
        orig_catalog_bytes = (
            b"HEADER"
            + van_bundle.name.encode("utf-8")
            + b"\x00\x00"
            + struct.pack("<I", van_crc)
            + b"MID"
            + mak_bundle.name.encode("utf-8")
            + b"\x00\x00"
            + struct.pack("<I", mak_crc)
            + b"TAIL"
        )
        catalog_path = aa_root / "catalog.bin"
        catalog_path.write_bytes(orig_catalog_bytes)

        fake_game = bsm.GameInstall(
            game_dir=fake_game_dir,
            manifest=None,
            build_id="26592248",
            complete=True,
        )

        # Import & bind 2 packs: p_van -> vanessa-default, p_mak -> mak-default
        p_van, _ = self.service.import_zip(ines, target_adapter_id="vanessa-default")
        p_mak, _ = self.service.import_zip(mlynar, target_adapter_id="mak-default")

        patched_calls: list[list[str]] = []

        def _fake_prepare_spine(
            requests, game, staging, prepared, source_override_by_target=None
        ):
            patched_calls.append([str(r.get("adapter_id")) for r in requests])
            combined = list(prepared)
            by_target = {str(item["target"]).casefold(): item for item in combined}
            norms = []
            for idx, req in enumerate(requests):
                aid = str(req["adapter_id"])
                tgt = smc.target_for_adapter_id(aid)
                assert tgt is not None
                bpath = smc._bundle_path(game, smc._bundle_contracts(tgt)[0])
                key = str(bpath).casefold()
                existing = by_target.get(key)
                if existing is not None:
                    src_bytes = Path(existing["staged"]).read_bytes()
                    orig_sha = existing["original_sha256"]
                    orig_crc = existing["original_crc32"]
                    orig_size = existing["original_size"]
                    backup = Path(existing["backup"])
                else:
                    override = (
                        (source_override_by_target or {}).get(str(bpath.resolve()).casefold())
                        or (source_override_by_target or {}).get(key)
                    )
                    src_path = Path(override) if override is not None else bpath
                    src_bytes = src_path.read_bytes()
                    orig_sha = bsm.sha256_file(src_path)
                    orig_crc = f"{zlib.crc32(src_bytes) & 0xFFFFFFFF:08x}"
                    orig_size = len(src_bytes)
                    backup = bsm.manager_root() / "native-backups" / orig_sha / bpath.name
                pl = req.get("placement") or {}
                out_bytes = src_bytes + f"|PATCH:{aid}:{pl.get('root_x_offset', 0)}".encode("utf-8")
                staged_p = staging / f"fake-spine-{idx}-{aid}-{bpath.name}"
                staged_p.write_bytes(out_bytes)
                out_sha = bsm.sha256_file(staged_p)
                out_crc = f"{zlib.crc32(out_bytes) & 0xFFFFFFFF:08x}"
                if existing is not None:
                    existing["patched_sha256"] = out_sha
                    existing["patched_crc32"] = out_crc
                    existing["patched_size"] = len(out_bytes)
                    existing["staged"] = str(staged_p)
                else:
                    entry = {
                        "slot": "spine_animation",
                        "slots": ["spine_animation"],
                        "target": str(bpath),
                        "backup": str(backup),
                        "original_sha256": orig_sha,
                        "patched_sha256": out_sha,
                        "original_crc32": orig_crc,
                        "patched_crc32": out_crc,
                        "original_size": orig_size,
                        "patched_size": len(out_bytes),
                        "staged": str(staged_p),
                        "mode": "spine_native_bundle",
                    }
                    combined.append(entry)
                    by_target[key] = entry
                norms.append({
                    "adapter_id": aid,
                    "target": dict(req.get("target") or {}),
                    "placement": dict(pl),
                    "pvp_animation": str(req.get("pvp_animation") or ""),
                    "scene_placements": dict(req.get("scene_placements") or {}),
                    "deployed_bundles": [{"target": str(bpath), "prefix": tgt.prefix, "final_scale": 1.0}],
                })
            return combined, norms

        with (
            patch.object(ls, "is_game_running", return_value=False),
            patch.object(cls_mod, "is_game_running", return_value=False),
            patch.object(self.service, "resolve_game", return_value=fake_game),
            patch.object(ls, "bepinex_status", return_value={"ready": True, "version": "5.4.23.5"}),
            patch.object(cls_mod, "bepinex_status", return_value={"ready": True, "version": "5.4.23.5"}),
            patch.object(msc, "explicit_install", return_value=fake_game),
            patch.object(bsm, "ensure_bepinex", return_value={"version": "5.4.23.5", "source": "bundled", "installed": False, "archive_sha256": "abc"}),
            patch.object(bsm, "prepare_native_patches_many", return_value=[]),
            patch.object(smc, "prepare_spine_native_patches", side_effect=_fake_prepare_spine),
            patch.object(smc, "prune_spine_bundle_cache", return_value=None),
        ):
            # 1) Initial full install of both slots
            r1 = self.service.deploy_enabled()
            self.assertFalse(r1.incremental)
            self.assertEqual(len(r1.deployed_packs), 2)
            self.assertEqual(patched_calls, [["vanessa-default"], ["mak-default"]])

            rec1 = bsm.existing_install_record()
            assert rec1 is not None
            van_mod_dir = Path(next(p["path"] for p in rec1["packs"] if "vanessa" in p["target"]["hero"].lower()))
            # Drop a sentinel inside vanessa's installed mod dir to prove it is NOT re-copied
            sentinel = van_mod_dir / ".untouched_sentinel"
            sentinel.write_text("keep", encoding="utf-8")
            van_bundle_bytes_before = van_bundle.read_bytes()

            # Simulate Windows drive-letter / path casing mismatch between install-manifest and Steam VDF
            # (e.g. "D:\Steam\..." vs "d:\steam\..."), which MUST NOT falsely trigger game-update full reinstall!
            im_path = bsm.manager_root() / "install-manifest.json"
            im_data = json.loads(im_path.read_text(encoding="utf-8"))
            im_data["game_fingerprint"]["game_dir"] = str(im_data["game_fingerprint"]["game_dir"]).swapcase()
            im_path.write_text(json.dumps(im_data), encoding="utf-8")

            # 2) Edit ONLY Mak's placement -> Mak becomes "需重装", Vanessa stays "已安装"
            self.service.save_skin_placement(p_mak.pack_id, spine={"root_x_offset": 42.0})
            plan2 = self.service.plan_deploy_slots(self.service.enabled_slot_assignments())
            self.assertTrue(plan2.incremental, f"Expected incremental, got reason={plan2.full_reinstall_reason}")
            self.assertEqual(plan2.to_install, (("mak-default", p_mak.pack_id),))
            self.assertEqual(plan2.to_skip, (("vanessa-default", p_van.pack_id),))

            patched_calls.clear()
            r2 = self.service.deploy_enabled()
            self.assertTrue(r2.incremental)
            self.assertEqual(len(r2.deployed_packs), 2)
            self.assertEqual(len(r2.updated_packs), 1)
            self.assertEqual(len(r2.skipped_packs), 1)
            # Only Mak was patched; Vanessa was completely skipped!
            self.assertEqual(patched_calls, [["mak-default"]])
            self.assertTrue(sentinel.is_file())
            self.assertEqual(van_bundle.read_bytes(), van_bundle_bytes_before)
            self.assertIn(b":42.0", mak_bundle.read_bytes())

            # Both skins remain active in install-manifest & trigger cfg
            rec2 = bsm.existing_install_record()
            assert rec2 is not None
            self.assertEqual(len(rec2["packs"]), 2)
            self.assertEqual(len(rec2["native_patches"]), 2)
            trig_cfg = (fake_game_dir / "BepInEx" / "config" / bsm.SPINE_TRIGGER_CONFIG_FILENAME).read_text(encoding="utf-8")
            self.assertIn("Skin_VAN_01a", trig_cfg)
            self.assertIn("Skin_MAK_01a", trig_cfg)

            # 3) Re-clicking install when ALL slots are clean skips everything (0 bundle patches)
            patched_calls.clear()
            r3 = self.service.deploy_enabled()
            self.assertTrue(r3.incremental)
            self.assertEqual(r3.updated_packs, [])
            self.assertEqual(len(r3.skipped_packs), 2)
            self.assertEqual(patched_calls, [])
            self.assertTrue(sentinel.is_file())

            # 4) Shared-bundle co-resident promotion: bind vanessa-skin_van_01b (shares skin_van_01_assets_all.bundle with vanessa-default)
            #    Mak (separate bundle) MUST still be skipped, while vanessa-default is promoted as co-resident!
            self.service.add_custom_skin_slot("vanessa-skin_van_01b")
            self.service.assign_pack_to_slot(p_mak.pack_id, "vanessa-skin_van_01b")
            plan4 = self.service.plan_deploy_slots(self.service.enabled_slot_assignments())
            self.assertTrue(plan4.incremental)
            self.assertEqual(plan4.to_skip, (("mak-default", p_mak.pack_id),))
            self.assertEqual(set(a for a, _ in plan4.to_install), {"vanessa-default", "vanessa-skin_van_01b"})
            self.assertIn("vanessa-default", plan4.co_resident_adapter_ids)

            patched_calls.clear()
            r4 = self.service.deploy_enabled()
            self.assertTrue(r4.incremental)
            self.assertEqual(len(r4.skipped_packs), 1)
            self.assertEqual(len(r4.updated_packs), 2)
            self.assertEqual([c[0] for c in patched_calls], ["vanessa-default", "vanessa-skin_van_01b"])

            # 5) Unassign Mak -> Vanessa slots stay untouched, Mak's bundle is restored to original & mods removed!
            self.service.unassign_slot("mak-default")
            patched_calls.clear()
            r5 = self.service.deploy_enabled()
            self.assertTrue(r5.incremental)
            self.assertEqual(r5.updated_packs, [])
            self.assertEqual(len(r5.skipped_packs), 2)
            self.assertEqual(r5.removed_count, 1)
            self.assertEqual(patched_calls, [])
            self.assertEqual(mak_bundle.read_bytes(), orig_mak_bytes)

            # 6) Full uninstall cleanly restores everything back to pristine original bytes
            bsm.uninstall()
            self.assertEqual(van_bundle.read_bytes(), orig_van_bytes)
            self.assertEqual(mak_bundle.read_bytes(), orig_mak_bytes)
            self.assertEqual(catalog_path.read_bytes(), orig_catalog_bytes)

            # 7) Button pending counter excludes already-installed clean slots
            import app as app_mod
            from types import SimpleNamespace

            p_clean = ls.PackInfo(
                pack_id="p.clean", name="Clean", version="1.0", source_hero="Vanessa",
                source_hero_display="Vanessa", source_skin="A", assigned_adapter_id="vanessa-default",
                assigned_hero="Vanessa", assigned_hero_display="Vanessa", visual_slot_count=1,
                has_spine=True, audio_route_count=0, thumbnail_path=None, workspace_dir=Path("."),
                deployed=True, deployed_hero_display="Vanessa", settings_dirty=False,
                assigned_adapter_ids=("vanessa-default",), deployed_adapter_ids=("vanessa-default",),
            )
            p_dirty = ls.PackInfo(
                pack_id="p.dirty", name="Dirty", version="1.0", source_hero="Mak",
                source_hero_display="Mak", source_skin="A", assigned_adapter_id="mak-default",
                assigned_hero="Mak", assigned_hero_display="Mak", visual_slot_count=1,
                has_spine=True, audio_route_count=0, thumbnail_path=None, workspace_dir=Path("."),
                deployed=True, deployed_hero_display="Mak", settings_dirty=True,
                assigned_adapter_ids=("mak-default",), deployed_adapter_ids=("mak-default",),
            )
            p_new = ls.PackInfo(
                pack_id="p.new", name="New", version="1.0", source_hero="Jules",
                source_hero_display="Jules", source_skin="A", assigned_adapter_id="jules-default",
                assigned_hero="Jules", assigned_hero_display="Jules", visual_slot_count=1,
                has_spine=True, audio_route_count=0, thumbnail_path=None, workspace_dir=Path("."),
                deployed=False, deployed_hero_display=None, settings_dirty=False,
                assigned_adapter_ids=("jules-default",), deployed_adapter_ids=(),
            )
            stub = SimpleNamespace(
                game_status=ls.GameStatus(
                    found=True, game_dir=fake_game_dir, build_id="26592248",
                    bepinex_ready=True, bepinex_version="5.4.23.5", deployed=True,
                    game_update_detected=False,
                ),
                packs=[p_clean, p_dirty, p_new],
            )
            # 1 clean + 1 dirty + 1 new => pending must be 2 (NOT 3!)
            pending, removed, total = app_mod.BazaarSkinLiteApp._pending_install_slot_counts(
                stub,
                [("vanessa-default", p_clean), ("mak-default", p_dirty), ("jules-default", p_new)],
            )
            self.assertEqual((pending, removed, total), (2, 0, 3))
            # Only the clean slot left (mak was unbound) => pending=0, removed=1
            pending2, removed2, total2 = app_mod.BazaarSkinLiteApp._pending_install_slot_counts(
                stub,
                [("vanessa-default", p_clean)],
            )
            self.assertEqual((pending2, removed2, total2), (0, 1, 1))

    # ---- Self-contained P0/P1/Security regression tests (zero external ZIP dependency) ----

    def _make_minimal_spine_pack_zip(
        self,
        zip_path: Path,
        pack_id: str,
        name: str,
        *,
        include_portrait_bg: bool = True,
    ) -> Path:
        """Build a tiny, valid Spine + visual skin pack ZIP entirely in-memory."""
        import io
        from PIL import Image

        buf_png = io.BytesIO()
        Image.new("RGBA", (64, 64), (120, 180, 240, 255)).save(buf_png, format="PNG")
        png_bytes = buf_png.getvalue()

        skel_json = json.dumps(
            {
                "skeleton": {"hash": "test", "spine": "4.2.43", "width": 64, "height": 64},
                "bones": [{"name": "root"}],
                "slots": [],
                "skins": [{"name": "default", "attachments": {}}],
                "animations": {"idle": {}, "Interact": {}},
            },
            indent=2,
        )
        atlas_txt = (
            "char.png\n"
            "size: 64, 64\n"
            "format: RGBA8888\n"
            "filter: Linear, Linear\n"
            "pma: true\n"
        )
        vrs = [
            {
                "slot": "portrait_gameplay",
                "direct_only": True,
                "match_mode": "exact",
                "match_names": ["Skin_VAN_01a_Portrait"],
                "file": "assets/portrait_gameplay.png",
            }
        ]
        if include_portrait_bg:
            vrs.append(
                {
                    "slot": "portrait_background",
                    "direct_only": True,
                    "match_mode": "exact",
                    "match_names": ["Skin_VAN_01a_BG"],
                    "file": "assets/portrait_background.png",
                }
            )
        manifest = {
            "schema_version": 1,
            "id": pack_id,
            "name": name,
            "version": "1.0.0",
            "enabled": True,
            "target": {
                "hero": "Vanessa",
                "skin": "Default",
                "skin_name_contains": "VAN_01",
            },
            "adapter": {"id": "vanessa-default", "version": "1.0.0"},
            "visual_replacements": vrs,
            "animation": {
                "mode": "spine",
                "files": ["animation/char.json", "animation/char.atlas", "animation/char.png"],
                "placement": {
                    "animation": "idle",
                    "root_x_offset": 0.0,
                    "root_y_offset": 300.0,
                    "scale_multiplier": 1.0,
                },
            },
        }
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("mod.json", json.dumps(manifest, indent=2))
            zf.writestr("assets/portrait_gameplay.png", png_bytes)
            if include_portrait_bg:
                zf.writestr("assets/portrait_background.png", png_bytes)
            zf.writestr("animation/char.json", skel_json)
            zf.writestr("animation/char.atlas", atlas_txt)
            zf.writestr("animation/char.png", png_bytes)
        return zip_path

    def _make_fake_zero_crc_game(self, root: Path) -> tuple[object, dict[str, Path], Path]:
        """Create a fake build-26592248+ game install using zero-CRC bundle_size catalog.bin."""
        import struct
        import bazaar_skin_manager as bsm

        gdir = root / "FakeGame"
        aa_dir = gdir / "TheBazaar_Data" / "StreamingAssets" / "aa"
        win64 = aa_dir / "StandaloneWindows64"
        win64.mkdir(parents=True, exist_ok=True)
        (gdir / "TheBazaar_Data" / "Managed").mkdir(parents=True, exist_ok=True)
        (gdir / "TheBazaar.exe").write_bytes(b"MZ" + b"\x00" * 64)
        (gdir / "TheBazaar_Data" / "Managed" / "TheBazaarRuntime.dll").write_bytes(b"DLL" * 16)
        (aa_dir / "catalog.hash").write_text("zero-crc-hash", encoding="utf-8")

        bundles = {
            "van": win64 / "skin_van_01_assets_all.bundle",
            "mak": win64 / "skin_mak_01_assets_all.bundle",
            "jul": win64 / "skin_jul_01_assets_all.bundle",
        }
        cat_parts = [b"HEADER_ZERO_CRC_"]
        for key, bpath in bundles.items():
            raw = f"ORIG_ZERO_CRC_{key}_".encode("utf-8") + (b"X" * (256 + len(key) * 10))
            bpath.write_bytes(raw)
            hbytes = b"0123456789abcdef"
            # Layout expected by catalog_patcher zero-CRC mode:
            # bundle_name + [u32 hash_len][hash bytes][u32 type_off][u32 hash_off][u32 crc=0][u32 bundle_size]
            cat_parts.append(bpath.name.encode("utf-8"))
            cat_parts.append(struct.pack("<I", len(hbytes)) + hbytes)
            cat_parts.append(struct.pack("<4I", 1, 2, 0, len(raw)))
            cat_parts.append(b"__SEP__")
        cat_path = aa_dir / "catalog.bin"
        cat_path.write_bytes(b"".join(cat_parts))

        fake_game = bsm.explicit_install(gdir)
        return fake_game, bundles, cat_path

    def test_p0_incremental_atomic_rollback_and_catalog_failure_fallback(self) -> None:
        """P0-1 + zero-CRC incremental: mid-commit error restores exact pre-incremental bytes;
        catalog staging error falls back cleanly without mutating live files or deleting backup."""
        import struct
        import zlib
        from unittest.mock import patch
        import bazaar_skin_manager as bsm
        import core.lite_service as cls_mod
        import lite_service as ls
        import mod_studio_core as msc
        import spine_manager_core as smc

        fake_game, bundles, cat_path = self._make_fake_zero_crc_game(self.tmp_path)
        z1 = self._make_minimal_spine_pack_zip(self.tmp_path / "p1.zip", "p.one", "Skin One")
        z2 = self._make_minimal_spine_pack_zip(self.tmp_path / "p2.zip", "p.two", "Skin Two")
        p1, _ = self.service.import_zip(z1, target_adapter_id="vanessa-default")
        p2, _ = self.service.import_zip(z2, target_adapter_id="mak-default")

        def _fake_prepare_spine(requests, game, staging, prepared, source_override_by_target=None):
            combined = list(prepared)
            by_target = {str(item["target"]).casefold(): item for item in combined}
            norms = []
            for idx, req in enumerate(requests):
                aid = str(req["adapter_id"])
                tgt = smc.target_for_adapter_id(aid)
                assert tgt is not None
                bpath = smc._bundle_path(game, smc._bundle_contracts(tgt)[0])
                key = str(bpath).casefold()
                override = (
                    (source_override_by_target or {}).get(str(bpath.resolve()).casefold())
                    or (source_override_by_target or {}).get(key)
                )
                src_path = Path(override) if override is not None else bpath
                src_bytes = src_path.read_bytes()
                orig_sha = bsm.sha256_file(src_path)
                orig_crc = f"{zlib.crc32(src_bytes) & 0xFFFFFFFF:08x}"
                orig_size = len(src_bytes)
                backup = bsm.manager_root() / "native-backups" / orig_sha / bpath.name
                pl = req.get("placement") or {}
                out_bytes = src_bytes + f"|P:{aid}:{pl.get('root_x_offset', 0)}".encode("utf-8")
                staged_p = staging / f"sp-{idx}-{aid}-{bpath.name}"
                staged_p.write_bytes(out_bytes)
                entry = {
                    "slot": "spine_animation",
                    "slots": ["spine_animation"],
                    "target": str(bpath),
                    "backup": str(backup),
                    "original_sha256": orig_sha,
                    "patched_sha256": bsm.sha256_file(staged_p),
                    "original_crc32": orig_crc,
                    "patched_crc32": f"{zlib.crc32(out_bytes) & 0xFFFFFFFF:08x}",
                    "original_size": orig_size,
                    "patched_size": len(out_bytes),
                    "staged": str(staged_p),
                    "mode": "spine_native_bundle",
                }
                combined.append(entry)
                by_target[key] = entry
                norms.append({
                    "adapter_id": aid,
                    "target": dict(req.get("target") or {}),
                    "placement": dict(pl),
                    "pvp_animation": str(req.get("pvp_animation") or ""),
                    "scene_placements": dict(req.get("scene_placements") or {}),
                    "deployed_bundles": [{"target": str(bpath), "prefix": tgt.prefix, "final_scale": 1.0}],
                })
            return combined, norms

        with (
            patch.object(ls, "is_game_running", return_value=False),
            patch.object(cls_mod, "is_game_running", return_value=False),
            patch.object(self.service, "resolve_game", return_value=fake_game),
            patch.object(ls, "bepinex_status", return_value={"ready": True, "version": "5.4.23.5"}),
            patch.object(cls_mod, "bepinex_status", return_value={"ready": True, "version": "5.4.23.5"}),
            patch.object(msc, "explicit_install", return_value=fake_game),
            patch.object(bsm, "ensure_bepinex", return_value={"version": "5.4.23.5", "source": "bundled", "installed": False, "archive_sha256": "abc"}),
            patch.object(bsm, "prepare_native_patches_many", return_value=[]),
            patch.object(smc, "prepare_spine_native_patches", side_effect=_fake_prepare_spine),
        ):
            # 1) Initial deploy under zero-CRC mode
            self.service.deploy_slots([("vanessa-default", p1.pack_id), ("mak-default", p2.pack_id)])
            pre_cat = cat_path.read_bytes()
            pre_van = bundles["van"].read_bytes()
            pre_mak = bundles["mak"].read_bytes()
            rec1 = bsm.existing_install_record()
            self.assertIsNotNone(rec1)
            self.assertEqual(rec1["native_catalog_patch"]["entries"][0]["mode"], "zero_crc_bundle_size")

            # 2) Modify Mak & inject a mid-commit failure during sync_spine_trigger_plugin
            self.service.save_skin_placement(
                p2.pack_id,
                spine={"animation": "idle", "root_x_offset": 42.0, "root_y_offset": 300.0, "scale_multiplier": 1.0},
            )
            with patch.object(bsm, "sync_spine_trigger_plugin", side_effect=RuntimeError("simulated mid-commit crash")):
                with self.assertRaises(RuntimeError):
                    self.service.deploy_slots([("vanessa-default", p1.pack_id), ("mak-default", p2.pack_id)])

            # Exact pre-incremental bytes MUST be preserved for catalog.bin, Vanessa AND Mak!
            self.assertEqual(cat_path.read_bytes(), pre_cat)
            self.assertEqual(bundles["van"].read_bytes(), pre_van)
            self.assertEqual(bundles["mak"].read_bytes(), pre_mak)
            # Backup of catalog.bin MUST still exist!
            self.assertTrue(Path(rec1["native_catalog_patch"]["backup"]).is_file())

            # 3) Incremental zero-CRC deploy succeeds cleanly on retry, updating Mak while keeping Vanessa
            res_inc = self.service.deploy_slots([("vanessa-default", p1.pack_id), ("mak-default", p2.pack_id)])
            self.assertTrue(res_inc.incremental)
            self.assertEqual(len(res_inc.updated_packs), 1)
            self.assertEqual(len(res_inc.skipped_packs), 1)
            self.assertEqual(bundles["van"].read_bytes(), pre_van)
            self.assertIn(b"|P:mak-default:42.0", bundles["mak"].read_bytes())
            # Verify catalog.bin encodes the updated patched size for Mak AND preserved size for Vanessa
            cat_after = cat_path.read_bytes()
            self.assertIn(struct.pack("<I", len(bundles["van"].read_bytes())), cat_after)
            self.assertIn(struct.pack("<I", len(bundles["mak"].read_bytes())), cat_after)

            # 4) Catalog staging failure in incremental mode raises IncrementalFallbackError & falls back cleanly
            self.service.save_skin_placement(
                p2.pack_id,
                spine={"animation": "idle", "root_x_offset": 99.0, "root_y_offset": 300.0, "scale_multiplier": 1.0},
            )
            real_prep_cat = bsm.prepare_native_catalog_patch
            call_count = {"n": 0}

            def _fail_first_cat(*args, **kwargs):
                call_count["n"] += 1
                if call_count["n"] == 1:
                    raise RuntimeError("transient catalog contract failure")
                return real_prep_cat(*args, **kwargs)

            with patch.object(bsm, "prepare_native_catalog_patch", side_effect=_fail_first_cat):
                res_fb = self.service.deploy_slots([("vanessa-default", p1.pack_id), ("mak-default", p2.pack_id)])
            self.assertFalse(res_fb.incremental)
            self.assertEqual(call_count["n"], 2)
            self.assertIn(b"|P:mak-default:99.0", bundles["mak"].read_bytes())

    def test_p0_steam_verify_reset_triggers_full_fallback(self) -> None:
        """P0-2: After Steam Verify Integrity resets catalog.bin / kept bundle to original bytes
        without changing TheBazaar.exe or catalog.hash, incremental deploy MUST detect reset
        and perform a full reinstall rather than corrupting catalog.bin."""
        import zlib
        from unittest.mock import patch
        import bazaar_skin_manager as bsm
        import core.lite_service as cls_mod
        import lite_service as ls
        import mod_studio_core as msc
        import spine_manager_core as smc

        fake_game, bundles, cat_path = self._make_fake_zero_crc_game(self.tmp_path)
        orig_cat = cat_path.read_bytes()
        orig_van = bundles["van"].read_bytes()
        orig_mak = bundles["mak"].read_bytes()
        z1 = self._make_minimal_spine_pack_zip(self.tmp_path / "sv1.zip", "sv.one", "SV One")
        z2 = self._make_minimal_spine_pack_zip(self.tmp_path / "sv2.zip", "sv.two", "SV Two")
        p1, _ = self.service.import_zip(z1, target_adapter_id="vanessa-default")
        p2, _ = self.service.import_zip(z2, target_adapter_id="mak-default")

        def _fake_prepare_spine(requests, game, staging, prepared, source_override_by_target=None):
            combined = list(prepared)
            norms = []
            for idx, req in enumerate(requests):
                aid = str(req["adapter_id"])
                tgt = smc.target_for_adapter_id(aid)
                bpath = smc._bundle_path(game, smc._bundle_contracts(tgt)[0])
                override = (source_override_by_target or {}).get(str(bpath.resolve()).casefold())
                src_path = Path(override) if override is not None else bpath
                src_bytes = src_path.read_bytes()
                orig_sha = bsm.sha256_file(src_path)
                backup = bsm.manager_root() / "native-backups" / orig_sha / bpath.name
                out_bytes = src_bytes + f"|SV:{aid}".encode("utf-8")
                staged_p = staging / f"sv-{idx}-{aid}.bundle"
                staged_p.write_bytes(out_bytes)
                combined.append({
                    "slot": "spine_animation",
                    "slots": ["spine_animation"],
                    "target": str(bpath),
                    "backup": str(backup),
                    "original_sha256": orig_sha,
                    "patched_sha256": bsm.sha256_file(staged_p),
                    "original_crc32": f"{zlib.crc32(src_bytes) & 0xFFFFFFFF:08x}",
                    "patched_crc32": f"{zlib.crc32(out_bytes) & 0xFFFFFFFF:08x}",
                    "original_size": len(src_bytes),
                    "patched_size": len(out_bytes),
                    "staged": str(staged_p),
                    "mode": "spine_native_bundle",
                })
                norms.append({
                    "adapter_id": aid,
                    "target": dict(req.get("target") or {}),
                    "placement": dict(req.get("placement") or {}),
                    "deployed_bundles": [{"target": str(bpath), "prefix": tgt.prefix, "final_scale": 1.0}],
                })
            return combined, norms

        with (
            patch.object(ls, "is_game_running", return_value=False),
            patch.object(cls_mod, "is_game_running", return_value=False),
            patch.object(self.service, "resolve_game", return_value=fake_game),
            patch.object(ls, "bepinex_status", return_value={"ready": True, "version": "5.4.23.5"}),
            patch.object(cls_mod, "bepinex_status", return_value={"ready": True, "version": "5.4.23.5"}),
            patch.object(msc, "explicit_install", return_value=fake_game),
            patch.object(bsm, "ensure_bepinex", return_value={"version": "5.4.23.5", "source": "bundled", "installed": False, "archive_sha256": "abc"}),
            patch.object(bsm, "prepare_native_patches_many", return_value=[]),
            patch.object(smc, "prepare_spine_native_patches", side_effect=_fake_prepare_spine),
        ):
            self.service.deploy_slots([("vanessa-default", p1.pack_id), ("mak-default", p2.pack_id)])
            self.assertNotEqual(bundles["van"].read_bytes(), orig_van)

            # Simulate Steam Verify Integrity restoring catalog.bin + bundles back to original
            cat_path.write_bytes(orig_cat)
            bundles["van"].write_bytes(orig_van)
            bundles["mak"].write_bytes(orig_mak)

            plan = self.service.plan_deploy_slots([("vanessa-default", p1.pack_id), ("mak-default", p2.pack_id)])
            self.assertFalse(plan.incremental)
            res = self.service.deploy_slots([("vanessa-default", p1.pack_id), ("mak-default", p2.pack_id)])
            self.assertFalse(res.incremental)
            # Both bundles MUST be re-patched on disk (not left unpatched!)
            self.assertIn(b"|SV:vanessa-default", bundles["van"].read_bytes())
            self.assertIn(b"|SV:mak-default", bundles["mak"].read_bytes())

    def test_p0_live_synced_scene_and_pvp_survive_incremental_deploy(self) -> None:
        """P0-3: Live-synced 5-scene offsets & PvP animation must survive a subsequent
        incremental deploy of another hero."""
        import zlib
        from unittest.mock import patch
        import bazaar_skin_manager as bsm
        import core.lite_service as cls_mod
        import lite_service as ls
        import mod_studio_core as msc
        import spine_manager_core as smc

        fake_game, bundles, _cat = self._make_fake_zero_crc_game(self.tmp_path)
        z1 = self._make_minimal_spine_pack_zip(self.tmp_path / "ls1.zip", "ls.one", "LS One")
        z2 = self._make_minimal_spine_pack_zip(self.tmp_path / "ls2.zip", "ls.two", "LS Two")
        p1, _ = self.service.import_zip(z1, target_adapter_id="vanessa-default")
        p2, _ = self.service.import_zip(z2, target_adapter_id="mak-default")

        def _fake_prepare_spine(requests, game, staging, prepared, source_override_by_target=None):
            combined = list(prepared)
            norms = []
            for idx, req in enumerate(requests):
                aid = str(req["adapter_id"])
                tgt = smc.target_for_adapter_id(aid)
                bpath = smc._bundle_path(game, smc._bundle_contracts(tgt)[0])
                override = (source_override_by_target or {}).get(str(bpath.resolve()).casefold())
                src_path = Path(override) if override is not None else bpath
                src_bytes = src_path.read_bytes()
                orig_sha = bsm.sha256_file(src_path)
                backup = bsm.manager_root() / "native-backups" / orig_sha / bpath.name
                out_bytes = src_bytes + f"|LS:{aid}".encode("utf-8")
                staged_p = staging / f"ls-{idx}-{aid}.bundle"
                staged_p.write_bytes(out_bytes)
                combined.append({
                    "slot": "spine_animation",
                    "slots": ["spine_animation"],
                    "target": str(bpath),
                    "backup": str(backup),
                    "original_sha256": orig_sha,
                    "patched_sha256": bsm.sha256_file(staged_p),
                    "original_crc32": f"{zlib.crc32(src_bytes) & 0xFFFFFFFF:08x}",
                    "patched_crc32": f"{zlib.crc32(out_bytes) & 0xFFFFFFFF:08x}",
                    "original_size": len(src_bytes),
                    "patched_size": len(out_bytes),
                    "staged": str(staged_p),
                    "mode": "spine_native_bundle",
                })
                norms.append({
                    "adapter_id": aid,
                    "target": dict(req.get("target") or {}, prefix=tgt.prefix),
                    "placement": dict(req.get("placement") or {}),
                    "pvp_animation": str(req.get("pvp_animation") or ""),
                    "scene_placements": dict(req.get("scene_placements") or {}),
                    "deployed_bundles": [{"target": str(bpath), "prefix": tgt.prefix, "final_scale": 1.0}],
                })
            return combined, norms

        with (
            patch.object(ls, "is_game_running", return_value=False),
            patch.object(cls_mod, "is_game_running", return_value=False),
            patch.object(self.service, "resolve_game", return_value=fake_game),
            patch.object(ls, "bepinex_status", return_value={"ready": True, "version": "5.4.23.5"}),
            patch.object(cls_mod, "bepinex_status", return_value={"ready": True, "version": "5.4.23.5"}),
            patch.object(msc, "explicit_install", return_value=fake_game),
            patch.object(bsm, "ensure_bepinex", return_value={"version": "5.4.23.5", "source": "bundled", "installed": False, "archive_sha256": "abc"}),
            patch.object(bsm, "prepare_native_patches_many", return_value=[]),
            patch.object(smc, "prepare_spine_native_patches", side_effect=_fake_prepare_spine),
        ):
            # 1) Deploy Vanessa only
            self.service.deploy_slots([("vanessa-default", p1.pack_id)])

            # 2) Live-sync PvpScreen offset & PvP entrance animation on Vanessa (no reinstall needed)
            saved = self.service.save_skin_placement(
                p1.pack_id,
                spine={
                    "animation": "idle",
                    "pvp_animation": "Interact",
                    "root_x_offset": 0.0,
                    "root_y_offset": 300.0,
                    "scale_multiplier": 1.0,
                },
                scene_placements={"PvpScreen": {"offset_x": 77.0, "offset_y": -33.0, "scale_multiplier": 1.25}},
            )
            self.assertFalse(saved["requires_reinstall"])

            # 3) Incrementally deploy Mak (Vanessa must be skipped as clean!)
            res = self.service.deploy_slots([("vanessa-default", p1.pack_id), ("mak-default", p2.pack_id)])
            self.assertTrue(res.incremental)
            self.assertEqual(len(res.skipped_packs), 1)
            self.assertEqual(len(res.updated_packs), 1)

            cfg_path = (
                fake_game.game_dir
                / "BepInEx"
                / "config"
                / bsm.SPINE_TRIGGER_CONFIG_FILENAME
            )
            cfg_text = cfg_path.read_text(encoding="utf-8")
            self.assertIn("Skin_VAN_01a=Interact", cfg_text)
            self.assertIn("@scene.Skin_VAN_01a.PvpScreen=77.0,-33.0,1.250", cfg_text)

    def test_p0_portrait_background_visual_slots_and_delete_reimport_dirty(self) -> None:
        """P0-4 + P1-8: save_portrait_background on a pack without portrait_background persists
        into visual_slots & survives build_pack(); deleting a deployed pack still reports removed=1."""
        from types import SimpleNamespace
        from PIL import Image
        import app as app_mod
        import lite_service as ls
        from mod_studio_core import StudioWorkspace

        # 1) Pack with NO portrait_background originally
        z_nobg = self._make_minimal_spine_pack_zip(
            self.tmp_path / "nobg.zip",
            "nobg.pack",
            "NoBG Pack",
            include_portrait_bg=False,
        )
        p_info, _ = self.service.import_zip(z_nobg, target_adapter_id="vanessa-default")
        ws = StudioWorkspace.load(p_info.workspace_dir)
        self.assertIsNone(ws.visual_path("portrait_background"))

        bg_src = self.tmp_path / "custom_bg.png"
        Image.new("RGB", (512, 512), (40, 80, 120)).save(bg_src, format="PNG")
        self.service.save_portrait_background(p_info.pack_id, bg_src)

        ws2 = StudioWorkspace.load(p_info.workspace_dir)
        self.assertNotIn("sources", ws2.state)
        self.assertEqual(
            (ws2.state.get("visual_slots") or {}).get("portrait_background"),
            "assets/portrait_background.png",
        )
        self.assertIsNotNone(ws2.visual_path("portrait_background"))
        # Calling build_pack() MUST retain portrait_background in mod.json and bytes in asset-index.json
        ws2.build_pack()
        mod_data = json.loads((ws2.directory / "mod.json").read_text(encoding="utf-8"))
        self.assertTrue(
            any(v.get("slot") == "portrait_background" for v in (mod_data.get("visual_replacements") or []))
        )
        idx_data = json.loads((ws2.directory / "asset-index.json").read_text(encoding="utf-8"))
        self.assertIn("bytes", idx_data["files"]["assets/portrait_background.png"])

        # 2) UI pending count after deleting a deployed pack (absent from self.packs, present in GameStatus)
        p_clean = ls.PackInfo(
            pack_id="p.clean", name="Clean", version="1.0", source_hero="Vanessa",
            source_hero_display="Vanessa", source_skin="A", assigned_adapter_id="vanessa-default",
            assigned_hero="Vanessa", assigned_hero_display="Vanessa", visual_slot_count=1,
            has_spine=True, audio_route_count=0, thumbnail_path=None, workspace_dir=Path("."),
            deployed=True, deployed_hero_display="Vanessa", settings_dirty=False,
            assigned_adapter_ids=("vanessa-default",), deployed_adapter_ids=("vanessa-default",),
        )
        stub = SimpleNamespace(
            game_status=ls.GameStatus(
                found=True,
                game_dir=self.tmp_path,
                build_id="26592248",
                bepinex_ready=True,
                bepinex_version="5.4.23.5",
                deployed=True,
                deployed_adapter_ids=("vanessa-default", "mak-default"),
                deployed_game_dir_changed=False,
                game_update_detected=False,
            ),
            packs=[p_clean],  # mak-default pack was deleted from library!
        )
        pending, removed, total = app_mod.BazaarSkinLiteApp._pending_install_slot_counts(
            stub, [("vanessa-default", p_clean)]
        )
        self.assertEqual((pending, removed, total), (0, 1, 1))

        # Switching game dir must force full install count
        stub_dir_changed = SimpleNamespace(
            game_status=ls.GameStatus(
                found=True,
                game_dir=self.tmp_path,
                build_id="26592248",
                bepinex_ready=True,
                bepinex_version="5.4.23.5",
                deployed=True,
                deployed_adapter_ids=("vanessa-default",),
                deployed_game_dir_changed=True,
                game_update_detected=False,
            ),
            packs=[p_clean],
        )
        self.assertEqual(
            app_mod.BazaarSkinLiteApp._pending_install_slot_counts(
                stub_dir_changed, [("vanessa-default", p_clean)]
            ),
            (1, 0, 1),
        )

    def test_security_url_validation_updater_sha256_and_streaming_zip_bomb(self) -> None:
        """Security P1/P2: reject file:// URLs, untrusted updater hosts, missing updater SHA-256,
        Start-Process outside if ($replaced), and symlink/zip-bomb archives."""
        import stat
        from unittest.mock import patch
        import core.skin_store as store
        import core.updater as upd
        import mod_studio_core as msc
        import spine_manager_core as smc

        # 1) Block file:// & ftp:// in skin_store
        with self.assertRaises(ValueError):
            store._validate_http_url("file:///C:/Windows/win.ini")
        with self.assertRaises(ValueError):
            store._validate_http_url("ftp://example.com/a.zip")
        self.assertEqual(
            store._validate_http_url("https://github.com/org/repo/releases/download/v1/a.zip"),
            "https://github.com/org/repo/releases/download/v1/a.zip",
        )

        # 2) Block untrusted download hosts & missing SHA-256 in updater
        with self.assertRaises(RuntimeError):
            upd._validate_release_url("https://evil.example.com/BazaarSkinManagerLite.exe")
        with self.assertRaises(RuntimeError):
            upd._validate_release_url("file:///C:/evil.exe")
        bad_html = '<a href="https://evil.example.com/releases/download/v9/BazaarSkinManagerLite.exe">x</a>'
        self.assertEqual(upd.parse_expanded_assets_html(bad_html), (None, None, 0))

        no_sha_info = upd.ReleaseUpdateInfo(
            tag_name="v9.9.9",
            version="9.9.9",
            title="Test",
            body="",
            html_url="https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases/tag/v9.9.9",
            asset_name="BazaarSkinManagerLite-v9.9.9.exe",
            download_url="https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases/download/v9.9.9/BazaarSkinManagerLite-v9.9.9.exe",
            asset_size=1024,
            expected_sha256=None,
            is_newer=True,
        )
        with self.assertRaises(RuntimeError):
            upd.download_release_exe(no_sha_info)

        # 3) Verify Start-Process is strictly INSIDE `if ($replaced)` block
        fake_src = self.tmp_path / "new.exe"
        fake_dst = self.tmp_path / "BazaarSkinManagerLite-v9.9.9.exe"
        fake_src.write_bytes(b"MZ" + b"\x00" * 64)
        with patch.object(upd.subprocess, "Popen") as mock_popen:
            ps_path = upd.launch_self_replace_updater(
                fake_src,
                target_exe_override=fake_dst,
                wait_pids_override=[999999],
                relaunch=True,
                new_version="9.9.9",
            )
            self.assertTrue(mock_popen.called)
        ps_text = ps_path.read_text(encoding="utf-8-sig")
        idx_if = ps_text.index("if ($replaced) {")
        idx_else = ps_text.index("} else {")
        idx_start = ps_text.index("Start-Process -FilePath $dst")
        self.assertTrue(idx_if < idx_start < idx_else)

        # 4) Reject symlink entries in both _safe_extract implementations
        sym_zip = self.tmp_path / "symlink.zip"
        with zipfile.ZipFile(sym_zip, "w") as zf:
            zi = zipfile.ZipInfo("link.txt")
            zi.create_system = 3  # Unix
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(zi, "/etc/passwd")
        with self.assertRaises(ValueError):
            msc._safe_extract(sym_zip, self.tmp_path / "out_msc")
        with self.assertRaises(ValueError):
            smc._safe_extract(sym_zip, self.tmp_path / "out_smc")

    def test_live_spine_portrait_rule_cfg_and_toggle(self) -> None:
        """v3.1.0: compute_live_portrait_rule prefers pure Idle, skips 3.8/static placeholders,
        build_spine_trigger_config_text emits @live_portrait rules, and toggle persists."""
        import json
        from PIL import Image
        import bazaar_skin_manager as bsm
        from core.portrait_3d_generator import compute_live_portrait_rule
        from core import updater as upd

        self.assertEqual(upd.APP_VERSION, "3.2.2")

        # Build minimal valid Spine 4.2.43 skeleton with both "Idle" (8s) and "idle" (41s)
        anim_dir = self.tmp_path / "live_spine_42"
        anim_dir.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (64, 64), (200, 180, 160, 255)).save(anim_dir / "skeleton.png")
        (anim_dir / "skeleton.atlas").write_text(
            "skeleton.png\n"
            "size:64,64\n"
            "filter:Linear,Linear\n"
            "pma:true\n"
            "body_img\n"
            "  bounds:0,0,32,32\n"
            "head_img\n"
            "  bounds:32,0,32,32\n"
            "bg_img\n"
            "  bounds:0,32,32,32\n",
            encoding="utf-8",
        )
        skel_42 = {
            "skeleton": {"spine": "4.2.43", "width": 500, "height": 800},
            "bones": [
                {"name": "root"},
                {"name": "body", "parent": "root", "y": 200},
                {"name": "head", "parent": "body", "y": 350},
                {"name": "bg_root", "parent": "root", "y": 100},
            ],
            "slots": [
                {"name": "BG_Sky", "bone": "bg_root", "attachment": "bg_img"},
                {"name": "body", "bone": "body", "attachment": "body_img"},
                {"name": "head", "bone": "head", "attachment": "head_img"},
                {"name": "hair_front", "bone": "head", "attachment": "head_img"},
            ],
            "skins": [
                {
                    "name": "default",
                    "attachments": {
                        "BG_Sky": {"bg_img": {"width": 400, "height": 400}},
                        "body": {"body_img": {"width": 160, "height": 260}},
                        "head": {"head_img": {"width": 120, "height": 120}},
                        "hair_front": {"head_img": {"width": 130, "height": 130}},
                    },
                }
            ],
            "animations": {
                "Idle": {"bones": {"head": {"rotate": [{"time": 0, "value": 0}, {"time": 8.0, "value": 5}]}}},
                "idle": {"bones": {"head": {"rotate": [{"time": 0, "value": 0}, {"time": 41.0, "value": 5}]}}},
            },
        }
        (anim_dir / "skeleton.json").write_text(json.dumps(skel_42), encoding="utf-8")

        rule = compute_live_portrait_rule(anim_dir, offset_x=12.5, offset_y=-8.0, scale=1.15)
        self.assertIsNotNone(rule)
        assert rule is not None
        self.assertEqual(rule["animation"], "Idle")
        self.assertIn("BG_Sky", rule["hide_slots"])
        self.assertNotIn("head", rule["hide_slots"])
        self.assertEqual(rule["offset_x"], 12.5)
        self.assertEqual(rule["offset_y"], -8.0)
        self.assertAlmostEqual(rule["scale"], 1.15, places=3)
        self.assertGreater(rule["ppu_norm"], 0.0)

        # Spine 3.8 folder must be skipped safely
        dir_38 = self.tmp_path / "live_spine_38"
        dir_38.mkdir(parents=True, exist_ok=True)
        (dir_38 / "skeleton.atlas").write_text("skeleton.png\n", encoding="utf-8")
        (dir_38 / "skeleton.json").write_text(json.dumps({"skeleton": {"spine": "3.8.99"}}), encoding="utf-8")
        self.assertIsNone(compute_live_portrait_rule(dir_38))

        # 0-second static placeholder without portrait_anim must be skipped
        dir_static = self.tmp_path / "live_spine_static"
        dir_static.mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (32, 32), (255, 255, 255, 255)).save(dir_static / "skeleton.png")
        (dir_static / "skeleton.atlas").write_text("skeleton.png\nsize:32,32\nbody_img\n  bounds:0,0,32,32\n", encoding="utf-8")
        skel_static = {
            "skeleton": {"spine": "4.2.43"},
            "bones": [{"name": "root"}],
            "slots": [{"name": "body", "bone": "root", "attachment": "body_img"}],
            "skins": [{"name": "default", "attachments": {"body": {"body_img": {"width": 100, "height": 100}}}}],
            "animations": {"idle": {"bones": {"root": {"rotate": [{"time": 0, "value": 0}]}}}},
        }
        (dir_static / "skeleton.json").write_text(json.dumps(skel_static), encoding="utf-8")
        self.assertIsNone(compute_live_portrait_rule(dir_static, has_portrait_anim=False))

        # Verify rendered bazaar-spine-triggers.cfg lines
        cfg_text = bsm.build_spine_trigger_config_text(
            pvp_player_only=False,
            scene_auto_normalize=True,
            orig_dir=self.tmp_path / "_orig",
            active_prefixes={"Skin_VAN_01a"},
            rules={},
            scene_rules={},
            live_portrait_enabled=True,
            live_portrait_rules={"Skin_VAN_01a": rule},
        )
        self.assertIn("@live_portrait_enabled=1", cfg_text)
        self.assertIn("@live_portrait.Skin_VAN_01a=", cfg_text)
        self.assertIn("|Idle|", cfg_text)
        self.assertIn("|12.5|-8.0|1.150|BG_Sky", cfg_text)

        # Verify LiteSkinService always enables HD live Spine portraits by default (no toggle)
        from core.lite_service import LiteSkinService
        from core.portrait_frame import build_portrait_frame_layers

        svc = LiteSkinService()
        self.assertTrue(svc.live_portrait_enabled)
        underlay, clip_mask, overlay = build_portrait_frame_layers(256, pop_out_top=True)
        self.assertEqual(underlay.size, (256, 256))
        self.assertEqual(clip_mask.size, (256, 256))
        self.assertIsNone(overlay)

    def test_post_update_reinstall_notice_marker_log_fallback_and_dialog(self) -> None:
        """Self-update writes one-shot notice inside `if ($replaced)`, supports legacy
        v3.0.1 -> v3.1.0 detection via last_update.log, never repeats, and shows popup."""
        import json
        from unittest.mock import patch
        import app as app_mod
        from core import updater as upd

        # 0) Fresh state -> no post-update notice
        self.assertIsNone(upd.consume_post_update_notice(current_version="3.1.0"))

        # 1) Verify apply_update.ps1 writes notice strictly inside `if ($replaced)`
        fake_src = self.tmp_path / "new_pkg.exe"
        fake_dst = self.tmp_path / "BazaarSkinManagerLite-v3.2.0.exe"
        fake_src.write_bytes(b"MZ" + b"\x00" * 64)
        with patch.object(upd.subprocess, "Popen") as mock_popen:
            ps_path = upd.launch_self_replace_updater(
                fake_src,
                target_exe_override=fake_dst,
                wait_pids_override=[999999],
                relaunch=True,
                new_version="3.2.0",
                from_version="3.1.0",
            )
            self.assertTrue(mock_popen.called)
        ps_text = ps_path.read_text(encoding="utf-8-sig")
        idx_if = ps_text.index("if ($replaced) {")
        idx_else = ps_text.index("} else {")
        idx_notice = ps_text.index("Set-Content -LiteralPath $noticeFile")
        idx_start = ps_text.index("Start-Process -FilePath $dst")
        self.assertTrue(idx_if < idx_notice < idx_start < idx_else)

        # 2) Marker path + matching last_update.log must fire once and not re-fire via log fallback
        udir = upd.updates_dir()
        udir.mkdir(parents=True, exist_ok=True)
        log_path = udir / "last_update.log"
        log_path.write_text(
            "2026-12-21 15:00:01 Starting update: C:\\tmp\\BazaarSkinManagerLite-v3.2.0.exe -> "
            "C:\\app\\BazaarSkinManagerLite-v3.2.0.exe (old=C:\\app\\BazaarSkinManagerLite-v3.1.0.exe, waitPids=123)\n"
            "2026-12-21 15:00:02 EXE updated successfully: C:\\app\\BazaarSkinManagerLite-v3.2.0.exe\n",
            encoding="utf-8-sig",
        )
        upd.post_update_notice_path().write_text(
            json.dumps(
                {
                    "from_version": "3.1.0",
                    "to_version": "3.2.0",
                    "updated_at": "2026-12-21 15:00:02",
                }
            ),
            encoding="utf-8-sig",
        )
        notice = upd.consume_post_update_notice(current_version="3.2.0")
        self.assertIsNotNone(notice)
        assert notice is not None
        self.assertEqual(notice.source, "marker")
        self.assertEqual(notice.from_version, "3.1.0")
        self.assertEqual(notice.to_version, "3.2.0")
        self.assertFalse(upd.post_update_notice_path().exists())
        # Second launch MUST NOT show popup again
        self.assertIsNone(upd.consume_post_update_notice(current_version="3.2.0"))

        # 3) Legacy fallback (v3.0.1 -> v3.1.0 without JSON marker): fires once from last_update.log
        log_path.write_text(
            "2026-12-20 10:00:01 Starting update: C:\\tmp\\BazaarSkinManagerLite-v3.0.1.exe -> "
            "C:\\app\\BazaarSkinManagerLite-v3.0.1.exe (old=C:\\app\\BazaarSkinManagerLite-v3.0.0.exe, waitPids=100)\n"
            "2026-12-20 10:00:02 EXE updated successfully: C:\\app\\BazaarSkinManagerLite-v3.0.1.exe\n"
            "2026-12-21 16:00:01 Starting update: C:\\tmp\\BazaarSkinManagerLite-v3.1.0.exe -> "
            "C:\\app\\BazaarSkinManagerLite-v3.1.0.exe (old=C:\\app\\BazaarSkinManagerLite-v3.0.1.exe, waitPids=200)\n"
            "2026-12-21 16:00:02 EXE updated successfully: C:\\app\\BazaarSkinManagerLite-v3.1.0.exe\n"
            "2026-12-21 16:00:02 Removed superseded EXE: C:\\app\\BazaarSkinManagerLite-v3.0.1.exe\n",
            encoding="utf-8-sig",
        )
        # Running an unrelated version must NOT fire
        self.assertIsNone(upd.consume_post_update_notice(current_version="3.0.1"))
        # Running the newly updated v3.1.0 fires once
        legacy_notice = upd.consume_post_update_notice(current_version="3.1.0")
        self.assertIsNotNone(legacy_notice)
        assert legacy_notice is not None
        self.assertEqual(legacy_notice.source, "update_log")
        self.assertEqual(legacy_notice.from_version, "3.0.1")
        self.assertEqual(legacy_notice.to_version, "3.1.0")
        # Second launch of v3.1.0 must NOT fire again
        self.assertIsNone(upd.consume_post_update_notice(current_version="3.1.0"))

        # 4) Verify BazaarSkinLiteApp._check_post_update_notice wires to dialog + status_label
        shown_notices: list[upd.PostUpdateNotice] = []

        class _DummyStatus:
            def __init__(self) -> None:
                self.cfg: dict = {}

            def configure(self, **kw) -> None:
                self.cfg.update(kw)

        dummy = object.__new__(app_mod.BazaarSkinLiteApp)
        dummy.winfo_exists = lambda: True  # type: ignore[method-assign]
        dummy._startup_post_update_job = None
        dummy.status_label = _DummyStatus()
        dummy._show_post_update_notice_dialog = lambda n: shown_notices.append(n)  # type: ignore[method-assign]

        upd.post_update_notice_path().write_text(
            json.dumps({"from_version": "3.0.1", "to_version": upd.APP_VERSION}),
            encoding="utf-8",
        )
        app_mod.BazaarSkinLiteApp._check_post_update_notice(dummy)
        self.assertEqual(len(shown_notices), 1)
        self.assertEqual(shown_notices[0].to_version, upd.APP_VERSION)
        self.assertIn("一键安装", str(dummy.status_label.cfg.get("text") or ""))

        # Subsequent check stays quiet
        shown_notices.clear()
        app_mod.BazaarSkinLiteApp._check_post_update_notice(dummy)
        self.assertEqual(len(shown_notices), 0)

        # 5) UI smoke test for PostUpdateNoticeDialog & v3.1.1 Backup Netdisk UI in all 3 places
        self.assertEqual(upd.BACKUP_NETDISK_URL, "https://pan.quark.cn/s/f546f6fae84e")
        self.assertEqual(upd.BACKUP_NETDISK_CODE, "KZKp")

        window = app_mod.BazaarSkinLiteApp()
        try:
            window.withdraw()
            self.assertTrue(hasattr(window, "btn_backup_netdisk"))

            dlg = app_mod.PostUpdateNoticeDialog(
                window,
                upd.PostUpdateNotice(to_version=upd.APP_VERSION, from_version="3.0.1"),
            )
            window.update_idletasks()
            self.assertIn("一键安装", str(dlg.reminder_label.cget("text") or ""))
            dlg._on_close()

            nd_dlg = app_mod.BackupNetdiskDialog(window)
            window.update_idletasks()
            nd_text = str(nd_dlg.link_label.cget("text") or "")
            self.assertIn(upd.BACKUP_NETDISK_URL, nd_text)
            self.assertIn(upd.BACKUP_NETDISK_CODE, nd_text)
            nd_dlg._on_close()

            upd_dlg = app_mod.UpdateDialog(
                window,
                upd.ReleaseUpdateInfo(
                    tag_name="v9.9.9",
                    version="9.9.9",
                    title="v9.9.9",
                    body="## 更新内容\n- 测试",
                    html_url="https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases/tag/v9.9.9",
                    asset_name="BazaarSkinManagerLite-v9.9.9.exe",
                    download_url="https://github.com/Kienan-Mengxi/bazaar-skin-manager-lite/releases/download/v9.9.9/BazaarSkinManagerLite-v9.9.9.exe",
                    asset_size=30 * 1024 * 1024,
                    expected_sha256="a" * 64,
                    is_newer=True,
                ),
            )
            window.update_idletasks()
            upd_bar_text = str(upd_dlg.backup_netdisk_bar.info_label.cget("text") or "")
            self.assertIn(upd.BACKUP_NETDISK_URL, upd_bar_text)
            self.assertIn(upd.BACKUP_NETDISK_CODE, upd_bar_text)
            upd_dlg.destroy()

            with patch.object(app_mod.SkinStoreDialog, "_refresh_catalog_async", return_value=None):
                store_dlg = app_mod.SkinStoreDialog(window, window.service)
                window.update_idletasks()
                store_bar_text = str(store_dlg.backup_netdisk_bar.info_label.cget("text") or "")
                self.assertIn(upd.BACKUP_NETDISK_URL, store_bar_text)
                self.assertIn(upd.BACKUP_NETDISK_CODE, store_bar_text)
                store_dlg.destroy()

            window.update_idletasks()
        finally:
            window.destroy()

    def test_outdated_deployed_plugins_detection_plan_startup_and_confirm_dialog(self) -> None:
        """Manual/netdisk EXE upgrades leaving stale core DLLs must trigger startup notice,
        surface in incremental DeployPlan, and show an explicit plugin-upgrade confirm dialog."""
        from unittest.mock import patch
        import app as app_mod
        from core import bazaar_skin_manager as bsm
        from core import updater as upd
        from core.lite_service import DeployPlan, GameStatus, PackInfo

        # 0) Verify bundled Runtime DLL metadata matches v1.6.6 artifact on disk
        rt_meta = json.loads(
            (bsm.DEFAULT_RUNTIME_METADATA).read_text(encoding="utf-8-sig")
        )
        self.assertEqual(rt_meta["version"], "1.6.6")
        self.assertEqual(
            rt_meta["sha256"].lower(),
            bsm.sha256_file(bsm.DEFAULT_RUNTIME).lower(),
        )

        # 1) Create a synthetic complete game dir + install record
        fake_game_dir = self.tmp_path / "fake_game_plugin_check"
        managed_dir = fake_game_dir / "TheBazaar_Data" / "Managed"
        managed_dir.mkdir(parents=True, exist_ok=True)
        (fake_game_dir / "TheBazaar.exe").write_bytes(b"MZ" + b"\x00" * 16)
        (managed_dir / "Assembly-CSharp.dll").write_bytes(b"stub-asm")
        # Install real bundled BepInEx into fake_game_dir so bepinex_status().ready is True
        bsm.ensure_bepinex(fake_game_dir)

        fake_game = bsm.GameInstall(
            game_dir=fake_game_dir,
            manifest=fake_game_dir / "appmanifest.acf",
            build_id="999999",
            complete=True,
        )
        plugin_dir = (
            fake_game_dir / "BepInEx" / "plugins" / "BazaarSkinManagerRuntime"
        )
        plugin_dir.mkdir(parents=True, exist_ok=True)
        rt_dst = plugin_dir / bsm.DEFAULT_RUNTIME.name
        st_dst = plugin_dir / bsm.DEFAULT_SPINE_TRIGGER_DLL.name

        # No install record yet -> empty
        self.assertEqual(self.service.outdated_deployed_plugins(game=fake_game), ())

        # Create a minimal workspace + installed pack dir + install-record.json (schema 4)
        ws = StudioWorkspace.create(
            "test_plugin_pack",
            root=self.tmp_path / "workspaces",
            name="TestPack",
            version="1.0.0",
            hero="Vanessa",
            skin="Skin_VAN_01/A",
            skin_name_contains="Skin_VAN_01a",
        )
        ws.state["lite_settings_dirty"] = False
        ws.save()
        installed_pack_dir = bsm.mods_root() / "test_plugin_pack"
        installed_pack_dir.mkdir(parents=True, exist_ok=True)
        (installed_pack_dir / "mod.json").write_text("{}", encoding="utf-8")

        adapter = self.service._registry.find_by_id("vanessa-default")
        self.assertIsNotNone(adapter)
        assert adapter is not None
        from core.mod_studio_core import compute_slot_input_sha256

        slot_sha = compute_slot_input_sha256(ws, adapter)
        record = {
            "schema_version": 4,
            "game": {"game_dir": str(fake_game_dir)},
            "game_fingerprint": bsm.fingerprint(fake_game),
            "spine_trigger_plugin": {"plugin": str(st_dst)},
            "packs": [
                {
                    "id": "test_plugin_pack",
                    "path": str(installed_pack_dir),
                    "target": {"hero": "Vanessa", "skin": "Skin_VAN_01/A"},
                    "source_pack": {
                        "id": "test_plugin_pack",
                        "slot_input_sha256": slot_sha,
                    },
                }
            ],
            "spine_replacements": [],
            "native_patches": [],
        }
        rec_path = bsm.manager_root() / "install-manifest.json"
        rec_path.parent.mkdir(parents=True, exist_ok=True)
        rec_path.write_text(json.dumps(record), encoding="utf-8")

        # 2) Stale Runtime DLL + stale SpineTrigger DLL -> both detected
        rt_dst.write_bytes(b"old-runtime-v1.6.3")
        st_dst.write_bytes(b"old-spine-trigger")
        outdated = self.service.outdated_deployed_plugins(game=fake_game)
        self.assertEqual(
            outdated,
            (bsm.DEFAULT_RUNTIME.name, bsm.DEFAULT_SPINE_TRIGGER_DLL.name),
        )

        # Incremental DeployPlan should report outdated_plugins even when all slots are clean
        plan, _ = self.service._compute_deploy_plan(
            [("vanessa-default", "test_plugin_pack")],
            game=fake_game,
            workspaces={"test_plugin_pack": ws},
        )
        self.assertTrue(plan.incremental)
        self.assertEqual(plan.to_install, ())
        self.assertEqual(plan.to_skip, (("vanessa-default", "test_plugin_pack"),))
        self.assertEqual(
            plan.outdated_plugins,
            (bsm.DEFAULT_RUNTIME.name, bsm.DEFAULT_SPINE_TRIGGER_DLL.name),
        )

        # 3) Copy current bundled DLLs -> outdated_deployed_plugins becomes empty
        shutil.copy2(bsm.DEFAULT_RUNTIME, rt_dst)
        shutil.copy2(bsm.DEFAULT_SPINE_TRIGGER_DLL, st_dst)
        self.assertEqual(self.service.outdated_deployed_plugins(game=fake_game), ())
        plan_clean, _ = self.service._compute_deploy_plan(
            [("vanessa-default", "test_plugin_pack")],
            game=fake_game,
            workspaces={"test_plugin_pack": ws},
        )
        self.assertEqual(plan_clean.outdated_plugins, ())

        # 4) Startup fallback: without post_update_notice.json (manual EXE overwrite),
        #    outdated plugin DLL still triggers PostUpdateNotice(source="plugin_outdated")
        rt_dst.write_bytes(b"old-runtime-v1.6.3")
        shown_notices: list[upd.PostUpdateNotice] = []

        class _DummyStatus:
            def __init__(self) -> None:
                self.cfg: dict = {}

            def configure(self, **kw) -> None:
                self.cfg.update(kw)

        class _StubService:
            def __init__(self, res: tuple[str, ...]) -> None:
                self._res = res

            def outdated_deployed_plugins(self) -> tuple[str, ...]:
                return self._res

        dummy = object.__new__(app_mod.BazaarSkinLiteApp)
        dummy.winfo_exists = lambda: True  # type: ignore[method-assign]
        dummy._startup_post_update_job = None
        dummy.status_label = _DummyStatus()
        dummy.service = _StubService((bsm.DEFAULT_RUNTIME.name,))  # type: ignore[assignment]
        dummy._show_post_update_notice_dialog = lambda n: shown_notices.append(n)  # type: ignore[method-assign]

        app_mod.BazaarSkinLiteApp._check_post_update_notice(dummy)
        self.assertEqual(len(shown_notices), 1)
        self.assertEqual(shown_notices[0].source, "plugin_outdated")
        self.assertIn("核心插件", str(dummy.status_label.cfg.get("text") or ""))

        # Once plugins are up-to-date, startup stays quiet
        shown_notices.clear()
        dummy.service = _StubService(())  # type: ignore[assignment]
        app_mod.BazaarSkinLiteApp._check_post_update_notice(dummy)
        self.assertEqual(len(shown_notices), 0)

        # 5) Confirm dialog shows explicit plugin upgrade title/button/item when slots are clean
        captured_confirm: dict = {}

        def _fake_confirm(_parent, **kwargs):
            captured_confirm.update(kwargs)
            return False

        class _ConfirmStubService:
            pvp_player_only = False

            def get_game_status(self) -> GameStatus:
                return GameStatus(
                    found=True,
                    game_dir=fake_game_dir,
                    build_id="999999",
                    bepinex_ready=True,
                    bepinex_version="5.4.23.5",
                    deployed=True,
                )

            def plan_deploy_slots(self, _pairs) -> DeployPlan:
                return DeployPlan(
                    total_slots=1,
                    incremental=True,
                    to_install=(),
                    to_skip=(("vanessa-default", "test_plugin_pack"),),
                    outdated_plugins=(bsm.DEFAULT_RUNTIME.name,),
                )

            def slot_display_name(self, aid: str) -> str:
                return aid

        dummy_confirm = object.__new__(app_mod.BazaarSkinLiteApp)
        dummy_confirm.service = _ConfirmStubService()  # type: ignore[assignment]
        dummy_pack = PackInfo(
            pack_id="test_plugin_pack",
            name="TestPack",
            version="1.0.0",
            source_hero="Vanessa",
            source_hero_display="Vanessa",
            source_skin="Skin_VAN_01/A",
            assigned_adapter_id="vanessa-default",
            assigned_hero="Vanessa",
            assigned_hero_display="Vanessa",
            visual_slot_count=0,
            has_spine=False,
            audio_route_count=0,
            thumbnail_path=None,
            workspace_dir=ws.directory,
        )
        with patch.object(app_mod, "ask_scrollable_confirm", side_effect=_fake_confirm):
            app_mod.BazaarSkinLiteApp._confirm_and_deploy(
                dummy_confirm, [("vanessa-default", dummy_pack)]
            )
        self.assertEqual(captured_confirm.get("title"), "更新核心运行插件")
        self.assertEqual(captured_confirm.get("confirm_text"), "更新插件")
        self.assertIn("核心插件落后", str(captured_confirm.get("header") or ""))
        self.assertTrue(
            any("[插件升级]" in item for item in (captured_confirm.get("items") or []))
        )

        # 6) UI smoke test for PostUpdateNoticeDialog(source="plugin_outdated")
        window = app_mod.BazaarSkinLiteApp()
        try:
            window.withdraw()
            dlg = app_mod.PostUpdateNoticeDialog(
                window,
                upd.PostUpdateNotice(
                    to_version=upd.APP_VERSION,
                    from_version=None,
                    source="plugin_outdated",
                ),
            )
            window.update_idletasks()
            self.assertIn("插件版本落后", str(dlg.title() or ""))
            self.assertIn("一键安装", str(dlg.reminder_label.cget("text") or ""))
            dlg._on_close()
        finally:
            window.destroy()


if __name__ == "__main__":
    unittest.main(verbosity=2)
