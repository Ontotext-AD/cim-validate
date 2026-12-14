"""Offline tests for the landing page pieces. Run: python3 -m unittest discover -s tests

Standard library only. Nothing here touches the network: description fetching
takes an injected ``fetch`` callable.
"""
import sys
import tempfile
import re
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import dashboard_config as dc  # noqa: E402
import landing_cards as lc  # noqa: E402
import pages_descriptions as pd  # noqa: E402

PAGE = (
    '<html><head><meta property="og:description" '
    'content="Repository about &quot;things&quot;. - entsoe/CGMES-AP">'
    '<meta name="description" content="other"></head></html>'
)
SETTINGS = {
    "fetch_descriptions": True,
    "fetch_timeout_seconds": 5.0,
    "cache_dir": ".cache/pages",
    "fail_on_fetch_error": False,
    "allowed_hosts": ["github.com", "raw.githubusercontent.com"],
}
REPO = {"id": "cgmes-ap", "github_repository": "entsoe/CGMES-AP", "github_ref": "main"}


def family(**extra):
    return {"id": "CGMES", "title": "CGMES", "shacl_dirs": ["CGMES/SHACL"], **extra}


def ok_fetch(body):
    return lambda url, timeout, hosts: body


def failing_fetch(url, timeout, hosts):
    raise pd.FetchError(f"{url}: HTTP Error 404")


class ExtractTests(unittest.TestCase):
    def test_og_description_suffix_is_stripped_and_entities_decoded(self):
        self.assertEqual(
            pd.extract_github_page_description(PAGE, "entsoe/CGMES-AP"),
            'Repository about "things".',
        )

    def test_suffix_is_only_stripped_for_this_repository(self):
        text = pd.extract_github_page_description(PAGE, "entsoe/NC-AP")
        self.assertTrue(text.endswith("- entsoe/CGMES-AP"))

    def test_github_boilerplate_for_a_repo_without_about_text_is_empty(self):
        page = (
            '<meta property="og:description" content="Contribute to entsoe/x '
            'development by creating an account on GitHub.">'
        )
        self.assertEqual(pd.extract_github_page_description(page, "entsoe/x"), "")

    def test_missing_meta_is_empty(self):
        self.assertEqual(pd.extract_github_page_description("<p>hi</p>", "a/b"), "")

    def test_first_paragraph_skips_headings_badges_fences_and_unwraps_markup(self):
        md = (
            "# Title\n\n[![ci](a.svg)](b)\n\n```\ncode\n```\n\n"
            "Shapes for **CGMES** see [the docs](http://x).\nSecond line.\n\nLater paragraph.\n"
        )
        self.assertEqual(
            pd.first_paragraph(md), "Shapes for CGMES see the docs. Second line."
        )

    def test_first_paragraph_treats_setext_heading_as_heading(self):
        self.assertEqual(pd.first_paragraph("Title\n=====\n\nBody text.\n"), "Body text.")

    def test_clip_cuts_at_a_word_boundary(self):
        text = pd.clip("word " * 200, 20)
        self.assertLessEqual(len(text), 21)
        self.assertTrue(text.endswith("…"))


class FetchTests(unittest.TestCase):
    def test_non_https_and_foreign_hosts_are_refused_before_any_request(self):
        for url in ("http://github.com/a/b", "https://evil.example/a/b", "file:///etc/passwd"):
            with self.assertRaises(pd.FetchError):
                pd.fetch_text(url, 1, ["github.com"], opener=self.fail)

    def test_redirect_to_a_foreign_host_is_refused(self):
        class Response:
            headers = type("H", (), {"get_content_charset": lambda self: None})()

            def geturl(self):
                return "https://evil.example/x"

            def read(self, n):
                return b"x"

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with self.assertRaises(pd.FetchError):
            pd.fetch_text("https://github.com/a/b", 1, ["github.com"], opener=lambda r, timeout: Response())

    def test_default_urls(self):
        self.assertEqual(pd.default_url(REPO, family(), "github_page"), "https://github.com/entsoe/CGMES-AP")
        self.assertEqual(
            pd.default_url(REPO, family(), "github_readme"),
            "https://raw.githubusercontent.com/entsoe/CGMES-AP/main/CGMES/README.md",
        )


