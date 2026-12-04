"""Unit tests for gen_telemetry.py. Run with: python -m unittest discover -s scripts"""

import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
import xml.etree.ElementTree as ET
from email.message import Message
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gen_telemetry as gt  # noqa: E402


GOOD = b'{"data":{"user":{"login":"Sana-oss"}}}'

SAMPLE_USER = {
    "followers": {"totalCount": 2},
    "repositories": {
        "totalCount": 2,
        "nodes": [
            {"stargazerCount": 5, "languages": {"edges": [
                {"size": 300, "node": {"name": "JavaScript"}},
                {"size": 100, "node": {"name": "CSS"}},
            ]}},
            {"stargazerCount": 0, "languages": {"edges": [
                {"size": 100, "node": {"name": "HTML"}},
            ]}},
        ],
    },
    "contributionsCollection": {
        "totalCommitContributions": 42,
        "totalPullRequestContributions": 7,
        "totalIssueContributions": 3,
        "contributionCalendar": {
            "totalContributions": 25,
            "weeks": [
                {"contributionDays": [
                    {"weekday": 5, "contributionCount": 3},
                    {"weekday": 6, "contributionCount": 1},
                ]},
                {"contributionDays": [
                    {"weekday": i, "contributionCount": i} for i in range(7)
                ]},
            ],
        },
    },
}


class FakeResponse:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self) -> bytes:
        return self.data


def http_error(code: int, body: bytes = b"", retry_after: str | None = None):
    headers = Message()
    if retry_after:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(
        "https://api.github.com/graphql", code, "error", headers, io.BytesIO(body)
    )


class QueryTests(unittest.TestCase):
    def test_query_requests_weekday(self):
        self.assertIn("weekday contributionCount", gt.QUERY)

    def test_query_uses_scope_consistent_contribution_counts(self):
        for field in ("totalCommitContributions", "totalPullRequestContributions",
                      "totalIssueContributions"):
            self.assertIn(field, gt.QUERY)
        self.assertNotIn("pullRequests(states:MERGED)", gt.QUERY)
        self.assertNotIn("issues{totalCount}", gt.QUERY)

    def test_query_requests_repository_pagination(self):
        self.assertIn("after:$cursor", gt.QUERY)
        self.assertIn("pageInfo{hasNextPage endCursor}", gt.QUERY)


