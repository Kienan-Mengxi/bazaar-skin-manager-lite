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
            assignments, game_dir=None, *, pvp_player_only=False, scene_auto_normalize=True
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
            workspaces, game_dir=None, *, pvp_player_only=False, scene_auto_normalize=True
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
                    "browser_download_url": "https://example.invalid/BazaarSkinManagerLite-v9.9.9.exe",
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

                # Drag/drop skin 1 onto Mak hero slot -> moves from right pool to left slot
                window._assign_pack_to_hero(info1.pack_id, "mak-default")
                window.update_idletasks()
                self.assertNotIn(info1.pack_id, window._skin_tile_widgets)
                self.assertEqual(window._hero_card_ui["mak-default"]["pack_id"], info1.pack_id)
                self.assertEqual(window.hero_summary_label.cget("text"), "1 / 8")
                self.assertIn("1", window.btn_deploy.cget("text"))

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
                self.assertTrue(any("取消角色绑定" in lb for lb in labels))
                self.assertTrue(any("删除" in lb for lb in labels))

                # Dropping skin 2 onto occupied Mak slot auto-replaces skin 1 and returns skin 1 to right pool
                if info2 is not None:
                    window._assign_pack_to_hero(info2.pack_id, "mak-default")
                    window.update_idletasks()
                    self.assertEqual(window._hero_card_ui["mak-default"]["pack_id"], info2.pack_id)
                    self.assertIn(info1.pack_id, window._skin_tile_widgets)
                    self.assertNotIn(info2.pack_id, window._skin_tile_widgets)

                    # Drag skin 2 back to right pool -> unassigns and restores to right grid
                    window._unassign_pack(info2.pack_id)
                    window.update_idletasks()
                    self.assertIsNone(window._hero_card_ui["mak-default"]["pack_id"])
                    self.assertIn(info2.pack_id, window._skin_tile_widgets)
                    self.assertEqual(window.hero_summary_label.cget("text"), "0 / 8")

                    # Re-assign skin 1 to Mak for SkinSettingsDialog smoke test below
                    window._assign_pack_to_hero(info1.pack_id, "mak-default")
                    window.update_idletasks()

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

        # Once _orig_spine exists -> instant cache hit with identical bytes & metadata
        skel_file = orig_dir / "Skin_VAN_01a" / "Skin_VAN_01a.skel"
        skel_file.parent.mkdir(parents=True, exist_ok=True)
        skel_file.write_bytes(b"skel")
        hit = _try_load_cached_spine_bundle(key1, out_bundle, orig_dir)
        self.assertIsNotNone(hit)
        prefix, res = hit
        self.assertEqual(prefix, "Skin_VAN_01a")
        self.assertTrue(res["cache_hit"])
        self.assertEqual(res["output_crc32"], 0x55667788)
        self.assertEqual(out_bundle.read_bytes(), sample_bytes)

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

        self.service.assign_pack(p1.pack_id, "vanessa-default")
        self.service.assign_pack(p2.pack_id, "mak-default")
        assigned = [p for p in self.service.list_packs() if p.enabled]
        self.assertEqual(len(assigned), 2)

        # 1. undeploy_all restores game files (mocked) AND unassigns all left-side hero slots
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
