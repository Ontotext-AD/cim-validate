"""Data-quality invariants of the cube, on small synthetic fixtures.

Run: python3 -m unittest discover -s tests

Standard library only; no GraphDB, no network. The same checkers
(``cube_quality_problems`` for the in-memory cube, ``cube_json_problems`` for a
cube.json payload) are what ``build()`` enforces, so a failing invariant here is
a failing build there. To audit a real build:

    python3 -c "import json, cube_dashboard as cd; print(cd.cube_json_problems(json.load(open('dashboard/cube.json'))))"
"""
import copy
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cube_dashboard as cd  # noqa: E402


def run(run_id, shacl_file="a.ttl", duration=2.0, http_status="200", execution_error=False, **meta):
    return {
        "id": run_id,
        "shacl_file": shacl_file,
        "shacl_subpath": "SHACL",
        "repo": {},
        "duration": duration,
        "http_status": http_status,
        "meta": {"truncated": False, "execution_error": execution_error, **meta},
    }


def shape(name):
    return {"uri": f"urn:shape:{name}", "label": name, "kind": "NodeShape", "line": 1, "declared": True}


def item(severity, focus, shape_name):
    return {
        "severity": severity, "focus": focus, "constraint_uri": f"urn:shape:{shape_name}",
        "source_shape_uri": f"urn:shape:{shape_name}",
    }


def leaves(a_run, spec):
    """spec: {shape: [(severity, focus), ...]} -> leaves of one run (declaration order)."""
    return [
        cd.make_leaf(a_run, shape(name), [item(sev, focus, name) for sev, focus in found])
        for name, found in spec.items()
    ]


def two_file_cube():
    """repository > family > profile > two SHACL files with their own runs (2s, 5s)."""
    run_a, run_b = run("r::a", "a.ttl", 2.0), run("r::b", "b.ttl", 5.0)
    file_a = cd.node("a", "a.ttl", leaves(run_a, {
        "S1": [("Violation", "n1"), ("Violation", "n1"), ("Violation", "n2")],
        "S2": [("Warning", "n3")],
        "S3": [],
    }), level="file")
    file_a.update(cd.aggregate(file_a["children"], {run_a["id"]: run_a}))
    file_b = cd.node("b", "b.ttl", leaves(run_b, {"S4": [], "S5": [("Warning", "n4")]}), level="file")
    file_b.update(cd.aggregate(file_b["children"], {run_b["id"]: run_b}))
    profile = cd.node("p", "P", [file_a, file_b], level="profile")
    family = cd.node("f", "F", [profile], level="family")
    repository = cd.node("repo", "Repo", [family], level="repository")
    return cd.node("all", "All", [repository], level="global")


def payload_for(cube):
    return {
        "description": cd.CUBE_DESCRIPTION,
        "levels": cd.CUBE_LEVELS,
        "metrics": list(cd.METRICS),
        "metric_descriptions": cd.CUBE_METRICS,
        "root": _as_json(cube),
    }


def _as_json(scope):
    record = {"id": scope["id"], "name": scope["name"], **{k: scope.get(k) for k in cd.METRICS}}
    if "children" in scope:
        record.update(level=scope["level"], execution_err=scope.get("execution_err", 0),
                      children=[_as_json(child) for child in scope["children"]])
    else:
        record["level"] = "shape"
    return record