class SvgTests(unittest.TestCase):
    def test_tile_labels_shared_between_live_and_placeholder(self):
        def labels(svg):
            return re.findall(
                r'font-size="11"[^>]*text-anchor="middle"[^>]*>([^<]+)</text>', svg
            )

        expected = [label for label, _ in gt.TILES]
        self.assertEqual(len(expected), 6)
        self.assertEqual(labels(gt.telemetry_svg(SAMPLE_USER, "Sana-oss")), expected)
        self.assertEqual(labels(gt.telemetry_svg(None, "Sana-oss")), expected)

    def test_telemetry_tiles_and_placeholder(self):
        live = gt.telemetry_svg(SAMPLE_USER, "Sana-oss")
        for value in ("42", "7", "3", "5", "2"):
            self.assertIn(">%s</text>" % value, live)
        self.assertIn("Sana-oss", live)

        pending = gt.telemetry_svg(None, "Sana-oss")
        self.assertIn("SYNC PENDING", pending)
        self.assertIn(">--</text>", pending)

    def test_languages_percentages(self):
        svg = gt.languages_svg(SAMPLE_USER, "Sana-oss")
        self.assertIn("JAVASCRIPT", svg)
        self.assertIn("60.0%", svg)
        self.assertIn("20.0%", svg)

    def test_activity_aligns_partial_weeks_by_weekday(self):
        svg = gt.activity_svg(SAMPLE_USER, "Sana-oss")
        cells = [
            (int(x), int(y), fill)
            for x, y, fill in re.findall(
                r'<rect x="(\d+)" y="(\d+)" width="11" height="11" rx="2" fill="(#[0-9a-fA-F]{6})"/>',
                svg,
            )
        ]
        self.assertEqual(len(cells), 14)
        first = [fill for x, y, fill in cells if x == 79]
        self.assertEqual(len(first), 7)
        self.assertEqual(first[:5], ["#0f1c2e"] * 5)
        self.assertEqual(first[5], "#0a7f8a")  # Fri, count 3
        self.assertEqual(first[6], "#0e3a40")  # Sat, count 1
        second = [fill for x, y, fill in cells if x == 93]
        self.assertEqual(second[0], "#0f1c2e")
        self.assertEqual(second[-1], "#00F2FF")

    def test_placeholder_activity_is_52_weeks(self):
        svg = gt.activity_svg(None, "Sana-oss")
        self.assertEqual(svg.count('width="11" height="11"'), 52 * 7)
        self.assertIn("SYNC PENDING", svg)

    def test_all_svgs_are_well_formed_xml(self):
        for user in (None, SAMPLE_USER):
            for fn in (gt.telemetry_svg, gt.languages_svg, gt.activity_svg, gt.recent_svg):
                with self.subTest(user=bool(user), fn=fn.__name__):
                    ET.fromstring(fn(user, "Sana-oss"))

    def test_query_requests_recent_repo_fields(self):
        for field in ("name", "description", "pushedAt", "primaryLanguage{name}"):
            self.assertIn(field, gt.QUERY)

    def test_recent_repos_newest_first_without_profile_repo(self):
        user = {"repositories": {"nodes": [
            {"name": "old", "pushedAt": "2025-01-01T00:00:00Z"},
            {"name": "Sana-oss", "pushedAt": "2026-12-01T00:00:00Z"},
            {"name": "new", "pushedAt": "2026-06-01T00:00:00Z"},
            {"name": "mid", "pushedAt": "2026-01-01T00:00:00Z"},
            {"name": "older", "pushedAt": "2024-01-01T00:00:00Z"},
            {"name": "oldest", "pushedAt": "2023-01-01T00:00:00Z"},
        ]}}
        self.assertEqual([r["name"] for r in gt.recent_repos(user, "sana-oss")],
                         ["new", "mid", "old", "older"])

    def test_recent_svg_renders_and_escapes(self):
        user = {"repositories": {"nodes": [{
            "name": "ZAD", "pushedAt": "2026-11-30T10:00:00Z", "stargazerCount": 4,
            "primaryLanguage": {"name": "TypeScript"},
            "description": "Tool <beta> & " + "x" * 200,
        }]}}
        svg = gt.recent_svg(user, "Sana-oss")
        ET.fromstring(svg)
        self.assertIn("&gt; ZAD", svg)
        self.assertIn("TYPESCRIPT  |  4 STARS  |  PUSHED 2026-11-30", svg)
        self.assertIn("&lt;beta&gt; &amp;", svg)
        self.assertIn("...", svg)
        self.assertIn("SYNC PENDING", gt.recent_svg(None, "Sana-oss"))

    def test_escapes_login_and_special_characters(self):
        svg = gt.telemetry_svg(None, '<script>"x"</script>')
        self.assertNotIn("<script>", svg)
        self.assertIn("&lt;script&gt;", svg)


