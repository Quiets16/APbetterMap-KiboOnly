import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from bsm import feedback


class FeedbackTests(unittest.TestCase):
    def test_sanitize_log_text_redacts_username_token_and_lan_ip(self):
        raw = (
            r"File C:\Users\Alice\Desktop\APbetterMap\app.py "
            r"http://192.168.1.42:8765/?k=SecretToken12 "
            r'{"token": "AnotherSecret99"} '
            r"10.0.0.8 and 127.0.0.1 and D:/Users/Bob/test.png"
        )
        cleaned = feedback.sanitize_log_text(raw)
        self.assertNotIn("Alice", cleaned)
        self.assertNotIn("Bob", cleaned)
        self.assertNotIn("SecretToken12", cleaned)
        self.assertNotIn("AnotherSecret99", cleaned)
        self.assertNotIn("192.168.1.42", cleaned)
        self.assertNotIn("10.0.0.8", cleaned)
        self.assertIn(r"C:\Users\<USER>\Desktop", cleaned)
        self.assertIn("D:/Users/<USER>/test.png", cleaned)
        self.assertIn("?k=<REDACTED>", cleaned)
        self.assertIn("127.0.0.1", cleaned)
        self.assertIn("<LAN_IP>", cleaned)

    def test_build_diagnostic_bundle_with_logs_and_attachments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = root / "logs"
            logs.mkdir()
            (logs / "bsm.log").write_text(
                "2026-12-05 12:00:00.000+08:00 INFO 启动完成\n"
                r"2026-12-05 12:01:00.000+08:00 ERROR 定位失败 C:\Users\SecretName\map.png http://192.168.3.9:8765/?k=Tok123456789"
                "\n",
                encoding="utf-8",
            )
            shot = root / "catch_sample.jpg"
            shot.write_bytes(b"\xff\xd8\xff\xe0FAKEJPG")

            bundle = feedback.build_diagnostic_bundle(
                root,
                category="自动截图误判或漏截",
                description="传送白屏时触发了一次误截",
                include_logs=True,
                attachments=[shot],
                app_state={"is_admin": False, "region": "xysg", "mode": "expanded"},
            )
            self.assertTrue(bundle.zip_path.is_file())
            self.assertEqual(bundle.attachment_count, 1)
            self.assertLessEqual(len(bundle.issue_url), feedback.MAX_ISSUE_URL_CHARS)
            self.assertTrue(bundle.issue_url.startswith(feedback.ISSUES_NEW_URL))
            self.assertNotIn("SecretName", bundle.summary_text)
            self.assertNotIn("Tok123456789", bundle.summary_text)

            with zipfile.ZipFile(bundle.zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("summary.txt", names)
                self.assertIn("env_info.json", names)
                self.assertIn("bsm_sanitized.log", names)
                self.assertIn("attachments/01_catch_sample.jpg", names)
                log_inside = zf.read("bsm_sanitized.log").decode("utf-8")
                self.assertNotIn("SecretName", log_inside)
                self.assertNotIn("Tok123456789", log_inside)
                env_inside = json.loads(zf.read("env_info.json").decode("utf-8"))
                self.assertEqual(env_inside["region"], "xysg")

    def test_validate_attachments_rejects_missing_and_oversize(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(feedback.FeedbackError):
                feedback.validate_attachments([root / "not_exist.png"])

            big = root / "huge.bin"
            with big.open("wb") as f:
                f.truncate(feedback.MAX_ATTACHMENT_BYTES + 1)
            with self.assertRaises(feedback.FeedbackError):
                feedback.validate_attachments([big])

    def test_author_contacts_and_long_issue_url_truncation(self):
        self.assertNotIn("定位异常", feedback.FEEDBACK_CATEGORIES)
        self.assertEqual(feedback.AUTHOR_BILIBILI_URL, "https://space.bilibili.com/481344154")
        self.assertEqual(feedback.AUTHOR_EMAIL, "1612170704@qq.com")
        huge_log = "ERROR boom line\n" * 600
        url = feedback.build_issue_url(
            "闪退或运行报错", "很长的描述" * 200, {"version": "1.3", "os": "Windows 11"},
            error_excerpt=huge_log, bundle_name="report-test.zip",
        )
        self.assertLessEqual(len(url), feedback.MAX_ISSUE_URL_CHARS)


if __name__ == "__main__":
    unittest.main()
