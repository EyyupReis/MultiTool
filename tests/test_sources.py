"""URL/provider/profile handling without network calls or cookie access."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import quote

from app.sources import browser_profile_roots, cookies_from_browser, normalize_source, validate_url
from app.engine import validate_options


RECORDING = "37fffcdfe8347a975537632d0392336f6cff8b79-1792504877129"
PLAYBACK = f"https://arucanli.ardahan.edu.tr/playback/presentation/2.0/playback.html?meetingId={RECORDING}"
UBYS = ("https://ubys.ardahan.edu.tr//AIS/Common/Public/RecordClassroomAttandance?"
        f"scoId={RECORDING}&url=https%3a%2f%2farucanli.ardahan.edu.tr%2fplayback%2fpresentation%2f2.0%2fplayback.html%3fmeetingId%3d{RECORDING}")


class SourceTests(unittest.TestCase):
    def test_exact_ardahan_wrapper_preserves_referer(self):
        source = normalize_source(UBYS)
        self.assertEqual(source["url"], PLAYBACK)
        self.assertEqual(source["referer"], UBYS)
        self.assertEqual(source["kind"], "bigbluebutton")
        self.assertEqual(source["candidates"][0],
                         f"https://arucanli.ardahan.edu.tr/presentation/{RECORDING}/video/webcams.webm")

    def test_direct_bbb_and_signed_media(self):
        self.assertEqual(normalize_source(PLAYBACK)["kind"], "bigbluebutton")
        media = "https://example.org/video.m3u8?signature=keep%2Bthis%2Fvalue"
        self.assertEqual(normalize_source(media)["url"], media)
        self.assertEqual(normalize_source(media)["kind"], "media")

    def test_invalid_nested_url_is_rejected(self):
        for inner in ("file:///etc/passwd", "javascript:alert(1)", "https://user:pass@example.org/video"):
            with self.subTest(inner=inner), self.assertRaises(ValueError):
                normalize_source("https://ubys.example/record?url=" + quote(inner, safe=""))

    def test_bbb_meeting_id_cannot_inject_path_or_query(self):
        for identifier in ("../../private", "abc/def", "abc?token=x", "", "a" * 201):
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                normalize_source("https://bbb.example/playback/presentation/2.0/playback.html?meetingId="
                                 + quote(identifier, safe=""))

    def test_explicit_source_page_is_validated(self):
        self.assertEqual(normalize_source(PLAYBACK, "https://example.org/lesson")["referer"],
                         "https://example.org/lesson")
        for value in ("file:///etc/passwd", "https://example.org/\r\nCookie: secret"):
            with self.assertRaises(ValueError):
                normalize_source(PLAYBACK, value)

    @patch('app.sources.sys.platform', 'linux')
    def test_origin_profile_detection_only_requires_directories(self):
        with tempfile.TemporaryDirectory() as temp, patch("app.sources.Path.home", return_value=Path(temp)):
            root = Path(temp) / ".config/BraveSoftware/Brave-Origin"
            (root / "Default").mkdir(parents=True)
            self.assertEqual(browser_profile_roots()["brave-origin"], [str(root)])
            self.assertEqual(cookies_from_browser("brave-origin"), ("brave", str(root / "Default")))
            self.assertEqual(cookies_from_browser("chrome", "/tmp/explicit-profile"),
                             ("chrome", "/tmp/explicit-profile"))
            self.assertIsNone(cookies_from_browser("none"))

    def test_options_include_all_browser_and_action_choices(self):
        for browser in ("none", "brave", "brave-origin", "chrome", "chromium", "edge", "opera", "vivaldi", "firefox"):
            self.assertEqual(validate_options({"browser": browser})["browser"], browser)
        for action in ("transcribe", "download", "both"):
            self.assertEqual(validate_options({"action": action, "download_kind": "video"})["action"], action)
        for options in ({"action": "execute"}, {"download_kind": "anything"},
                        {"browser": []}, {"browser_profile": "a\x00b"}, {"source_page": "file:///tmp/foo"}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                validate_options(options)


if __name__ == "__main__":
    unittest.main()
