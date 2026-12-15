"""Exercise the updater with isolated events and temporary README files."""

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from scripts import update_activity as activity

REPO = "harbor-tools/appointment-booking"
DOCUMENT = (
    "# Harbor Tools\n\n"
    "<!--START_SECTION:activity-->\n"
    "Previous entry\n"
    "<!--END_SECTION:activity-->\n\n"
    "[Full activity](https://github.com/harbor-tools)\n"
)


def issue(number=42, created_at=None):
    event = {
        "type": "IssuesEvent",
        "repo": {"name": REPO},
        "payload": {"action": "opened", "issue": {"number": number}},
    }
    if created_at is not None:
        event["created_at"] = created_at
    return event


def response(events):
    return io.BytesIO(json.dumps(events).encode())


class RenderTests(unittest.TestCase):
    def test_supported_event_links(self):
        cases = [
            (issue(), "Opened issue [#42]", "/issues/42"),
            ({
                "type": "PullRequestEvent", "repo": {"name": REPO},
                "payload": {"action": "closed", "pull_request": {"number": 73, "merged": True}},
            }, "Merged pull request [#73]", "/pull/73"),
            ({
                "type": "PullRequestEvent", "repo": {"name": REPO},
                "payload": {"action": "merged", "number": 15, "pull_request": {"number": 15}},
            }, "Merged pull request [#15]", "/pull/15"),
            ({
                "type": "IssueCommentEvent", "repo": {"name": REPO},
                "payload": {"action": "created", "issue": {"number": 42}, "comment": {"id": 819}},
            }, "Commented on issue [#42]", "/issues/42#issuecomment-819"),
            ({
                "type": "IssueCommentEvent", "repo": {"name": REPO},
                "payload": {"action": "created", "issue": {"number": 73, "pull_request": {}},
                            "comment": {"id": 820}},
            }, "Commented on pull request [#73]", "/pull/73#issuecomment-820"),
            ({
                "type": "ReleaseEvent", "repo": {"name": REPO},
                "payload": {"action": "published", "release": {"name": "Booking 2.0", "tag_name": "v2.0"}},
            }, "Published release [Booking 2.0]", "/releases/tag/v2.0"),
        ]
        for event, text, url in cases:
            with self.subTest(kind=event["type"]):
                line = activity.render_event(event)
                self.assertIn(text, line)
                self.assertIn(url, line)

    def test_untrusted_release_labels_and_tags_are_escaped(self):
        event = {
            "type": "ReleaseEvent", "repo": {"name": REPO},
            "payload": {"action": "published", "release": {
                "name": "<script>\n[Book](javascript:alert(1)) *now*",
                "tag_name": "v2/preview?tab=notes",
            }},
        }
        line = activity.render_event(event)
        self.assertNotIn("<script>", line)
        self.assertNotIn("\n", line)
        self.assertIn(r"\[Book\]\(javascript:alert\(1\)\)", line)
        self.assertIn("&lt;script&gt;", line)
        self.assertIn("v2%2Fpreview%3Ftab%3Dnotes", line)

    def test_unsupported_and_incomplete_events_are_ignored(self):
        bad_issue = issue()
        bad_issue["payload"]["issue"]["number"] = True
        for event in [
            {"type": "PushEvent", "repo": {"name": REPO}},
            {}, bad_issue,
            {**issue(), "repo": None},
            {**issue(), "repo": {"name": 42}},
            {**issue(), "repo": {"name": "malicious.example/x](https://example.com)"}},
            {**issue(), "payload": {"action": "deleted", "issue": {"number": 42}}},
            {**issue(), "payload": {"action": "merged", "issue": {"number": 42}}},
        ]:
            with self.subTest(event=event):
                self.assertIsNone(activity.render_event(event))