class ResolveTests(unittest.TestCase):
    def resolve(self, fam, settings=None, fetch=None, root=None):
        return pd.resolve_family_description(
            REPO, fam, settings or SETTINGS, root, fetch=fetch or ok_fetch(PAGE)
        )

    def test_hand_written_description_wins_and_nothing_is_fetched(self):
        with tempfile.TemporaryDirectory() as tmp:
            text, warning = self.resolve(
                family(description="Mine."), root=Path(tmp), fetch=failing_fetch
            )
        self.assertEqual((text, warning), ("Mine.", ""))

    def test_fetched_text_is_used_and_cached_then_served_when_fetch_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text, warning = self.resolve(family(), root=root)
            self.assertEqual((text, warning), ('Repository about "things".', ""))
            text, warning = self.resolve(family(), root=root, fetch=failing_fetch)
            self.assertEqual(text, 'Repository about "things".')
            self.assertIn("cached", warning)

    def test_fetch_failure_without_cache_warns_and_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            text, warning = self.resolve(family(), root=Path(tmp), fetch=failing_fetch)
        self.assertEqual(text, "")
        self.assertIn("cgmes-ap/CGMES", warning)

    def test_fail_on_fetch_error_raises(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(pd.FetchError):
            self.resolve(
                family(), settings={**SETTINGS, "fail_on_fetch_error": True},
                root=Path(tmp), fetch=failing_fetch,
            )

    def test_none_and_disabled_fetching_do_not_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(
                self.resolve(family(description_source={"type": "none"}), root=root, fetch=failing_fetch),
                ("", ""),
            )
            self.assertEqual(
                self.resolve(family(), settings={**SETTINGS, "fetch_descriptions": False},
                             root=root, fetch=failing_fetch),
                ("", ""),
            )

    def test_readme_source_uses_first_paragraph(self):
        with tempfile.TemporaryDirectory() as tmp:
            text, _ = self.resolve(
                family(description_source={"type": "github_readme"}),
                root=Path(tmp), fetch=ok_fetch("# T\n\nFamily summary.\n"),
            )
        self.assertEqual(text, "Family summary.")


class ConfigTests(unittest.TestCase):
    def test_bad_values_are_rejected(self):
        for bad in (
            {"order": True},
            {"order": "1"},
            {"hidden": "yes"},
            {"tags": "a"},
            {"links": [{"label": "x", "url": "javascript:alert(1)"}]},
            {"links": [{"label": "", "url": "https://x.org"}]},
            {"summary": "x" * (dc.SUMMARY_MAX + 1)},
            {"description_source": {"type": "scrape"}},
            {"description_source": {"type": "github_page", "url": "http://github.com/a/b"}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dc.family_card_settings({"id": "F", **bad})

    def test_defaults(self):
        card = dc.family_card_settings({"id": "F"})
        self.assertEqual(card["order"], 1000)
        self.assertFalse(card["hidden"])
        self.assertEqual(card["description_source"], {"type": "github_page", "url": ""})
        self.assertEqual(dc.landing_settings({})["template"], "index.template.html")
        self.assertEqual(dc.landing_settings({})["repository_cards_limit"], 2)

    def test_landing_settings_validation(self):
        for bad in (
            {"enabled": "no"}, {"fetch_timeout_seconds": 0}, {"allowed_hosts": "github.com"},
            {"repository_cards_limit": -1}, {"repository_cards_limit": True},
            {"repository_cards_limit": "5"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dc.landing_settings({"landing": bad})

    def test_graphdb_access_fields(self):
        base = {"data_repositories": [{"id": "a", "graphdb_repository": "a b"}],
                "validation_history": {"base_url": "https://gdb.example/graphdb/", "graph": "g"}}
        repo = dc.data_repositories_settings(base)[0]
        self.assertFalse(repo["public_access"])  # a login is assumed unless declared otherwise
        self.assertEqual(repo["graphdb_page"], "https://gdb.example/graphdb/repository/edit/a%20b")
        base["data_repositories"][0].update(
            public_access=True, graphdb_page="https://gdb.example/custom")
        repo = dc.data_repositories_settings(base)[0]
        self.assertTrue(repo["public_access"])
        self.assertEqual(repo["graphdb_page"], "https://gdb.example/custom")
        for bad in ({"public_access": "yes"}, {"graphdb_page": "javascript:alert(1)"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                dc.data_repositories_settings(
                    {**base, "data_repositories": [{"id": "a", "graphdb_repository": "a", **bad}]})

    def test_the_committed_config_loads(self):
        config = dc.load_config()
        self.assertTrue(dc.data_repositories_settings(config))
        dc.landing_settings(config)


TEMPLATE = (
    "<html><head><!--@head--></head><body>{}<!--@repository-cards--><!--@family-cards-->"
    "<!--@summary-tiles--><!--@meta--><!--@validation-table--><!--@scripts--></body></html>"
)
PARTS = {name: f"[{name}]" for name in lc.KNOWN_MARKERS}


class TemplateTests(unittest.TestCase):
    def test_complete_template_renders_and_body_gets_classes(self):
        out = lc.render_template(TEMPLATE.format(""), PARTS)
        self.assertIn('<body class="level-zero landing">', out)
        self.assertNotIn("<!--@", out)

    def test_existing_body_class_is_kept(self):
        out = lc.render_template(TEMPLATE.format("").replace("<body>", '<body class="x">'), PARTS)
        self.assertIn('<body class="x level-zero landing">', out)

    def test_generated_text_is_not_treated_as_a_regex_replacement(self):
        parts = {**PARTS, "meta": r"a\1b\g<0>"}
        self.assertIn(r"a\1b\g<0>", lc.render_template(TEMPLATE.format(""), parts))

    def test_meta_marker_is_optional_but_not_repeatable(self):
        no_meta = TEMPLATE.format("").replace("<!--@meta-->", "")
        lc.check_template(no_meta)
        self.assertNotIn("<!--@", lc.render_template(no_meta, PARTS))
        with self.assertRaisesRegex(ValueError, "more than once"):
            lc.check_template(TEMPLATE.format("<!--@meta-->"))

    def test_missing_duplicate_and_unknown_markers_fail(self):
        with self.assertRaisesRegex(ValueError, "missing"):
            lc.check_template(TEMPLATE.format("").replace("<!--@scripts-->", ""))
        with self.assertRaisesRegex(ValueError, "more than once"):
            lc.check_template(TEMPLATE.format("<!--@head-->"))
        with self.assertRaisesRegex(ValueError, "unknown"):
            lc.check_template(TEMPLATE.format("<!--@heda-->"))

    def test_the_committed_template_is_valid(self):
        text = (Path(__file__).resolve().parent.parent / "index.template.html").read_text(encoding="utf-8")
        lc.check_template(text, "index.template.html")


def esc(value):
    import html
    return html.escape(str(value), quote=True)


CTX = lc.Ctx(esc, lambda base, target: str(target), {"Violation": "E", "Warning": "W", "Good": "G", "NotValidated": "N", "ExecutionError": "X"}, Path("."))


class CardTests(unittest.TestCase):
    def test_every_pill_is_shown_even_when_zero(self):
        out = lc.status_pills({"dv_count": 0, "dw_count": 3, "g_count": 0, "t_count": 3}, CTX)
        for label in ("Errors", "Warnings", "Good", "Not validated", "Execution errors"):
            self.assertIn(f"<span>{label}</span>", out)
        self.assertIn("<span>Errors</span> <strong>0</strong>", out)

    def test_pills_count_shapes_and_add_up_to_total_shapes(self):
        # v_count / w_count are focus nodes (many per shape); the pills must use the
        # per-shape buckets so errors + warnings + good + not validated == t_count.
        node = {
            "v_count": 1653, "w_count": 40,
            "dv_count": 50, "dw_count": 26, "g_count": 13087, "nv_count": 167,
            "t_count": 13330, "execution_err": 9,
        }
        out = lc.status_pills(node, CTX)
        shown = [int(n) for n in re.findall(r"<strong>(\d+)</strong>", out)]
        # order: Errors, Good, Execution errors, Warnings, Not validated
        errors, good, execution, warnings, not_validated = shown
        self.assertEqual((errors, warnings, good, not_validated), (50, 26, 13087, 167))
        self.assertEqual(errors + warnings + good + not_validated, node["t_count"])
        self.assertEqual(execution, 9)  # runs, not shapes: outside the sum
        self.assertNotIn("1653", out)

    def test_execution_errors_link_only_when_non_zero(self):
        linked = lc.status_pills({"execution_err": 2}, CTX, "e/index.html")
        self.assertIn('<a href="e/index.html"><strong>2</strong></a>', linked)
        self.assertNotIn("<a href", lc.status_pills({"execution_err": 0}, CTX, "e/index.html"))

    def test_family_chip_is_a_link_without_result_counts(self):
        node = {"page": Path("p"), "v_count": 3, "w_count": 0, "g_count": 1, "nv_count": 4}
        chip = lc._chip(node, "R1", CTX)
        self.assertIn('class="lp-chip"', chip)
        self.assertIn("R1", chip)
        self.assertNotIn("lp-chip-stat", chip)
        self.assertNotIn("Not validated", chip)

    def test_latest_finished_compares_instants_across_offsets_and_z(self):
        runs = {
            "a": {"finished_at": "2026-12-01T10:00:00+02:00"},  # 08:00Z
            "b": {"finished_at": "2026-12-01T08:30:00Z"},       # 08:30Z, newest
            "c": {"finished_at": ""},
        }
        self.assertEqual(lc.latest_finished(runs), "2026-12-01T08:30:00Z")
        self.assertEqual(lc.latest_finished({}), "")

    def test_family_card_escapes_fetched_text_and_sums_children(self):
        child = lambda **kw: {"id": "CGMES", "name": "CGMES", "page": Path("p"), **kw}
        cube = {"children": [
            {"id": "r1", "name": "R1", "children": [child(v_count=2, w_count=0, g_count=5, t_count=7, dv_count=1, dw_count=0, execution_err=0, runs={})]},
            {"id": "r2", "name": "R2", "children": [child(v_count=1, w_count=4, g_count=1, t_count=6, dv_count=1, dw_count=1, execution_err=0, runs={})]},
        ]}
        catalog = {"repositories": [{**REPO, "families_index": [family(profiles=[1, 2], sources=[1])]}]}

        def aggregate(children):
            return {k: sum(c.get(k, 0) for c in children) for k in ("v_count", "w_count", "g_count", "t_count", "execution_err")}

        out = lc.family_cards(
            cube, catalog, {("cgmes-ap", "CGMES"): '<script>alert("x")</script>'},
            {"r1": "R1", "r2": "R2"}, CTX, aggregate,
        )
        self.assertNotIn("<script>", out)
        self.assertIn("&lt;script&gt;", out)
        # one shape count for the family (largest dataset count 7), never the sum 13
        self.assertIn("<dt>Shapes</dt>", out)
        self.assertIn("7", out)
        self.assertNotIn("13", out)
        self.assertNotIn("Total shapes", out)
        self.assertNotIn("lp-status", out)  # no Errors/Warnings elements on a family card
        self.assertEqual(out.count('class="lp-chip"'), 2)
        self.assertNotIn("Data repositories</dt>", out)  # the count is not a card fact

    def repo_fixture(self, count):
        data_repos = [
            {"id": f"r{i}", "title": f"Repo {i}", "hidden": False, "order": i, "summary": "s",
             "description": "", "tags": [], "version": "", "license": "", "links": [],
             "graphdb_repository": f"g{i}", "instance_github_repository": "", "instance_github_ref": ""}
            for i in range(count)
        ]
        cube = {"children": [
            {"id": f"r{i}", "name": f"Repo {i}", "page": Path(f"r{i}.html"), "children": [],
             "runs": {}, "metric_dir": Path("m"), "t_count": 1, "g_count": 1}
            for i in range(count)
        ]}
        return cube, data_repos

    def test_repository_cards_truncate_with_a_see_more_card(self):
        cube, data_repos = self.repo_fixture(4)
        out = lc.repository_cards(cube, data_repos, CTX, limit=2, more_href="all.html")
        self.assertEqual(out.count('<article class="lp-card">'), 2)
        self.assertIn("Repo 0", out)
        self.assertNotIn("Repo 2", out)
        self.assertIn('class="lp-card lp-card-all"', out)
        self.assertIn('href="all.html"', out)
        self.assertIn("2 more of 4 datasets", out)

    def test_see_more_card_is_always_shown_with_a_limit(self):
        cube, data_repos = self.repo_fixture(2)
        out = lc.repository_cards(cube, data_repos, CTX, limit=2, more_href="all.html")
        self.assertEqual(out.count('<article class="lp-card">'), 2)
        self.assertIn('class="lp-card lp-card-all"', out)
        self.assertIn("Open the complete list of 2 datasets", out)
        self.assertNotIn("more of", out)

    def test_no_see_more_card_when_unlimited_or_without_target(self):
        cube, data_repos = self.repo_fixture(3)
        for kwargs in ({"limit": 0, "more_href": "all.html"}, {"limit": 1}, {}):
            with self.subTest(**kwargs):
                out = lc.repository_cards(cube, data_repos, CTX, **kwargs)
                self.assertEqual(out.count('<article class="lp-card">'), 3)
                self.assertNotIn("lp-card-all", out)

    def test_graphdb_link_only_for_public_access_on_the_full_list(self):
        cube, data_repos = self.repo_fixture(2)
        data_repos[0].update(public_access=True, graphdb_page="https://gdb.example/repository/edit/r0")
        data_repos[1].update(public_access=False, graphdb_page="https://gdb.example/repository/edit/r1")
        out = lc.repository_cards(cube, data_repos, CTX, graphdb_links=True)
        self.assertIn('href="https://gdb.example/repository/edit/r0"', out)
        self.assertIn("Open in GraphDB", out)
        self.assertNotIn("repository/edit/r1", out)
        plain = lc.repository_cards(cube, data_repos, CTX)
        self.assertNotIn("Open in GraphDB", plain)

    def test_hidden_family_is_not_shown(self):
        catalog = {"repositories": [{**REPO, "families_index": [family(hidden=True)]}]}
        out = lc.family_cards({"children": []}, catalog, {}, {}, CTX, lambda c: {})
        self.assertIn("lp-empty", out)


if __name__ == "__main__":
    unittest.main()