class SyncTests(unittest.TestCase):
    def test_strip_stamp_normalizes_date(self):
        current = gt.telemetry_svg(SAMPLE_USER, "Sana-oss")
        with patch.object(gt, "stamp", return_value="SYNCED 2099-01-01 UTC"):
            older = gt.telemetry_svg(SAMPLE_USER, "Sana-oss")
        self.assertNotEqual(current, older)
        self.assertEqual(gt.strip_stamp(current), gt.strip_stamp(older))

    def test_main_skips_write_when_only_stamp_changed(self):
        args = ["--login", "Sana-oss", "--token", "t"]
        with tempfile.TemporaryDirectory() as out:
            with patch.object(gt, "fetch", return_value=SAMPLE_USER):
                gt.main(args + ["--out", out])
            path = os.path.join(out, "telemetry.svg")
            with open(path, encoding="utf-8") as f:
                before = f.read()
            with patch.object(gt, "stamp", return_value="SYNCED 2099-01-01 UTC"):
                with patch.object(gt, "fetch", return_value=SAMPLE_USER):
                    gt.main(args + ["--out", out])
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), before)

    def test_main_rewrites_when_values_change(self):
        args = ["--login", "Sana-oss", "--token", "t"]
        with tempfile.TemporaryDirectory() as out:
            with patch.object(gt, "fetch", return_value=SAMPLE_USER):
                gt.main(args + ["--out", out])
            path = os.path.join(out, "telemetry.svg")
            with open(path, encoding="utf-8") as f:
                before = f.read()
            changed = dict(SAMPLE_USER)
            changed["followers"] = {"totalCount": 99}
            with patch.object(gt, "fetch", return_value=changed):
                gt.main(args + ["--out", out])
            with open(path, encoding="utf-8") as f:
                self.assertNotEqual(f.read(), before)


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.sleep_patcher = patch.object(gt.time, "sleep")
        self.sleep = self.sleep_patcher.start()
        self.addCleanup(self.sleep_patcher.stop)

    def test_retries_transient_http_error(self):
        effects = [http_error(503), http_error(503), FakeResponse(GOOD)]
        with patch.object(gt.urllib.request, "urlopen", side_effect=effects) as call:
            user = gt.fetch("Sana-oss", "token")
        self.assertEqual(user, {"login": "Sana-oss"})
        self.assertEqual(call.call_count, 3)
        self.assertEqual(self.sleep.call_count, 2)

    def test_follows_repository_pagination(self):
        def page(names, cursor):
            payload = {"data": {"user": {"repositories": {
                "totalCount": 2,
                "pageInfo": {"hasNextPage": bool(cursor), "endCursor": cursor},
                "nodes": [{"stargazerCount": len(n), "languages": {"edges": [
                    {"size": 1, "node": {"name": n}}
                ]}} for n in names],
            }}}}
            return FakeResponse(json.dumps(payload).encode())

        effects = [page(["one"], "cursor-2"), page(["two"], None)]
        with patch.object(gt.urllib.request, "urlopen", side_effect=effects) as call:
            user = gt.fetch("Sana-oss", "token")
        self.assertEqual(call.call_count, 2)
        self.assertEqual(
            [n["languages"]["edges"][0]["node"]["name"]
             for n in user["repositories"]["nodes"]],
            ["one", "two"],
        )

    def test_honors_and_caps_retry_after(self):
        effects = [http_error(429, retry_after="3600"), FakeResponse(GOOD)]
        with patch.object(gt.urllib.request, "urlopen", side_effect=effects):
            gt.fetch("Sana-oss", "token")
        self.assertEqual(self.sleep.call_args.args[0], 60)

    def test_permanent_http_error_fails_fast(self):
        with patch.object(gt.urllib.request, "urlopen",
                          side_effect=http_error(401, b'{"message":"Bad credentials"}')) as call:
            with self.assertRaises(SystemExit) as ctx:
                gt.fetch("Sana-oss", "bad-token")
        self.assertEqual(call.call_count, 1)
        self.assertIn("HTTP 401", str(ctx.exception))
        self.assertIn("Bad credentials", str(ctx.exception))

    def test_retries_graphql_rate_limit(self):
        effects = [FakeResponse(b'{"errors":[{"message":"API rate limit exceeded"}]}'),
                   FakeResponse(GOOD)]
        with patch.object(gt.urllib.request, "urlopen", side_effect=effects) as call:
            self.assertEqual(gt.fetch("Sana-oss", "token"), {"login": "Sana-oss"})
        self.assertEqual(call.call_count, 2)

    def test_retries_network_error(self):
        effects = [OSError("DNS fail"), FakeResponse(GOOD)]
        with patch.object(gt.urllib.request, "urlopen", side_effect=effects) as call:
            self.assertEqual(gt.fetch("Sana-oss", "token"), {"login": "Sana-oss"})
        self.assertEqual(call.call_count, 2)

    def test_gives_up_after_max_attempts(self):
        effects = [OSError("down")] * gt.MAX_ATTEMPTS
        with patch.object(gt.urllib.request, "urlopen", side_effect=effects) as call:
            with self.assertRaises(SystemExit) as ctx:
                gt.fetch("Sana-oss", "token")
        self.assertEqual(call.call_count, gt.MAX_ATTEMPTS)
        self.assertIn("gave up after 3 attempts", str(ctx.exception))

    def test_rejects_bad_payload(self):
        with patch.object(gt.urllib.request, "urlopen",
                          side_effect=[FakeResponse(b'{"data":{}}')]):
            with self.assertRaises(SystemExit) as ctx:
                gt.fetch("Sana-oss", "token")
        self.assertIn("missing data.user", str(ctx.exception))


