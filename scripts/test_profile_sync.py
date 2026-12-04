"""Unit tests for profile_sync.py. Run with: python -m unittest discover -s scripts"""

import contextlib
import datetime
import io
import json
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profile_sync as ps  # noqa: E402

NOW = datetime.datetime(2026, 12, 4, 12, 0, tzinfo=datetime.timezone.utc)


def node(name, pushed, desc=None, lang="TypeScript", size=50_000, archived=False):
    return {
        "name": name,
        "url": "https://github.com/Sana-oss/" + name,
        "description": desc,
        "pushedAt": pushed,
        "isArchived": archived,
        "primaryLanguage": {"name": lang} if lang else None,
        "stargazerCount": 0,
        "languages": {"edges": [{"size": size, "node": {"name": lang or "Other"}}]},
    }


def user(*nodes):
    return {"repositories": {"totalCount": len(nodes), "nodes": list(nodes)}}


def cfg(**raw):
    return ps.normalize_config(raw)


def quiet(fn, *args, **kwargs):
    """Call fn with stderr captured; returns (result, stderr text)."""
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        result = fn(*args, **kwargs)
    return result, err.getvalue()


class HelperTests(unittest.TestCase):
    def test_auto_title(self):
        self.assertEqual(ps.auto_title("roster-craft-suite"), "Roster Craft Suite")
        self.assertEqual(ps.auto_title("POS-Mahal"), "POS Mahal")
        self.assertEqual(ps.auto_title("ZAD"), "ZAD")
        self.assertEqual(ps.auto_title("Booking-for-Ramdan"), "Booking for Ramdan")
        self.assertEqual(ps.auto_title("my_cool.app"), "My Cool.app")

    def test_auto_tier_grows_with_code_size(self):
        tiers = [ps.auto_tier(n) for n in (0, 19_999, 20_000, 79_999, 250_000, 700_000, 5_000_000)]
        self.assertEqual(tiers, [1, 1, 2, 2, 4, 5, 5])

    def test_clip_cuts_at_word_boundaries(self):
        text = "Daily room discrepancy reporting tool for Corinthia Hotel Tripoli - static HTML + Supabase"
        self.assertEqual(ps.clip(text, 70), "Daily room discrepancy reporting tool for Corinthia Hotel Tripoli...")
        self.assertEqual(ps.clip(text, 60), "Daily room discrepancy reporting tool for Corinthia Hotel...")  # word ends exactly
        self.assertEqual(ps.clip(text, 66), "Daily room discrepancy reporting tool for Corinthia Hotel...")  # never mid-word
        self.assertEqual(ps.clip("short", 60), "short")
        self.assertEqual(ps.clip("x" * 100, 20), "x" * 17 + "...")  # no spaces: hard cut

    def test_md_text_escapes_table_breakers(self):
        out = ps.md_text("a | b *c* _d_ [e] `f` <g> & h\nnext")
        self.assertNotIn("\n", out)
        self.assertNotIn("|", out.replace("\\|", ""))
        self.assertIn("&lt;g&gt; &amp; h next", out)
        self.assertIn("\\*c\\*", out)

    def test_join_names(self):
        self.assertEqual(ps.join_names([]), "")
        self.assertEqual(ps.join_names(["A"]), "A")
        self.assertEqual(ps.join_names(["A", "B"]), "A and B")
        self.assertEqual(ps.join_names(["A", "B", "C"]), "A, B and C")
        self.assertEqual(ps.join_names(list("ABCDEFG")), "A, B, C, D, E and 2 more")

    def test_replace_block(self):
        text = "x\n<!-- T:START -->\nold\n<!-- T:END -->\ny\n"
        once = ps.replace_block(text, "T", "new")
        self.assertEqual(once, "x\n<!-- T:START -->\n\nnew\n\n<!-- T:END -->\ny\n")
        self.assertEqual(ps.replace_block(once, "T", "new"), once)  # idempotent
        self.assertIsNone(ps.replace_block("no markers", "T", "new"))
        self.assertIsNone(ps.replace_block(text + text, "T", "new"))  # ambiguous
        self.assertIsNone(ps.replace_block("<!-- T:END -->a<!-- T:START -->", "T", "new"))


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        c = cfg()
        self.assertEqual((c["active_days"], c["max_missions"], c["focus_max"]), (45, 8, 3))
        self.assertEqual((c["repos"], c["manual"], c["learning"], c["achievements"]), ({}, [], [], []))

    def test_missing_file_means_all_automatic(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(ps.load_config(os.path.join(d, "profile.json")), cfg())

    def test_invalid_json_names_line_and_column(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "profile.json")
            with open(path, "w") as f:
                f.write('{\n  "active_days": 45,\n}')
            with self.assertRaises(ps.ConfigError) as ctx:
                ps.load_config(path)
        self.assertIn("not valid JSON", str(ctx.exception))
        self.assertRegex(str(ctx.exception), r"line \d+, column \d+")
        self.assertIn("trailing comma", str(ctx.exception))

    def test_bad_values_point_at_the_key(self):
        cases = [
            ([], "JSON object"),
            ({"active_days": 0}, "active_days must be a whole number from 1 to 365"),
            ({"active_days": True}, "active_days"),
            ({"repos": {"ZAD": {"difficulty": 9}}}, "repos.ZAD.difficulty"),
            ({"repos": {"ZAD": {"status": "done"}}}, "repos.ZAD.status must be one of"),
            ({"repos": {"ZAD": "x"}}, "repos.ZAD must be an object"),
            ({"manual": [{"blurb": "x"}]}, "manual[0].title is required"),
            ({"manual": [{"title": "X", "repo": "no-owner"}]}, 'manual[0].repo must look like "owner/name"'),
            ({"manual": {"title": "X"}}, "manual must be a list"),
            ({"learning": [{"note": "x"}]}, "learning[0].title is required"),
            ({"achievements": [{"badge": "B"}]}, "achievements[0].text is required"),
            ({"exclude": [1]}, "exclude"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ps.ConfigError) as ctx:
                    ps.normalize_config(raw)
                self.assertIn(expected, str(ctx.exception))

    def test_unknown_keys_warn_but_help_keys_do_not(self):
        c, err = quiet(ps.normalize_config, {"_help": ["x"], "diffculty": 1,
                                             "repos": {"ZAD": {"diffculty": 3, "_note": "x"}}})
        self.assertIn("'diffculty' in the top level", err)
        self.assertIn("'diffculty' in repos.ZAD", err)
        self.assertNotIn("_help", err)
        self.assertNotIn("_note", err)
        self.assertEqual(c["repos"]["zad"]["difficulty"], 0)

    def test_repo_keys_are_case_insensitive(self):
        self.assertIn("roster-craft-suite", cfg(repos={"Roster-Craft-Suite": {"difficulty": 3}})["repos"])

    def test_shipped_profile_json_is_valid(self):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "profile.json")
        c, err = quiet(ps.load_config, path)
        self.assertEqual(err, "")  # no unknown-key typos in the file we ship
        self.assertEqual([p["title"] for p in c["manual"]], ["Rakiza", "POS Mahal", "Booking for Ramadan"])
        self.assertEqual(c["exclude"], ["movie_recommendation_simulation", "GymManagementSystem"])


class MissionTests(unittest.TestCase):
    def build(self, u, **raw):
        return ps.build_missions(u, "Sana-oss", cfg(**raw), NOW)

    def test_status_follows_recent_pushes(self):
        ms = self.build(user(
            node("fresh", "2026-12-01T00:00:00Z"),
            node("edge", "2026-10-20T12:00:00Z"),   # exactly 45 days
            node("stale", "2026-10-19T00:00:00Z"),  # 46 days
            node("never", None),
        ))
        by = {m.title: m.status for m in ms}
        self.assertEqual(by, {"Fresh": "active", "Edge": "active", "Stale": "complete", "Never": "complete"})

    def test_active_days_is_configurable(self):
        ms = self.build(user(node("a", "2026-11-20T00:00:00Z")), active_days=7)
        self.assertEqual(ms[0].status, "complete")

    def test_archived_is_complete_and_forced_status_wins(self):
        ms = self.build(user(node("old-news", "2026-12-03T00:00:00Z", archived=True),
                             node("quiet", "2025-01-01T00:00:00Z")),
                        repos={"quiet": {"status": "active"}, "old-news": {}})
        by = {m.title: m.status for m in ms}
        self.assertEqual(by, {"Old News": "complete", "Quiet": "active"})
        ms = self.build(user(node("x", "2026-12-03T00:00:00Z")), repos={"x": {"status": "complete"}})
        self.assertEqual(ms[0].status, "complete")

    def test_blurb_priority_override_then_description_then_fallback(self):
        ms = {m.title: m.blurb for m in self.build(
            user(node("a", None, desc="from github"), node("b", None, desc="from github"),
                 node("c", None, desc=None), node("d", None, desc="  ")),
            repos={"a": {"blurb": "mine"}, "b": {"fallback": "unused"}, "c": {"fallback": "fb"}})}
        self.assertEqual(ms, {"A": "mine", "B": "from github", "C": "fb", "D": ""})

    def test_difficulty_override_beats_code_size(self):
        ms = {m.title: m.tier for m in self.build(
            user(node("big", None, size=900_000), node("tiny", None, size=100), node("pinned", None, size=100)),
            repos={"pinned": {"difficulty": 4}})}
        self.assertEqual(ms, {"Big": 5, "Tiny": 1, "Pinned": 4})

    def test_profile_repo_and_excluded_repos_are_hidden(self):
        ms = self.build(user(node("sana-oss", "2026-12-01T00:00:00Z"), node("Scratch", None), node("keep", None)),
                        exclude=["scratch"])
        self.assertEqual([m.title for m in ms], ["Keep"])

    def test_short_and_tag(self):
        ms = self.build(user(node("engineer-survey", None, lang="HTML"), node("zad", None, lang=None)),
                        repos={"engineer-survey": {"short": "Survey"}})
        by = {m.title: (m.short, m.tag) for m in ms}
        self.assertEqual(by, {"Engineer Survey": ("survey", "html"), "Zad": ("zad", "")})

    def test_order_active_first_classified_first_newest_first(self):
        ms = self.build(
            user(node("done-new", "2026-06-01T00:00:00Z"), node("act-old", "2026-11-01T00:00:00Z"),
                 node("act-new", "2026-12-02T00:00:00Z"), node("done-old", "2025-01-01T00:00:00Z")),
            manual=[{"title": "Secret"}])
        self.assertEqual([m.title for m in ms], ["Secret", "Act New", "Act Old", "Done New", "Done Old"])

    def test_private_status_default_forced_and_from_activity(self):
        c = cfg(manual=[{"title": "P", "repo": "Sana-oss/p"}, {"title": "Q", "status": "complete"}])
        ms = {m.title: m.status for m in ps.build_missions(user(), "Sana-oss", c, NOW)}
        self.assertEqual(ms, {"P": "active", "Q": "complete"})  # no info: assume active
        recent = {"sana-oss/p": ("2026-12-03T00:00:00Z", False)}
        old = {"sana-oss/p": ("2026-01-03T00:00:00Z", False)}
        gone = {"sana-oss/p": ("2026-12-03T00:00:00Z", True)}
        for info, expected in ((recent, "active"), (old, "complete"), (gone, "complete")):
            m = [m for m in ps.build_missions(user(), "Sana-oss", c, NOW, info) if m.title == "P"][0]
            self.assertEqual(m.status, expected)

    def test_manual_entry_with_a_url_is_a_normal_linked_row(self):
        c = cfg(manual=[{"title": "POS Mahal", "url": "https://github.com/Sana-oss/POS-Mahal",
                         "blurb": "Point-of-sale system", "difficulty": 3, "status": "complete"}])
        m = ps.build_missions(user(), "Sana-oss", c, NOW)[0]
        self.assertEqual((m.url, m.classified, m.status), ("https://github.com/Sana-oss/POS-Mahal", False, "complete"))
        row = ps.mission_row(m)
        self.assertTrue(row.startswith("| [**POS Mahal**](https://github.com/Sana-oss/POS-Mahal)<br />"))
        self.assertNotIn("Classified", row)

    def test_manual_entry_is_dropped_when_a_public_repo_of_that_name_appears(self):
        c = cfg(manual=[{"title": "Booking for Ramadan", "url": "https://github.com/Sana-oss/Booking-for-Ramdan"}],
                repos={"booking-for-ramdan": {"title": "Booking for Ramadan", "difficulty": 2}})
        self.assertEqual(len(ps.build_missions(user(), "Sana-oss", c, NOW)), 1)
        public = ps.build_missions(user(node("Booking-for-Ramdan", "2025-01-01T00:00:00Z")), "Sana-oss", c, NOW)
        self.assertEqual(len(public), 1)
        self.assertEqual((public[0].title, public[0].tier), ("Booking for Ramadan", 2))  # repos tweak applies

    def test_manual_entry_url_must_be_a_web_address(self):
        for bad in ("javascript:alert(1)", "github.com/x", "https://a b"):
            with self.subTest(url=bad):
                with self.assertRaises(ps.ConfigError) as ctx:
                    cfg(manual=[{"title": "X", "url": bad}])
                self.assertIn("manual[0].url", str(ctx.exception))

    def test_private_mission_has_no_link_and_is_classified(self):
        m = self.build(user(), manual=[{"title": "Rakiza", "blurb": "b", "tag": "t", "difficulty": 5}])[0]
        self.assertEqual((m.url, m.classified, m.tier, m.tag, m.short), ("", True, 5, "t", "rakiza"))

    def test_private_entry_disappears_once_the_repo_is_public(self):
        raw = dict(manual=[{"title": "Rakiza"}, {"title": "Other", "repo": "Sana-oss/hidden-thing"}])
        ms = self.build(user(node("rakiza", "2026-12-01T00:00:00Z"), node("hidden-thing", None)), **raw)
        self.assertEqual(sorted(m.title for m in ms), ["Hidden Thing", "Rakiza"])
        self.assertTrue(all(not m.classified for m in ms))
        self.assertTrue(all(m.url for m in ms))

    def test_tolerates_sparse_nodes(self):
        self.assertEqual(self.build(user({"stargazerCount": 3}, {"name": "x"}))[0].title, "X")
        self.assertEqual(self.build({}), [])


class RenderTests(unittest.TestCase):
    def mission(self, **kw):
        base = dict(title="ZAD", short="zad", blurb="Islamic app", url="https://github.com/Sana-oss/ZAD",
                    status="active", tier=2, tag="typescript", pushed="2026-12-01T00:00:00Z")
        base.update(kw)
        return ps.Mission(**base)

    def test_repo_row_matches_the_readme_format(self):
        self.assertEqual(
            ps.mission_row(self.mission()),
            "| [**ZAD**](https://github.com/Sana-oss/ZAD)<br /><sub>Islamic app</sub> | `★★☆☆☆` | "
            "![In progress](https://img.shields.io/badge/IN%20PROGRESS-FFB000?style=flat-square&labelColor=0a0e17)"
            " | `+200 XP` |")

    def test_classified_row_and_top_tier(self):
        row = ps.mission_row(self.mission(title="Rakiza", url="", classified=True, tier=5, status="complete",
                                          blurb=""))
        self.assertTrue(row.startswith("| **Rakiza** ![Classified](https://img.shields.io/badge/CLASSIFIED-"))
        self.assertIn("| `HIGH` |", row)
        self.assertIn("![Complete](", row)
        self.assertTrue(row.endswith("| `+500 XP` |"))
        self.assertNotIn("<sub>", row)

    def test_rows_cannot_break_the_table(self):
        row = ps.mission_row(self.mission(title="A | B", blurb="x | y\nz " + "w" * 200))
        self.assertEqual(row.count("|") - row.count("\\|"), 5)
        self.assertEqual(len(row.splitlines()), 1)
        self.assertIn("...", row)

    def test_missions_table_caps_rows_and_handles_empty(self):
        ms = [self.mission(title="M%d" % i) for i in range(5)]
        table = ps.render_missions(ms, cfg(max_missions=3)).splitlines()
        self.assertEqual(len(table), 2 + 3)
        self.assertIn("No missions yet", ps.render_missions([], cfg()))

    def test_achievements_unlock_and_count(self):
        done = [self.mission(title=t, status="complete") for t in ("A", "B", "C")]
        act = [self.mission(title="D"), self.mission(title="E")]
        table = ps.render_achievements(done + act, cfg(
            achievements=[{"badge": "Ramadan Runner", "text": "Built [X](https://x.test) | really"}]))
        self.assertIn("| **Data Dump** | Shipped 3 projects: A, B and C | ![Unlocked]", table)
        self.assertIn("| **Ramadan Runner** | Built [X](https://x.test) \\| really | ![Unlocked]", table)
        self.assertIn("| **Mission Control** | Running 2 active missions: D and E | ![In progress]", table)
        rows = [line for line in table.splitlines() if line.startswith("| **")]
        self.assertEqual([r.split("**")[1] for r in rows],
                         ["First Boot", "Data Dump", "Ramadan Runner", "Mission Control"])

    def test_achievements_in_progress_and_standby(self):
        table = ps.render_achievements([self.mission(status="complete")], cfg())
        self.assertIn("Ship 3 projects (1 so far)", table)
        self.assertIn("![Standby]", table)
        self.assertIn("No active missions right now", table)
        one = ps.render_achievements([self.mission()], cfg())
        self.assertIn("Running 1 active mission: ZAD", one)

    def test_focus_panel_content_and_height(self):
        ms = [self.mission(title="Rakiza", url="", classified=True, tag="smart construction"),
              self.mission(title="Corinthia Discrepancy Reporting Tool", tag="html"),
              self.mission(), self.mission(title="Fourth")]
        c = cfg(learning=[{"title": "n8n automation", "note": "workflows // triggers"}])
        svg = ps.render_focus(ms, c, "Sana-oss")
        root = ET.fromstring(svg)
        text = "".join(root.itertext())
        for expected in ("Rakiza", "// smart construction", "CLASSIFIED", "Corinthia Discrepancy Reporting Tool",
                         "// html", "IN PROGRESS", "ZAD", "n8n automation", "workflows // triggers", "LEVELING UP"):
            self.assertIn(expected, text)
        self.assertNotIn("Fourth", text)  # focus_max defaults to 3
        # the original three-row layout is 328px tall
        self.assertEqual(root.get("height"), "328")
        self.assertEqual(root.get("viewBox"), "0 0 900 328")

    def test_focus_panel_grows_and_shrinks_with_content(self):
        one = ET.fromstring(ps.render_focus([self.mission()], cfg(), "x")).get("height")
        three = ET.fromstring(ps.render_focus([self.mission()] * 3, cfg(), "x")).get("height")
        with_learning = ET.fromstring(ps.render_focus(
            [self.mission()], cfg(learning=[{"title": "T"}]), "x")).get("height")
        self.assertLess(int(one), int(three))
        self.assertLess(int(one), int(with_learning))

    def test_focus_panel_empty_states_and_escaping(self):
        svg = ps.render_focus([], cfg(), "x")
        ET.fromstring(svg)
        self.assertIn("no active missions, standing by", svg)
        nasty = self.mission(title='<b>"&</b>', tag="c&c")
        svg = ps.render_focus([nasty], cfg(learning=[{"title": "<i>", "note": "a&b"}]), "x")
        ET.fromstring(svg)
        self.assertNotIn("<b>", svg)
        self.assertNotIn("<i>", svg)

    def test_focus_panel_drops_tag_and_note_that_would_overflow(self):
        long_title = "X" * 44
        svg = ps.render_focus([self.mission(title=long_title, tag="javascript")], cfg(), "x")
        self.assertNotIn("// javascript", svg)
        svg = ps.render_focus([], cfg(learning=[{"title": "L" * 44, "note": "dropped"}]), "x")
        self.assertNotIn("dropped", svg)  # no room left: omitted rather than shown as a stub
        svg = ps.render_focus([], cfg(learning=[{"title": "L" * 30, "note": "word " * 20}]), "x")
        self.assertIn("word word", svg)
        self.assertIn("...", svg)  # truncated, never overflowing the status bar

    def test_banner_tagline(self):
        svg = '<text>&gt; active missions: <!--M:START-->old<!--M:END--><tspan>_</tspan></text>'
        ms = [self.mission(short="rakiza"), self.mission(short="zad"), self.mission(short="done", status="complete")]
        self.assertEqual(ps.update_banner(svg, ms),
                         '<text>&gt; active missions: <!--M:START-->rakiza // zad<!--M:END--><tspan>_</tspan></text>')
        self.assertIn("standing by", ps.update_banner(svg, []))
        many = [self.mission(short="m%d" % i * 3) for i in range(9)]
        label = ps.update_banner(svg, many).split("<!--M:START-->")[1].split("<!--M:END-->")[0]
        self.assertLessEqual(len(label), ps.TAGLINE_LIMIT)
        self.assertIsNone(ps.update_banner("<text>no markers</text>", ms))
        self.assertIn("a&amp;b", ps.update_banner(svg, [self.mission(short="a&b")]))


class SyncTests(unittest.TestCase):
    README = ("# hi\n<!-- MISSIONS:START -->\nstale\n<!-- MISSIONS:END -->\nmid\n"
              "<!-- ACHIEVEMENTS:START -->\nstale\n<!-- ACHIEVEMENTS:END -->\nend\n")
    BANNER = '<svg xmlns="http://www.w3.org/2000/svg"><text><!--M:START-->x<!--M:END--></text></svg>'
    PROFILE = {"manual": [{"title": "Rakiza", "blurb": "Secret thing", "difficulty": 5}],
               "learning": [{"title": "n8n"}]}

    def setup_root(self, d, profile=PROFILE, readme=README):
        os.makedirs(os.path.join(d, "assets"))
        files = {"README.md": readme, "assets/banner.svg": self.BANNER,
                 "profile.json": json.dumps(profile) if profile is not None else None}
        for name, content in files.items():
            if content is not None:
                with open(os.path.join(d, name), "w", encoding="utf-8") as f:
                    f.write(content)

    def read(self, d, name):
        with open(os.path.join(d, name), encoding="utf-8") as f:
            return f.read()

    def data(self):
        return user(node("ZAD", "2026-12-01T00:00:00Z", desc="Islamic app"),
                    node("POS-Mahal", "2025-01-01T00:00:00Z"))

    def test_writes_every_generated_section_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            self.setup_root(d)
            changed = ps.sync(self.data(), "Sana-oss", d, now=NOW)
            self.assertEqual(changed, ["README.md", "assets/focus.svg", "assets/banner.svg"])
            readme = self.read(d, "README.md")
            self.assertIn("**Rakiza** ![Classified]", readme)
            self.assertIn("[**ZAD**](https://github.com/Sana-oss/ZAD)", readme)
            self.assertIn("Running 2 active missions: Rakiza and ZAD", readme)
            self.assertNotIn("stale", readme)
            self.assertTrue(readme.startswith("# hi\n") and readme.endswith("end\n"))
            self.assertIn("rakiza // zad", self.read(d, "assets/banner.svg"))
            ET.fromstring(self.read(d, "assets/focus.svg"))
            ET.fromstring(self.read(d, "assets/banner.svg"))
            self.assertEqual(ps.sync(self.data(), "Sana-oss", d, now=NOW), [])

    def test_follows_the_data(self):
        with tempfile.TemporaryDirectory() as d:
            self.setup_root(d)
            ps.sync(self.data(), "Sana-oss", d, now=NOW)
            later = NOW + datetime.timedelta(days=60)  # ZAD goes quiet
            changed = ps.sync(self.data(), "Sana-oss", d, now=later)
            self.assertIn("README.md", changed)
            self.assertIn("Running 1 active mission: Rakiza", self.read(d, "README.md"))
            self.assertNotIn("zad", self.read(d, "assets/banner.svg"))

    def test_private_activity_lookup_is_used_and_only_for_status(self):
        profile = {"manual": [{"title": "Rakiza", "blurb": "Secret thing", "repo": "Sana-oss/rakiza"}]}
        seen = []

        def lookup(repo):
            seen.append(repo)
            return ("2025-01-01T00:00:00Z", False)

        with tempfile.TemporaryDirectory() as d:
            self.setup_root(d, profile)
            ps.sync(self.data(), "Sana-oss", d, now=NOW, lookup_private=lookup)
            readme = self.read(d, "README.md")
        self.assertEqual(seen, ["Sana-oss/rakiza"])
        self.assertIn("Running 1 active mission: ZAD", readme)  # Rakiza is stale now
        self.assertNotIn("rakiza\n", readme.lower().replace("**rakiza**", ""))  # repo slug never printed

    def test_bad_profile_json_leaves_everything_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            self.setup_root(d, None)
            with open(os.path.join(d, "profile.json"), "w") as f:
                f.write('{"focus_max": 99}')
            with self.assertRaises(ps.ConfigError) as ctx:
                ps.sync(self.data(), "Sana-oss", d, now=NOW)
            self.assertIn("profile.json: focus_max must be a whole number from 1 to 6", str(ctx.exception))
            self.assertEqual(self.read(d, "README.md"), self.README)
            self.assertFalse(os.path.exists(os.path.join(d, "assets", "focus.svg")))

    def test_missing_markers_or_files_warn_instead_of_crashing(self):
        with tempfile.TemporaryDirectory() as d:
            self.setup_root(d, readme="# no markers\n")
            changed, err = quiet(ps.sync, self.data(), "Sana-oss", d, now=NOW)
            self.assertEqual(self.read(d, "README.md"), "# no markers\n")
            self.assertIn("MISSIONS:START", err)
            self.assertIn("ACHIEVEMENTS:START", err)
            self.assertEqual(changed, ["assets/focus.svg", "assets/banner.svg"])
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "assets"))
            changed, err = quiet(ps.sync, self.data(), "Sana-oss", d, now=NOW)  # no README, no profile.json
            self.assertEqual(changed, ["assets/focus.svg"])
            self.assertIn("README.md not found", err)

    def test_repo_description_edit_flows_through(self):
        with tempfile.TemporaryDirectory() as d:
            self.setup_root(d)
            ps.sync(self.data(), "Sana-oss", d, now=NOW)
            edited = user(node("ZAD", "2026-12-01T00:00:00Z", desc="Daily Quran companion"),
                          node("POS-Mahal", "2025-01-01T00:00:00Z"))
            self.assertIn("README.md", ps.sync(edited, "Sana-oss", d, now=NOW))
            self.assertIn("Daily Quran companion", self.read(d, "README.md"))


if __name__ == "__main__":
    unittest.main()
