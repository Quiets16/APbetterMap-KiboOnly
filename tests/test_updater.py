from pathlib import Path
import tempfile
import unittest
import zipfile

from bsm import updater


def _make_release_zip(path, *, nested=True, include_exe=True, evil_entry=None):
    prefix = "APbetterMap-KiboOnly/" if nested else ""
    with zipfile.ZipFile(path, "w") as zf:
        if include_exe:
            zf.writestr(f"{prefix}APbetterMap-KiboOnly.exe", b"MZ-fake-exe")
        zf.writestr(f"{prefix}_internal/core.pyd", b"pyd-bytes")
        zf.writestr(f"{prefix}maps/poi/xysg.json", b'{"v":1,"points":[]}')
        if evil_entry:
            zf.writestr(evil_entry, b"evil")


class UpdaterTests(unittest.TestCase):
    def test_version_comparison(self):
        self.assertEqual(updater.parse_version("v1.3"), (1, 3))
        self.assertEqual(updater.parse_version("1.2.1"), (1, 2, 1))
        self.assertFalse(updater.is_newer_version("v1.3", "1.3"))
        self.assertFalse(updater.is_newer_version("v1.3.0", "1.3"))
        self.assertFalse(updater.is_newer_version("v1.2.9", "1.3"))
        self.assertTrue(updater.is_newer_version("v1.3.1", "1.3"))
        self.assertTrue(updater.is_newer_version("v1.4", "1.3.9"))

    def test_parse_release_payload_picks_win64_zip(self):
        payload = {
            "tag_name": "v1.4",
            "name": "v1.4 优化版",
            "body": "- 合并定位与跟随\n- 自动截图优化",
            "html_url": "https://github.com/Quiets16/APbetterMap-KiboOnly/releases/tag/v1.4",
            "assets": [
                {"name": "checksums.txt", "browser_download_url": "https://example.com/c.txt", "size": 100},
                {"name": "source.zip", "browser_download_url": "https://example.com/src.zip", "size": 200},
                {
                    "name": "APbetterMap-KiboOnly-v1.4-win64.zip",
                    "browser_download_url": "https://example.com/app-v1.4-win64.zip",
                    "size": 82_000_000,
                },
            ],
        }
        info = updater.check_latest_release(fetcher=lambda _u, **_kw: payload)
        self.assertEqual(info.tag, "v1.4")
        self.assertEqual(info.asset_name, "APbetterMap-KiboOnly-v1.4-win64.zip")
        self.assertEqual(info.download_url, "https://example.com/app-v1.4-win64.zip")
        self.assertEqual(info.asset_size, 82_000_000)

    def test_validate_and_extract_zip_handles_nested_prefix_and_blocks_zipslip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested_zip = root / "nested.zip"
            _make_release_zip(nested_zip, nested=True)
            self.assertEqual(updater.validate_update_zip(nested_zip), "APbetterMap-KiboOnly")
            staging = updater.extract_update_staging(nested_zip, root / "staging")
            self.assertTrue((staging / "APbetterMap-KiboOnly.exe").is_file())
            self.assertTrue((staging / "_internal" / "core.pyd").is_file())
            self.assertTrue((staging / "maps" / "poi" / "xysg.json").is_file())

            flat_zip = root / "flat.zip"
            _make_release_zip(flat_zip, nested=False)
            self.assertEqual(updater.validate_update_zip(flat_zip), "")

            missing_exe = root / "no_exe.zip"
            _make_release_zip(missing_exe, nested=True, include_exe=False)
            with self.assertRaises(updater.UpdateError):
                updater.validate_update_zip(missing_exe)

            evil_zip = root / "evil.zip"
            _make_release_zip(evil_zip, nested=True, evil_entry="../escape.txt")
            with self.assertRaises(updater.UpdateError):
                updater.validate_update_zip(evil_zip)

    def test_download_release_zip_and_source_mode_protection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = updater.ReleaseInfo(
                tag="v1.4", version="1.4", name="v1.4", body="",
                html_url="https://example.com",
                asset_name="APbetterMap-KiboOnly-v1.4-win64.zip",
                download_url="https://example.com/app.zip",
                asset_size=1024,
            )

            def fake_downloader(_url, dest, progress_cb=None, cancel_event=None):
                _make_release_zip(dest, nested=True)
                if progress_cb:
                    progress_cb(1024, 1024)

            saved = updater.download_release_zip(rel, root / "updates", downloader=fake_downloader)
            self.assertTrue(saved.is_file())
            self.assertEqual(saved.name, "APbetterMap-KiboOnly-v1.4-win64.zip")

            # 非打包态（源码模式）必须拒绝启动自覆盖更新
            with self.assertRaises(updater.UpdateError):
                updater.launch_overwrite_updater(saved, root, frozen=False)

            script = updater.build_overwrite_script(root / "updates" / "staging", root, 12345)
            self.assertIn("$targetPid = 12345", script)
            for protected in ("data", "config.json", "logs", "updates"):
                self.assertIn(f"'{protected}'", script)
            self.assertIn("_internal.old", script)
            self.assertIn("--wait-single", script)


if __name__ == "__main__":
    unittest.main()