class ShapeLeafTests(unittest.TestCase):
    def test_a_shape_carries_no_timing_but_remembers_its_run(self):
        leaf = leaves(run("r", duration=3.0), {"S": []})[0]
        self.assertIsNone(leaf["time_sum"])
        self.assertIsNone(leaf["time_max"])
        self.assertEqual(leaf["runs"], {"r": leaf["run"]})

    def test_a_shape_is_in_exactly_one_bucket_error_beats_warning(self):
        both = leaves(run("r"), {"S": [("Warning", "x"), ("Violation", "y")]})[0]
        self.assertEqual(
            (both["dv_count"], both["dw_count"], both["g_count"], both["nv_count"], both["t_count"]),
            (1, 0, 0, 0, 1),
        )

    def test_a_shape_of_an_execution_error_run_is_not_validated_not_good(self):
        failed = run("r", http_status="500", execution_error=True, error_text="boom")
        # Even a stray item cannot make a shape of a report-less run an error.
        leaf = leaves(failed, {"S": [("Violation", "x")], "T": []})[0]
        self.assertEqual(
            tuple(leaf[k] for k in ("nv_count", "g_count", "dv_count", "dw_count", "t_count")),
            (1, 0, 0, 0, 1),
        )
        self.assertEqual((leaf["v_count"], leaf["w_count"], leaf["v_items"], leaf["w_items"]), (0, 0, [], []))

    def test_a_shape_of_a_run_with_no_recorded_run_is_not_validated(self):
        # build_dashboard_gdb.run_meta(None, ...) marks the synthetic run as an execution error.
        missing = run("r", duration=None, http_status="", execution_error=True, exists=False, turtle=False)
        leaf = leaves(missing, {"S": []})[0]
        self.assertEqual((leaf["nv_count"], leaf["g_count"], leaf["t_count"]), (1, 0, 1))

    def test_a_non_200_run_without_a_report_is_not_validated_but_with_one_it_is(self):
        no_report = run("r", http_status="500", turtle=False)
        self.assertEqual(leaves(no_report, {"S": []})[0]["nv_count"], 1)
        with_report = run("r", http_status="500", turtle=True)
        self.assertEqual(leaves(with_report, {"S": []})[0]["g_count"], 1)

    def test_a_clean_run_has_no_not_validated_shapes(self):
        leaf = leaves(run("r"), {"S": []})[0]
        self.assertEqual((leaf["nv_count"], leaf["g_count"]), (0, 1))

    def test_counts_are_distinct_focus_nodes(self):
        leaf = leaves(run("r"), {"S": [("Violation", "n1"), ("Violation", "n1"), ("Violation", "n2")]})[0]
        self.assertEqual(leaf["v_count"], 2)


class CubeInvariantTests(unittest.TestCase):
    def test_a_clean_cube_has_no_problems(self):
        self.assertEqual(cd.cube_quality_problems(two_file_cube()), [])
        cd.assert_rollups(two_file_cube())

    def test_not_validated_adds_up_through_every_level(self):
        failed = run("r::bad", "bad.ttl", duration=None, http_status="500", execution_error=True)
        ok = run("r::ok", "ok.ttl", 3.0)
        bad_file = cd.node("bad", "bad.ttl", leaves(failed, {"S1": [], "S2": []}), level="file")
        bad_file.update(cd.aggregate(bad_file["children"], {failed["id"]: failed}))
        ok_file = cd.node("ok", "ok.ttl", leaves(ok, {"S3": [("Warning", "n")], "S4": []}), level="file")
        ok_file.update(cd.aggregate(ok_file["children"], {ok["id"]: ok}))
        profile = cd.node("p", "P", [bad_file, ok_file], level="profile")
        family = cd.node("f", "F", [profile], level="family")
        repository = cd.node("repo", "Repo", [family], level="repository")
        cube = cd.node("all", "All", [repository], level="global")
        for scope in (bad_file, profile, family, repository, cube):
            self.assertEqual(
                (scope["nv_count"], scope["g_count"], scope["dw_count"], scope["t_count"]),
                (2, 1, 1, 4) if scope is not bad_file else (2, 0, 0, 2),
            )
            self.assertEqual(cd.bucket_total(scope), scope["t_count"])
        self.assertEqual(cube["execution_err"], 1)
        self.assertEqual(cd.cube_quality_problems(cube), [])
        cd.assert_rollups(cube)
        self.assertEqual(cd.cube_json_problems(payload_for(cube)), [])

    def test_aggregate_time_is_over_distinct_runs_not_shape_rows(self):
        cube = two_file_cube()
        # 5 shapes, but only two runs: 2s + 5s, never 3*2s + 2*5s.
        self.assertEqual(cube["time_sum"], 7.0)
        self.assertEqual(cube["time_max"], 5.0)
        file_a = cube["children"][0]["children"][0]["children"][0]["children"][0]
        self.assertEqual((file_a["time_sum"], file_a["time_max"]), (2.0, 2.0))

    def test_a_run_shared_by_two_scopes_is_counted_once_at_the_common_ancestor(self):
        shared = run("r::shared", duration=4.0)
        one = cd.node("x", "x", leaves(shared, {"S": []}), level="file")
        two = cd.node("y", "y", leaves(shared, {"T": []}), level="file")
        parent = cd.node("p", "p", [one, two], level="profile")
        self.assertEqual(parent["time_sum"], 4.0)
        self.assertEqual(cd.cube_quality_problems(parent), [])

    def test_a_scope_without_any_run_has_no_max(self):
        empty = cd.node("e", "e", [], level="profile")
        self.assertEqual((empty["time_sum"], empty["time_max"]), (0.0, None))
        self.assertEqual(cd.cube_quality_problems(empty), [])

    def test_a_run_without_a_duration_is_skipped_not_zeroed(self):
        file_node = cd.node("f", "f", leaves(run("r", duration=None), {"S": []}), level="file")
        self.assertEqual((file_node["time_sum"], file_node["time_max"]), (0.0, None))

    def test_bucket_sum_violation_is_reported(self):
        cube = two_file_cube()
        cube["children"][0]["t_count"] += 1
        self.assertTrue(any("dv+dw+g+nv != t" in p for p in cd.cube_quality_problems(cube)))

    def test_a_checker_that_ignored_not_validated_would_flag_this_node(self):
        # A node whose shapes are all not validated: dv+dw+g == 0 != t. Only the
        # nv term makes it balance, so the checkers must include it ...
        failed = run("r", http_status="500", execution_error=True)
        node = cd.node("f", "f", leaves(failed, {"S": [], "T": []}), level="file")
        node.update(cd.aggregate(node["children"], {failed["id"]: failed}))
        self.assertEqual(node["dv_count"] + node["dw_count"] + node["g_count"], 0)
        self.assertEqual(cd.cube_quality_problems(node), [])
        # ... and zeroing it must be reported, in memory and in cube.json.
        broken = copy.deepcopy(node)
        broken["nv_count"] = 0
        self.assertTrue(any("dv+dw+g+nv != t" in p for p in cd.cube_quality_problems(broken)))
        with self.assertRaises(AssertionError):
            cd.assert_rollups(cd.node("p", "p", [broken], level="profile"))
        payload = payload_for(node)
        payload["root"]["nv_count"] = 0
        self.assertTrue(any("dv+dw+g+nv != t" in p for p in cd.cube_json_problems(payload)))

    def test_a_not_validated_leaf_cannot_also_be_counted_good(self):
        failed = run("r", http_status="500", execution_error=True)
        node = cd.node("f", "f", leaves(failed, {"S": []}), level="file")
        node["g_count"] = 1
        self.assertTrue(any("dv+dw+g+nv != t" in p for p in cd.cube_quality_problems(node)))

    def test_parent_count_drift_is_reported(self):
        cube = two_file_cube()
        cube["children"][0]["v_count"] += 1
        self.assertTrue(any("v_count" in p for p in cd.cube_quality_problems(cube)))

    def test_shape_timing_is_reported(self):
        cube = two_file_cube()
        cube["children"][0]["children"][0]["children"][0]["children"][0]["children"][0]["time_sum"] = 2.0
        self.assertTrue(any("shape time_sum" in p for p in cd.cube_quality_problems(cube)))

    def test_summing_shape_rows_instead_of_distinct_runs_is_reported(self):
        cube = two_file_cube()
        cube["time_sum"] = 3 * 2.0 + 2 * 5.0
        self.assertTrue(any("time_sum" in p for p in cd.cube_quality_problems(cube)))

    def test_a_wrong_max_is_reported(self):
        cube = two_file_cube()
        cube["time_max"] = 2.0
        self.assertTrue(any("time_max" in p for p in cd.cube_quality_problems(cube)))


