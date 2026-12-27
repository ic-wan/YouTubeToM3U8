import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import YouTubeLinkGrabber as grabber


class YouTubeGrabberTests(unittest.TestCase):
    def test_video_id_supported_url_variants(self):
        cases = {
            "abcdefghijk": "abcdefghijk",
            "https://youtu.be/abcdefghijk?t=5": "abcdefghijk",
            "https://www.youtube.com/watch?v=abcdefghijk": "abcdefghijk",
            "https://www.youtube.com/live/abcdefghijk": "abcdefghijk",
            "https://www.youtube.com/shorts/abcdefghijk": "abcdefghijk",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(grabber.video_id(source), expected)

    def test_playlist_url_is_youtube_but_not_video_id(self):
        source = "https://youtube.com/playlist?list=PL1234567890"
        self.assertTrue(grabber.is_youtube_url(source))
        self.assertIsNone(grabber.video_id(source))

    def test_rejects_deceptive_youtube_hostnames(self):
        for source in (
            "https://youtube.com.attacker.example/watch?v=abcdefghijk",
            "https://notyoutube.com/watch?v=abcdefghijk",
            "https://youtu.be.attacker.example/abcdefghijk",
        ):
            with self.subTest(source=source):
                self.assertFalse(grabber.is_youtube_url(source))
                self.assertIsNone(grabber.video_id(source))

    @patch("YouTubeLinkGrabber.subprocess.run")
    def test_bare_video_id_is_normalized_to_watch_url(self, run):
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=json.dumps({
                "id": "abcdefghijk",
                "title": "Bare ID",
                "url": "https://cdn.example.test/live.m3u8",
            }), stderr=""
        )
        grabber.extract_stream("abcdefghijk")
        command = run.call_args.args[0]
        self.assertIn("https://www.youtube.com/watch?v=abcdefghijk", command)

    @patch("YouTubeLinkGrabber.subprocess.run")
    def test_expand_playlist_to_individual_video_urls(self, run):
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=json.dumps({
                "entries": [
                    {"id": "abcdefghijk", "title": "Live A"},
                    {"id": "lmnopqrstuv", "title": "Live B"},
                ]
            }), stderr=""
        )
        rows = grabber.expand_source(
            "https://youtube.com/playlist?list=PL1234567890"
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], "Live A")
        self.assertIn("abcdefghijk", rows[0][1])
        self.assertIn("--flat-playlist", run.call_args.args[0])

    @patch("YouTubeLinkGrabber.subprocess.run")
    def test_extract_selected_media_url_from_json(self, run):
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=json.dumps({
                "id": "abcdefghijk",
                "title": "Test live",
                "url": "https://cdn.example.test/live.m3u8",
            }), stderr=""
        )
        title, stream, vid = grabber.extract_stream(
            "https://www.youtube.com/watch?v=abcdefghijk"
        )
        self.assertEqual(title, "Test live")
        self.assertEqual(stream, "https://cdn.example.test/live.m3u8")
        self.assertEqual(vid, "abcdefghijk")

    @patch("YouTubeLinkGrabber.subprocess.run")
    def test_extractor_failure_raises_clear_error(self, run):
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="Private video"
        )
        with self.assertRaisesRegex(RuntimeError, "Private video"):
            grabber.extract_stream(
                "https://www.youtube.com/watch?v=abcdefghijk"
            )

    def test_parse_sources_preserves_legacy_two_line_format(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "youtubeLink.txt"
            source.write_text(
                "Example Channel || example.yt || Music\n"
                "https://youtu.be/abcdefghijk\n",
                encoding="utf-8",
            )
            with patch.object(grabber, "INPUT", source):
                self.assertEqual(grabber.parse_sources(), [(
                    "Example Channel", "example.yt", "Music",
                    "https://youtu.be/abcdefghijk",
                )])


    @patch("YouTubeLinkGrabber.subprocess.run")
    def test_extract_stream_falls_back_to_hls_format_url(self, run):
        run.return_value = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=json.dumps({
                "id": "abcdefghijk",
                "title": "Fallback live",
                "formats": [
                    {
                        "url": "https://cdn.example.test/manifest.m3u8",
                        "protocol": "m3u8_native",
                        "acodec": "aac",
                        "vcodec": "h264",
                    }
                ],
            }), stderr=""
        )
        title, stream, vid = grabber.extract_stream(
            "https://www.youtube.com/watch?v=abcdefghijk"
        )
        self.assertEqual(title, "Fallback live")
        self.assertEqual(stream, "https://cdn.example.test/manifest.m3u8")
        self.assertEqual(vid, "abcdefghijk")

    def test_direct_hls_url_is_passed_through(self):
        source = "https://cdn.example.test/live.m3u8?token=abc"
        self.assertEqual(
            grabber.extract_stream(source),
            ("YouTube source", source, ""),
        )


    def test_main_fails_when_all_sources_fail(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        rows = [("Channel A", "channel.a", "News", "https://youtube.com/watch?v=abcdefghijk")]
        with (
            patch.object(grabber, "parse_sources", return_value=rows),
            patch.object(grabber, "expand_source", return_value=[("", rows[0][3])]),
            patch.object(grabber, "extract_stream", side_effect=RuntimeError("unavailable")),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            with self.assertRaisesRegex(SystemExit, "Tidak ada stream berhasil"):
                grabber.main()
        self.assertEqual(stdout.getvalue().strip(), "#EXTM3U")
        self.assertIn('"ok": 0', stderr.getvalue())
        self.assertIn('"failed": 1', stderr.getvalue())

    def test_main_keeps_valid_output_when_some_sources_fail(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        rows = [
            ("Channel A", "channel.a", "News", "https://youtube.com/watch?v=abcdefghijk"),
            ("Channel B", "channel.b", "News", "https://youtube.com/watch?v=lmnopqrstuv"),
        ]
        def fake_extract(target):
            if "lmnopqrstuv" in target:
                raise RuntimeError("unavailable")
            return ("Channel A Live", "https://cdn.example.test/live.m3u8", "abcdefghijk")
        with (
            patch.object(grabber, "parse_sources", return_value=rows),
            patch.object(grabber, "expand_source", side_effect=lambda target: [("", target)]),
            patch.object(grabber, "extract_stream", side_effect=fake_extract)
        ):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                grabber.main()
        self.assertIn('#EXTINF:-1 tvg-id="channel.a"', stdout.getvalue())
        self.assertIn("https://cdn.example.test/live.m3u8", stdout.getvalue())
        self.assertIn('"ok": 1', stderr.getvalue())
        self.assertIn('"failed": 1', stderr.getvalue())


    def test_main_fails_when_all_youtube_sources_fail_even_if_direct_hls_works(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        rows = [
            ("Existing HLS", "hls.channel", "News", "https://cdn.example.test/live.m3u8"),
            ("YouTube A", "youtube.a", "Music", "https://youtube.com/watch?v=abcdefghijk"),
        ]
        def fake_extract(target):
            if "youtube.com" in target:
                raise RuntimeError("YouTube unavailable")
            return ("Existing HLS", target, "")
        with (
            patch.object(grabber, "parse_sources", return_value=rows),
            patch.object(grabber, "expand_source", side_effect=lambda target: [("", target)]),
            patch.object(grabber, "extract_stream", side_effect=fake_extract)
        ):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                grabber.main()
        self.assertIn("#EXTINF:", stdout.getvalue())
        self.assertIn("https://cdn.example.test/live.m3u8", stdout.getvalue())
        self.assertIn('"youtube_sources": 1', stderr.getvalue())
        self.assertIn('"youtube_ok": 0', stderr.getvalue())
        self.assertIn('"ok": 1', stderr.getvalue())


    def test_main_uses_bounded_workers_and_preserves_source_order(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        rows = [
            ("Channel A", "channel.a", "News", "https://youtube.com/watch?v=abcdefghijk"),
            ("Channel B", "channel.b", "News", "https://youtube.com/watch?v=lmnopqrstuv"),
        ]
        results = [
            {
                "youtube_source": True, "expanded": 1, "failed": 0, "youtube_ok": 1,
                "entries": [("Channel A", "channel.a", "https://cdn.example.test/a.m3u8")],
                "errors": [],
            },
            {
                "youtube_source": True, "expanded": 1, "failed": 0, "youtube_ok": 1,
                "entries": [("Channel B", "channel.b", "https://cdn.example.test/b.m3u8")],
                "errors": [],
            },
        ]

        class ImmediateExecutor:
            def __init__(self, max_workers):
                self.max_workers = max_workers

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def map(self, fn, sources):
                return iter(results)

        with (
            patch.object(grabber, "parse_sources", return_value=rows),
            patch.object(grabber, "ThreadPoolExecutor", side_effect=ImmediateExecutor) as executor,
            redirect_stdout(stdout), redirect_stderr(stderr)
        ):
            grabber.main()

        self.assertEqual(executor.call_args.kwargs["max_workers"], 6)
        output = stdout.getvalue()
        self.assertLess(output.index("Channel A"), output.index("Channel B"))
        self.assertIn("https://cdn.example.test/a.m3u8", output)
        self.assertIn("https://cdn.example.test/b.m3u8", output)
        self.assertIn('"ok": 2', stderr.getvalue())
        self.assertIn('"youtube_ok": 2', stderr.getvalue())
        self.assertIn('"truncated": 0', stderr.getvalue())

    @patch("YouTubeLinkGrabber.extract_stream", return_value=("Video", "https://cdn.example.test/video.m3u8", "abcdefghijk"))
    @patch("YouTubeLinkGrabber.expand_source")
    def test_playlist_at_expansion_cap_reports_truncation(self, expand, extract):
        expand.return_value = [
            (f"Video {index}", f"https://youtube.com/watch?v={index:011d}")
            for index in range(grabber.PLAYLIST_LIMIT)
        ]
        result = grabber.resolve_source((
            "Playlist", "playlist.channel", "Music",
            "https://www.youtube.com/playlist?list=PL1234567890",
        ))
        self.assertEqual(result["expanded"], grabber.PLAYLIST_LIMIT)
        self.assertEqual(result["truncated"], 1)

    @patch("YouTubeLinkGrabber.extract_stream", return_value=("Video", "https://cdn.example.test/video.m3u8", "abcdefghijk"))
    @patch("YouTubeLinkGrabber.expand_source")
    def test_large_independent_video_source_is_not_playlist_truncation(self, expand, extract):
        expand.return_value = [("", "https://youtube.com/watch?v=abcdefghijk")]
        result = grabber.resolve_source((
            "Video", "video.channel", "Music",
            "https://youtube.com/watch?v=abcdefghijk",
        ))
        self.assertEqual(result["truncated"], 0)


if __name__ == "__main__":
    unittest.main()