class ProfileSyncWiringTests(unittest.TestCase):
    README = "<!-- MISSIONS:START -->\nx\n<!-- MISSIONS:END -->\n"

    def make_root(self, d, profile='{"private":[{"title":"Rakiza"}]}'):
        os.makedirs(os.path.join(d, "assets"))
        with open(os.path.join(d, "README.md"), "w", encoding="utf-8") as f:
            f.write(self.README)
        with open(os.path.join(d, "profile.json"), "w", encoding="utf-8") as f:
            f.write(profile)

    def run_main(self, root, out, extra=()):
        with patch.object(gt, "fetch", return_value=SAMPLE_USER):
            return gt.main(["--login", "Sana-oss", "--token", "t", "--out", out,
                            "--profile-root", root, *extra])

    def test_query_requests_archived_flag(self):
        self.assertIn("isArchived", gt.QUERY)

    def test_profile_root_syncs_the_generated_sections(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as out:
            self.make_root(root)
            self.assertEqual(self.run_main(root, out), 0)
            with open(os.path.join(root, "README.md"), encoding="utf-8") as f:
                self.assertIn("**Rakiza**", f.read())
            self.assertTrue(os.path.exists(os.path.join(root, "assets", "focus.svg")))

    def test_without_profile_root_nothing_but_the_svgs_is_touched(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as out:
            self.make_root(root)
            with patch.object(gt, "fetch", return_value=SAMPLE_USER):
                self.assertEqual(gt.main(["--token", "t", "--out", out]), 0)
            with open(os.path.join(root, "README.md"), encoding="utf-8") as f:
                self.assertEqual(f.read(), self.README)

    def test_placeholder_mode_never_rewrites_the_profile(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as out:
            self.make_root(root)
            self.assertEqual(gt.main(["--placeholder", "--out", out, "--profile-root", root]), 0)
            with open(os.path.join(root, "README.md"), encoding="utf-8") as f:
                self.assertEqual(f.read(), self.README)

    def test_bad_profile_json_fails_the_run_but_keeps_telemetry_and_profile(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as out:
            self.make_root(root, profile='{"active_days": "soon"}')
            buf = io.StringIO()
            with patch("sys.stdout", buf), patch("sys.stderr", io.StringIO()):
                rc = self.run_main(root, out)
            self.assertEqual(rc, 1)
            self.assertIn("::error file=profile.json", buf.getvalue())
            self.assertIn("active_days must be a whole number", buf.getvalue())
            self.assertEqual(sorted(os.listdir(out)),
                             ["activity.svg", "languages.svg", "recent.svg", "telemetry.svg"])
            with open(os.path.join(root, "README.md"), encoding="utf-8") as f:
                self.assertEqual(f.read(), self.README)

    def test_private_token_enables_activity_lookup(self):
        profile = '{"private":[{"title":"Rakiza","repo":"Sana-oss/rakiza"}]}'
        stale = {"pushedAt": "2020-01-01T00:00:00Z", "isArchived": False}
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as out:
            self.make_root(root, profile)
            with patch.object(gt, "graphql", return_value=stale) as call:
                self.assertEqual(self.run_main(root, out, ["--private-token", "pat"]), 0)
            self.assertEqual(call.call_args.args[1:], ("pat", "repository"))
            with open(os.path.join(root, "README.md"), encoding="utf-8") as f:
                self.assertIn("![Complete]", f.read())  # no activity for years

    def test_private_lookup_failure_is_a_warning_not_an_error(self):
        err = io.StringIO()
        with patch.object(gt, "graphql", side_effect=SystemExit(
                "gen_telemetry: GitHub GraphQL error: Could not resolve Sana-oss/rakiza")):
            with patch("sys.stderr", err):
                self.assertIsNone(gt.private_lookup("pat")("Sana-oss/rakiza"))
        self.assertIn("could not read private repo activity", err.getvalue())
        self.assertNotIn("Sana-oss/rakiza", err.getvalue())  # never print the private slug
        with patch.object(gt, "graphql", return_value=None):
            self.assertIsNone(gt.private_lookup("pat")("Sana-oss/rakiza"))

    def test_private_lookup_returns_only_activity_facts(self):
        node = {"pushedAt": "2026-12-01T00:00:00Z", "isArchived": True, "name": "ignored"}
        with patch.object(gt, "graphql", return_value=node):
            self.assertEqual(gt.private_lookup("pat")("Sana-oss/rakiza"),
                             ("2026-12-01T00:00:00Z", True))

    def test_token_is_not_used_for_the_main_profile_query(self):
        with patch.object(gt.urllib.request, "urlopen", side_effect=[FakeResponse(GOOD)]) as call:
            gt.fetch("Sana-oss", "public-token")
        self.assertEqual(call.call_args.args[0].get_header("Authorization"), "bearer public-token")


class CliTests(unittest.TestCase):
    def test_flags_override_env_defaults(self):
        with patch.dict(os.environ, {"PROFILE_LOGIN": "env-login", "GH_TOKEN": "env-token"}):
            args = gt.build_parser().parse_args(
                ["--login", "flag-login", "--token", "flag-token",
                 "--out", "somewhere", "--placeholder"]
            )
        self.assertEqual((args.login, args.token, args.out, args.placeholder),
                         ("flag-login", "flag-token", "somewhere", True))

    def test_env_defaults(self):
        with patch.dict(os.environ, {"PROFILE_LOGIN": "env-login", "GH_TOKEN": "env-token"}):
            args = gt.build_parser().parse_args([])
        self.assertEqual((args.login, args.token), ("env-login", "env-token"))
        self.assertFalse(args.placeholder)
        self.assertEqual(args.out, gt.DEFAULT_OUT)

    def test_main_writes_svgs_with_live_data(self):
        with tempfile.TemporaryDirectory() as out:
            with patch.object(gt, "fetch", return_value=SAMPLE_USER) as fetch:
                self.assertEqual(
                    gt.main(["--login", "cli-login", "--token", "cli-token", "--out", out]), 0
                )
            fetch.assert_called_once_with("cli-login", "cli-token")
            self.assertEqual(
                sorted(os.listdir(out)),
                ["activity.svg", "languages.svg", "recent.svg", "telemetry.svg"],
            )
            with open(os.path.join(out, "telemetry.svg"), encoding="utf-8") as f:
                self.assertIn("cli-login", f.read())

    def test_main_uses_placeholders_without_token(self):
        with tempfile.TemporaryDirectory() as out:
            with patch.dict(os.environ, {}, clear=True):
                with patch.object(gt, "fetch", side_effect=AssertionError("API called")):
                    self.assertEqual(gt.main(["--out", out]), 0)
            with open(os.path.join(out, "telemetry.svg"), encoding="utf-8") as f:
                self.assertIn("SYNC PENDING", f.read())


if __name__ == "__main__":
    unittest.main()