class CubeJsonTests(unittest.TestCase):
    def test_a_clean_payload_has_no_problems(self):
        self.assertEqual(cd.cube_json_problems(payload_for(two_file_cube())), [])

    def test_every_metric_and_level_is_described(self):
        for metric in (*cd.METRICS, "execution_err"):
            self.assertTrue(cd.CUBE_METRICS.get(metric, "").strip(), metric)
        for level in ("global", "repository", "family", "profile", "file", "shape"):
            self.assertTrue(cd.CUBE_LEVELS.get(level, "").strip(), level)

    def test_missing_metric_description_is_reported(self):
        payload = payload_for(two_file_cube())
        payload["metric_descriptions"] = {k: v for k, v in cd.CUBE_METRICS.items() if k != "g_count"}
        self.assertTrue(any("'g_count' has no description" in p for p in cd.cube_json_problems(payload)))
        payload["metric_descriptions"] = {k: v for k, v in cd.CUBE_METRICS.items() if k != "nv_count"}
        self.assertTrue(any("'nv_count' has no description" in p for p in cd.cube_json_problems(payload)))

    def test_not_validated_is_a_listed_metric_with_a_label(self):
        self.assertIn("nv_count", cd.METRICS)
        self.assertIn("nv_count", cd.VALIDATION_METRICS)
        self.assertEqual(cd.METRIC_LABEL["nv_count"], "Not validated")

    def test_undescribed_level_is_reported(self):
        payload = payload_for(two_file_cube())
        payload["levels"] = {k: v for k, v in cd.CUBE_LEVELS.items() if k != "profile"}
        self.assertTrue(any("level 'profile'" in p for p in cd.cube_json_problems(payload)))

    def test_shape_timing_and_count_drift_are_reported(self):
        payload = copy.deepcopy(payload_for(two_file_cube()))
        file_a = payload["root"]["children"][0]["children"][0]["children"][0]["children"][0]
        file_a["children"][0]["time_max"] = 2.0
        file_a["g_count"] += 1
        problems = cd.cube_json_problems(payload)
        self.assertTrue(any("shape time_max" in p for p in problems))
        self.assertTrue(any("dv+dw+g+nv != t" in p for p in problems))
        self.assertTrue(any("g_count" in p for p in problems))

    def test_the_payload_survives_a_json_round_trip(self):
        payload = json.loads(json.dumps(payload_for(two_file_cube())))
        self.assertEqual(cd.cube_json_problems(payload), [])