class FetchTests(unittest.TestCase):
    @patch.object(activity, "urlopen")
    def test_caps_at_five_and_keeps_api_order_for_ties(self, request):
        request.return_value = response([issue(n) for n in range(70, 62, -1)])
        lines = activity.fetch_activity("gbgabiola", "test-only-token")
        self.assertEqual(len(lines), 5)
        self.assertIn("#70", lines[0])
        self.assertIn("#66", lines[-1])
        request.assert_called_once()
        self.assertEqual(request.call_args.kwargs["timeout"], 30)
        self.assertEqual(request.call_args.args[0].get_header("Authorization"), "Bearer test-only-token")

    @patch.object(activity, "urlopen")
    def test_sorts_newest_first_across_pages(self, request):
        request.side_effect = [
            response([issue(1, "2026-12-14T17:56:30Z"), issue(2, "2026-12-14T22:09:40Z")]
                     + [{"type": "PushEvent"}] * 98),
            response([issue(3, "2026-12-15T16:21:58Z"), issue(4), issue(5, "2026-12-13T09:00:00Z")]),
        ]
        lines = activity.fetch_activity("gbgabiola")
        self.assertEqual([line.split("]")[0] for line in lines],
                         ["Opened issue [#3", "Opened issue [#2", "Opened issue [#1",
                          "Opened issue [#5", "Opened issue [#4"])

    @patch.object(activity, "urlopen")
    def test_paginates_past_unsupported_events(self, request):
        request.side_effect = [
            response([{"type": "PushEvent"}] * 100),
            response([issue(91), issue(90)]),
        ]
        self.assertEqual(len(activity.fetch_activity("gbgabiola")), 2)
        self.assertEqual(request.call_count, 2)
        self.assertTrue(request.call_args.args[0].full_url.endswith("page=2"))

    @patch.object(activity, "urlopen")
    def test_stops_after_three_full_pages(self, request):
        request.side_effect = [response([{"type": "PushEvent"}] * 100) for _ in range(3)]
        self.assertEqual(activity.fetch_activity("gbgabiola"), [])
        self.assertEqual(request.call_count, 3)

    @patch.object(activity, "urlopen")
    def test_empty_feed_stops_pagination(self, request):
        request.return_value = response([])
        self.assertEqual(activity.fetch_activity("gbgabiola"), [])
        request.assert_called_once()

    @patch.object(activity, "urlopen")
    def test_invalid_api_responses_fail(self, request):
        for raw in [b'{"message":"API unavailable"}', b'[null]', b'not json']:
            request.return_value = io.BytesIO(raw)
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                activity.fetch_activity("gbgabiola")


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "README.md"
        self.path.write_text(DOCUMENT, encoding="utf-8")

    @patch.object(activity, "fetch_activity")
    def test_short_shrinking_and_empty_feeds_preserve_surrounding_content(self, fetch):
        prefix = DOCUMENT.split(activity.START)[0]
        suffix = DOCUMENT.split(activity.END)[1]
        for size in [5, 2, 0]:
            fetch.return_value = [activity.render_event(issue(n)) for n in range(1, size + 1)]
            self.assertTrue(activity.update_readme(self.path, "gbgabiola"))
            actual = self.path.read_text()
            self.assertEqual(actual.split(activity.START)[0], prefix)
            self.assertEqual(actual.split(activity.END)[1], suffix)
            self.assertEqual(sum(line[:1].isdigit() for line in actual.splitlines()), size)
            if size == 0:
                self.assertIn(activity.EMPTY, actual)

    @patch.object(activity, "fetch_activity", return_value=[])
    def test_repeated_results_do_not_write(self, fetch):
        activity.update_readme(self.path, "gbgabiola")
        with patch.object(activity.os, "replace") as replace:
            self.assertFalse(activity.update_readme(self.path, "gbgabiola"))
            replace.assert_not_called()

    @patch.object(activity, "fetch_activity")
    def test_invalid_markers_fail_before_fetching(self, fetch):
        for content in [
            "# No markers\n", DOCUMENT + activity.START,
            DOCUMENT.replace(activity.END, ""),
            activity.END + "\n" + activity.START,
            DOCUMENT.replace(activity.START, "Text " + activity.START),
        ]:
            with self.subTest(content=content):
                self.path.write_text(content)
                with self.assertRaises(ValueError):
                    activity.update_readme(self.path, "gbgabiola")
                self.assertEqual(self.path.read_text(), content)
        fetch.assert_not_called()

    @patch.object(activity, "urlopen")
    def test_api_failures_leave_file_unchanged(self, request):
        for error in [
            HTTPError("https://api.github.com", 403, "Forbidden", {}, None),
            URLError("Network unavailable"), TimeoutError("Timed out"),
        ]:
            with self.subTest(error=error):
                request.side_effect = error
                with self.assertRaises(OSError):
                    activity.update_readme(self.path, "gbgabiola")
                self.assertEqual(self.path.read_bytes(), DOCUMENT.encode())

    @patch.object(activity, "fetch_activity", return_value=["Opened issue #42."])
    def test_preserves_crlf_and_permissions(self, fetch):
        self.path.write_bytes(DOCUMENT.replace("\n", "\r\n").encode())
        self.path.chmod(0o644)
        activity.update_readme(self.path, "gbgabiola")
        self.assertNotIn(b"\n", self.path.read_bytes().replace(b"\r\n", b""))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o644)

    def test_replacement_caps_oversized_input(self):
        updated = activity.replace_activity(DOCUMENT, ["Event"] * 8)
        self.assertEqual(updated.count(". Event"), 5)


if __name__ == "__main__":
    unittest.main()