class TableLayoutTests(unittest.TestCase):
    """The static table, rows.json and the inline sort script agree on the columns."""

    @staticmethod
    def js_cols():
        """COLS from the inline script: metric -> (value index, display index or None)."""
        block = re.search(r"var COLS = \{(.*?)\};", cd.SORT_SCRIPT, re.S).group(1)
        return {
            name: (int(value), None if disp == "null" else int(disp))
            for name, value, disp in re.findall(r"(\w+): \[(\d+), (\d+|null)\]", block)
        }

    def test_row_payload_matches_row_columns(self):
        leaf = leaves(run("r"), {"S": []})[0]
        leaf["page"] = Path("s/x/index.html")
        self.assertEqual(len(cd.row_payload(leaf, Path("."))), len(cd.ROW_COLUMNS))
        self.assertEqual(cd.ROW_COLUMNS[-len(cd.VALIDATION_METRICS):], cd.VALIDATION_METRICS)

    def test_js_column_indices_point_at_the_named_columns(self):
        cols = self.js_cols()
        for metric in (*cd.VALIDATION_METRICS, "time_sum", "time_max"):
            self.assertEqual(cd.ROW_COLUMNS[cols[metric][0]], metric, metric)
        # Display strings sit right after their value; counts have none.
        self.assertEqual(cd.ROW_COLUMNS[cols["time_sum"][1]], "time_sum_disp")
        self.assertEqual(cd.ROW_COLUMNS[cols["time_max"][1]], "time_max_disp")
        for metric in cd.VALIDATION_METRICS:
            self.assertIsNone(cols[metric][1], metric)
        self.assertEqual(set(cols), {"time_sum", "time_max", *cd.VALIDATION_METRICS})
        counts = re.search(r"var COUNTS = \[(.*?)\];", cd.SORT_SCRIPT, re.S).group(1)
        self.assertEqual(re.findall(r'"(\w+)"', counts), list(cd.VALIDATION_METRICS))

    def test_a_not_validated_leaf_lands_in_the_nv_column_of_the_payload(self):
        failed = run("r", http_status="500", execution_error=True)
        leaf = leaves(failed, {"S": []})[0]
        leaf["page"] = Path("s/x/index.html")
        row = cd.row_payload(leaf, Path("."))
        by_name = dict(zip(cd.ROW_COLUMNS, row))
        self.assertEqual((by_name["nv_count"], by_name["g_count"], by_name["t_count"]), (1, 0, 1))
        self.assertEqual(row[self.js_cols()["nv_count"][0]], 1)

    def test_static_table_is_complete_without_javascript(self):
        failed = run("r", http_status="500", execution_error=True)
        leaf = leaves(failed, {"S": []})[0]
        file_node = cd.node("f", "f", [leaf], level="file")
        file_node["page"] = Path("sf/f/index.html")
        file_node["rows_json"] = Path("sf/f/rows.json")
        html_out = cd.cube_table(file_node, [file_node], Path("sf"), "File")
        header_sorts = re.findall(r'data-sort="(\w+)"', html_out)
        self.assertIn("nv_count", header_sorts)
        self.assertLess(header_sorts.index("g_count"), header_sorts.index("nv_count"))
        self.assertLess(header_sorts.index("nv_count"), header_sorts.index("t_count"))
        body = html_out.split("<tbody>")[1]
        self.assertEqual(body.count("<td"), cd.TABLE_COLUMNS)
        # Cells in order: ... good (empty), not validated (1), total (1).
        cells = re.findall(r'<td class="num cell">(.*?)</td>', body)
        self.assertEqual(len(cells), 7)
        self.assertEqual(cells[4], "")
        self.assertIn(">1<", cells[5])
        self.assertIn(">1<", cells[6])
        empty = cd.cube_table(file_node, [], Path("sf"), "File")
        self.assertIn(f'colspan="{cd.TABLE_COLUMNS}"', empty)
        self.assertIn(f'<td colspan="{cd.TABLE_COLUMNS}">', cd.SORT_SCRIPT)

    def test_the_summary_tiles_show_not_validated(self):
        failed = run("r", http_status="500", execution_error=True)
        file_node = cd.node("f", "f", leaves(failed, {"S": []}), level="file")
        file_node["page"] = Path("sf/f/index.html")
        tiles = cd.summary_tiles(file_node, Path("sf"))
        self.assertIn("<span>Not validated</span><strong><a", tiles)
        self.assertIn("#sort=nv_count", tiles)

    def summary_scope(self, level="global"):
        failed = run("r", http_status="500", execution_error=True)
        good = run("ok", shacl_file="b.ttl", duration=5.0)
        repo = cd.node(
            "repo", "repo",
            [
                cd.node("f1", "f1", leaves(failed, {"S": []}), level="file", page=Path("f1/index.html")),
                cd.node("f2", "f2", leaves(good, {"S": []}), level="file", page=Path("f2/index.html")),
            ],
            level=level, page=Path("repo/index.html"), metric_dir=Path("repo/m"),
        )
        return repo

    def test_summary_cards_are_two_aligned_rows(self):
        cards = cd.summary_cards(self.summary_scope(), Path("."))
        rows = re.findall(r'<div class="stats stats-row stats-row-(\w+)">(.*?)</div></div>', cards, re.S)
        self.assertEqual([name for name, _ in rows], ["totals", "shapes"])
        labels = [re.findall(r"<span>(.*?)</span>", body) for _, body in rows]
        self.assertEqual(labels[0], [
            "Time total", "Errors total", "Warnings total", "Not validated",
            "Validation execution errors", "Total shapes",
        ])
        self.assertEqual(labels[1], [
            "Time max", "Shapes with errors", "Shapes with warnings", "Good shapes",
        ])
        # row 2 sits in the same theme column as the row-1 card it belongs to
        columns = [re.findall(r"stat-col-(\d)", body) for _, body in rows]
        self.assertEqual(columns[0], ["1", "2", "3", "4", "5", "6"])
        self.assertEqual(columns[1], ["1", "2", "3", "6"])
        self.assertNotIn("Not validated shapes", cards)

    def test_summary_cards_keep_every_link_and_value(self):
        scope = self.summary_scope()
        cards = cd.summary_cards(scope, Path("."))
        # zero counts (no errors/warnings here) render blank and unlinked, as in the tiles
        for metric in ("time_sum", "time_max", "nv_count", "t_count", "g_count"):
            self.assertIn(f'href="#sort={metric}"', cards)
        self.assertNotIn('href="#sort=v_count"', cards)
        self.assertIn('href="repo/m/execution_err/index.html"', cards)
        self.assertIn("<span>Not validated</span><strong><a", cards)
        self.assertIn("<span>Good shapes</span><strong><a", cards)
    def test_summary_cards_omit_the_execution_error_card_below_family(self):
        cards = cd.summary_cards(self.summary_scope("file"), Path("."))
        self.assertNotIn("Validation execution errors", cards)
        self.assertNotIn("stat-col-5", cards)

    def test_scope_pages_keep_the_single_block_tiles(self):
        tiles = cd.summary_tiles(self.summary_scope(), Path("."))
        self.assertNotIn("stats-rows", tiles)
        self.assertIn("Good shapes", tiles)


class ShapeCellTests(unittest.TestCase):
    def test_a_shape_row_has_blank_timing_but_a_file_row_does_not(self):
        leaf = leaves(run("r", duration=3.0), {"S": []})[0]
        leaf["page"] = Path("s/x/index.html")
        out = Path(".")
        for metric in ("time_sum", "time_max"):
            self.assertEqual(cd.cell(leaf, metric, out), "")
        payload = cd.row_payload(leaf, out)
        self.assertEqual(payload[4], "")
        self.assertEqual(payload[6], "")
        self.assertIsNone(payload[5])
        file_node = cd.node("f", "f", [leaf], level="file")
        file_node["page"] = Path("sf/f/index.html")
        self.assertNotEqual(cd.row_payload(file_node, out)[4], "")


class BreadcrumbRootTests(unittest.TestCase):
    def test_breadcrumb_starts_at_home_not_the_cube_name(self):
        self.assertEqual(cd.BREADCRUMB_ROOT, "Home")
        html = cd.crumb([(cd.BREADCRUMB_ROOT, Path("all/index.html"))], Path("all/repositories"), "X")
        self.assertTrue(html.startswith('<a href="../index.html">Home</a>'))
        self.assertNotIn(cd.ROOT_NAME, html)


if __name__ == "__main__":
    unittest.main()
