"""Offline tests for validating a selection (repository / family / profile).

Run: python3 -m unittest discover -s tests

Standard library only, plus rdflib (already a dependency of the writer) for the
two tests that execute the real retention / reader SPARQL against an in-memory
graph. Nothing here reaches GraphDB: the bash script is only run with
--dry-run or with a selection that fails before any login, and GDBUSER /
GDBPASS are removed from its environment.
"""
import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dashboard_config as dc  # noqa: E402
import gdb_history as gh  # noqa: E402
import gdb_source as gs  # noqa: E402

SCRIPT = ROOT / "validate-all-and-write-to-gdb.sh"
BASH = shutil.which("bash")

RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
PROF_NS = "http://www.w3.org/ns/dx/prof/"


def prof_rdf(title: str, vocabulary: str, shapes: list) -> str:
    """A minimal PROF resource descriptor in the shape build_catalog() reads."""
    constraint_artifacts = "".join(
        f'<prof:hasArtifact rdf:resource="https://example.org/{name}"/>' for name in shapes
    )
    return f"""<?xml version="1.0"?>
<rdf:RDF xmlns:rdf="{RDF_NS}" xmlns:prof="{PROF_NS}" xmlns:dct="http://purl.org/dc/terms/">
  <rdf:Description rdf:about="https://example.org/profile/{vocabulary}">
    <rdf:type rdf:resource="{PROF_NS}Profile"/>
    <dct:title>{title}</dct:title>
  </rdf:Description>
  <rdf:Description rdf:about="https://example.org/res/voc">
    <prof:hasRole rdf:resource="{PROF_NS}role/vocabulary"/>
    <prof:hasArtifact rdf:resource="https://example.org/{vocabulary}-AP-Voc-RDFS2020.rdf"/>
  </rdf:Description>
  <rdf:Description rdf:about="https://example.org/res/con">
    <prof:hasRole rdf:resource="{PROF_NS}role/constraints"/>
    {constraint_artifacts}
  </rdf:Description>
</rdf:RDF>
"""


def make_workspace(root: Path) -> Path:
    """Two shape repositories (families CGMES and NCP), two data repositories.

    CGMES: profiles Equipment (EQ) and Topology (TP); ``Common`` is an artifact
    of BOTH profiles, so the catalog puts it in ``shared-constraints``.
    NCP: its own Topology profile (same id as CGMES's, to test one profile id in
    several families) and a Schedule profile.
    """
    layout = {
        "CGMES-AP": ("CGMES", {
            "Equipment": ("Equipment", ["Equipment-AP-Con-Simple-SHACL.ttl",
                                        "Equipment-AP-Con-Complex-SHACL.ttl",
                                        "Common-AP-Con-SHACL.ttl"]),
            "Topology": ("Topology", ["Topology-AP-Con-Simple-SHACL.ttl",
                                      "Common-AP-Con-SHACL.ttl"]),
        }),
        "NC-AP": ("NCP", {
            "Topology": ("NCP Topology", ["Topology-AP-Con-Simple-SHACL.ttl"]),
            "Schedule": ("Schedule", ["Schedule-AP-Con-Simple-SHACL.ttl"]),
        }),
    }
    for checkout, (family, profiles) in layout.items():
        base = root / checkout
        (base / family / "SHACL").mkdir(parents=True)
        (base / family / "PROF").mkdir(parents=True)
        for vocabulary, (title, shapes) in profiles.items():
            (base / family / "PROF" / f"{vocabulary}-PROF.rdf").write_text(
                prof_rdf(title, vocabulary, shapes), encoding="utf-8"
            )
            for shape in shapes:
                (base / family / "SHACL" / shape).write_text("# shapes\n", encoding="utf-8")
    config = {
        "data_repositories": [
            {"id": "repoa", "graphdb_repository": "repo-a"},
            {"id": "repob", "graphdb_repository": "repo-b"},
        ],
        "validation_history": {
            "base_url": "http://127.0.0.1:9/",
            "graph": "https://example.org/graph",
        },
        "repositories": [
            {
                "id": "cgmes-ap", "title": "CGMES AP", "checkout": str(root / "CGMES-AP"),
                "github_repository": "o/CGMES-AP",
                "families": [{
                    "id": "CGMES", "title": "CGMES", "shacl_dirs": ["CGMES/SHACL"],
                    "prof_dirs": ["CGMES/PROF"], "rdfs_dirs": ["CGMES/RDFS"],
                    "description_source": {"type": "none"},
                }],
            },
            {
                "id": "nc-ap", "title": "NC AP", "checkout": str(root / "NC-AP"),
                "github_repository": "o/NC-AP",
                "families": [{
                    "id": "NCP", "title": "NCP", "shacl_dirs": ["NCP/SHACL"],
                    "prof_dirs": ["NCP/PROF"], "rdfs_dirs": ["NCP/RDFS"],
                    "description_source": {"type": "none"},
                }],
            },
        ],
    }
    path = root / "dashboard-config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


class Workspace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.config_path = make_workspace(cls.root)
        cls.config = dc.load_config(cls.config_path)
        cls.catalog = dc.build_catalog(cls.config)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def names(self, **selection):
        return [
            f"{source['family_id']}/{source['shacl_file']}"
            for source in dc.select_sources(self.config, catalog=self.catalog, **selection)
        ]


class SelectSourcesTests(Workspace):
    def test_fixture_profiles_are_what_the_tests_assume(self):
        by_file = {
            (s["family_id"], s["shacl_file"]): s["profile_id"] for s in self.catalog["sources"].values()
        }
        self.assertEqual(by_file[("CGMES", "Equipment-AP-Con-Simple-SHACL.ttl")], "equipment")
        self.assertEqual(by_file[("CGMES", "Common-AP-Con-SHACL.ttl")], "shared-constraints")
        self.assertEqual(by_file[("NCP", "Topology-AP-Con-Simple-SHACL.ttl")], "topology")

    def test_no_selection_is_everything(self):
        self.assertEqual(len(self.names()), 6)
        self.assertEqual(self.names(), self.names(families=[], profiles=[]))
        paths = dc.list_shacl(self.config, families=(), profiles=())
        self.assertEqual(len(paths), 6)

    def test_profile_selects_only_its_files(self):
        self.assertEqual(
            self.names(profiles=["equipment"]),
            ["CGMES/Equipment-AP-Con-Complex-SHACL.ttl", "CGMES/Equipment-AP-Con-Simple-SHACL.ttl"],
        )

    def test_alias_and_case_insensitive_ids(self):
        expected = self.names(profiles=["equipment"])
        self.assertEqual(self.names(profiles=["EQ"]), expected)
        self.assertEqual(self.names(profiles=["Equipment"]), expected)
        self.assertEqual(self.names(profiles=["eq"]), expected)
        self.assertEqual(self.names(profiles=["TP"]), self.names(profiles=["topology"]))  # both families

    def test_shared_constraints_only_by_explicit_profile(self):
        for token in ("equipment", "EQ", "topology"):
            self.assertNotIn("CGMES/Common-AP-Con-SHACL.ttl", self.names(profiles=[token]))
        self.assertEqual(
            self.names(profiles=["shared-constraints"]), ["CGMES/Common-AP-Con-SHACL.ttl"]
        )

    def test_profile_id_in_several_families(self):
        self.assertEqual(
            self.names(profiles=["topology"]),
            ["CGMES/Topology-AP-Con-Simple-SHACL.ttl", "NCP/Topology-AP-Con-Simple-SHACL.ttl"],
        )
        self.assertEqual(
            self.names(profiles=["topology"], families=["NCP"]),
            ["NCP/Topology-AP-Con-Simple-SHACL.ttl"],
        )

    def test_family_selection(self):
        self.assertEqual(
            self.names(families=["NCP"]),
            ["NCP/Schedule-AP-Con-Simple-SHACL.ttl", "NCP/Topology-AP-Con-Simple-SHACL.ttl"],
        )
        self.assertEqual(self.names(families=["ncp"]), self.names(families=["NCP"]))
        self.assertEqual(len(self.names(families=["CGMES", "NCP"])), 6)

    def test_several_profiles_comma_separated_and_repeated_are_one_run_per_file(self):
        once = self.names(profiles=["equipment", "schedule"])
        self.assertEqual(len(once), 3)
        self.assertEqual(self.names(profiles=["equipment,schedule"]), once)
        self.assertEqual(self.names(profiles=["equipment", "EQ", "equipment"]),
                         self.names(profiles=["equipment"]))

    def test_unknown_profile_lists_valid_ids(self):
        with self.assertRaises(dc.SelectionError) as raised:
            self.names(profiles=["nope"])
        message = str(raised.exception)
        self.assertIn("unknown profile 'nope'", message)
        for valid in ("equipment (EQ)", "topology (TP)", "schedule", "shared-constraints"):
            self.assertIn(valid, message)

    def test_unknown_family_lists_valid_ids(self):
        with self.assertRaises(dc.SelectionError) as raised:
            self.names(families=["XYZ"])
        self.assertIn("unknown family 'XYZ'", str(raised.exception))
        self.assertIn("CGMES, NCP", str(raised.exception))

    def test_known_profile_in_the_wrong_family_matches_zero_files(self):
        with self.assertRaises(dc.SelectionError) as raised:
            self.names(profiles=["schedule"], families=["CGMES"])
        self.assertIn("matches no SHACL file", str(raised.exception))

    def test_unknown_id_fails_even_next_to_a_valid_one(self):
        with self.assertRaises(dc.SelectionError):
            self.names(profiles=["equipment", "nope"])

    def test_profile_override_is_respected(self):
        config = dc.load_config(self.config_path)
        config["repositories"][0]["families"][0]["profile_overrides"] = {
            "Common-AP-Con-SHACL.ttl": "Topology"
        }
        catalog = dc.build_catalog(config)
        names = [
            s["shacl_file"]
            for s in dc.select_sources(config, profiles=["topology"], families=["CGMES"], catalog=catalog)
        ]
        self.assertEqual(names, ["Common-AP-Con-SHACL.ttl", "Topology-AP-Con-Simple-SHACL.ttl"])

    def test_family_declared_alias(self):
        config = dc.load_config(self.config_path)
        config["repositories"][1]["families"][0]["profile_aliases"] = {"SCHED": "schedule"}
        catalog = dc.build_catalog(config)
        names = [s["shacl_file"] for s in dc.select_sources(config, profiles=["sched"], catalog=catalog)]
        self.assertEqual(names, ["Schedule-AP-Con-Simple-SHACL.ttl"])

    def test_list_profiles(self):
        with mock.patch.object(dc, "load_config", lambda *a, **k: self.config):
            records = dc.list_profiles(self.config)
        by_key = {(r["family"], r["id"]): r for r in records}
        self.assertEqual(by_key[("CGMES", "equipment")]["aliases"], ["EQ"])
        self.assertEqual(by_key[("CGMES", "equipment")]["files"], 2)
        self.assertEqual(by_key[("CGMES", "shared-constraints")]["files"], 1)


class SelectDataRepositoryTests(Workspace):
    def test_all_by_default_in_config_order(self):
        self.assertEqual([r["id"] for r in dc.select_data_repositories(self.config)], ["repoa", "repob"])

    def test_one_repeatable_and_comma_separated_keep_config_order(self):
        ids = lambda *a: [r["id"] for r in dc.select_data_repositories(self.config, a[0])]  # noqa: E731
        self.assertEqual(ids(["repob"]), ["repob"])
        self.assertEqual(ids(["repob", "repoa"]), ["repoa", "repob"])
        self.assertEqual(ids(["repob,repoa"]), ["repoa", "repob"])
        self.assertEqual(ids(["REPOA"]), ["repoa"])

    def test_unknown_repository_lists_valid_ids(self):
        with self.assertRaises(dc.SelectionError) as raised:
            dc.select_data_repositories(self.config, ["nope"])
        self.assertIn("unknown data repository 'nope'", str(raised.exception))
        self.assertIn("repoa, repob", str(raised.exception))

    def test_split_ids(self):
        self.assertEqual(dc.split_ids(["a,b", "c d", "a", ""]), ["a", "b", "c", "d"])
        self.assertEqual(dc.split_ids(None), [])
        self.assertEqual(dc.split_ids("x,y"), ["x", "y"])


class CliTests(Workspace):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"DASHBOARD_CONFIG": str(self.config_path)}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = dc.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_list_shacl_unfiltered(self):
        code, out, _ = self.run_cli("--list-shacl")
        self.assertEqual(code, 0)
        self.assertEqual(len(out.splitlines()), 6)

    def test_list_shacl_profile_and_family(self):
        code, out, _ = self.run_cli("--list-shacl", "--profile", "EQ", "--family", "CGMES")
        self.assertEqual(code, 0)
        self.assertEqual(
            [Path(line).name for line in out.splitlines()],
            ["Equipment-AP-Con-Complex-SHACL.ttl", "Equipment-AP-Con-Simple-SHACL.ttl"],
        )

    def test_list_shacl_unknown_profile_exits_2_with_stderr_message(self):
        code, out, err = self.run_cli("--list-shacl", "--profile", "nope")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("unknown profile 'nope'", err)

    def test_export_shell_unchanged_without_selection(self):
        code, out, _ = self.run_cli("--export-shell")
        self.assertEqual(code, 0)
        values = dict(line.split("=", 1) for line in out.splitlines())
        self.assertEqual(
            set(values),
            {"GDB_URL", "HISTORY_GRAPH", "DATA_REPO_IDS", "DATA_REPO_TITLES",
             "DATA_REPO_GRAPHDB_NAMES", "VALIDATE_REPO"},
        )
        self.assertEqual(shlex.split(values["DATA_REPO_IDS"]), ["repoa repob"])  # one quoted word, as before
        self.assertEqual(values["DATA_REPO_IDS"].strip("'").split(), ["repoa", "repob"])
        self.assertEqual(values["DATA_REPO_GRAPHDB_NAMES"].strip("'").split(), ["repo-a", "repo-b"])
        self.assertEqual(values["VALIDATE_REPO"], "repo-a")

    def test_export_shell_with_repository(self):
        code, out, _ = self.run_cli("--export-shell", "--repository", "repob")
        self.assertEqual(code, 0)
        values = dict(line.split("=", 1) for line in out.splitlines())
        self.assertEqual(values["DATA_REPO_IDS"], "repob")
        self.assertEqual(values["DATA_REPO_GRAPHDB_NAMES"], "repo-b")
        self.assertEqual(values["VALIDATE_REPO"], "repo-b")

    def test_export_shell_unknown_repository(self):
        code, out, err = self.run_cli("--export-shell", "--repository", "nope")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("unknown data repository 'nope'", err)

    def test_list_profiles(self):
        code, out, _ = self.run_cli("--list-profiles")
        self.assertEqual(code, 0)
        self.assertIn("CGMES\tequipment\tEQ\t2 file(s)", out)


@unittest.skipUnless(BASH, "bash is not available")
class DryRunScriptTests(Workspace):
    """The bash script, offline: --dry-run (and fail-fast selections) never log in."""

    def run_script(self, *args, env=None):
        full_env = {k: v for k, v in os.environ.items()
                    if k not in ("GDBUSER", "GDBPASS") and not k.startswith("VALIDATE_")}
        full_env.update({
            "DASHBOARD_CONFIG": str(self.config_path),
            "GDB_BASE_URL": "http://127.0.0.1:9/",  # a login would be refused, loudly
        })
        full_env.update(env or {})
        log = ROOT / "batch-gdb.log"
        before = log.stat().st_mtime_ns if log.exists() else None
        proc = subprocess.run(
            [BASH, str(SCRIPT), *args], capture_output=True, text=True, env=full_env, timeout=120,
        )
        after = log.stat().st_mtime_ns if log.exists() else None
        self.assertEqual(before, after, "a dry run / failed selection must not touch batch-gdb.log")
        return proc

    def pairs(self, proc):
        return [line.strip() for line in proc.stdout.splitlines() if line.startswith("  [")]

    def test_help_exits_0(self):
        proc = self.run_script("--help")
        self.assertEqual(proc.returncode, 0)
        for option in ("--repository", "--profile", "--family", "--dry-run", "VALIDATE_PROFILE"):
            self.assertIn(option, proc.stdout)

    def test_dry_run_without_selection_lists_every_pair(self):
        proc = self.run_script("--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("DRY RUN", proc.stdout)
        self.assertIn("FULL RUN", proc.stdout)
        self.assertIn("6 SHACL file(s) x 2 data repositories = 12 POST(s)", proc.stdout)
        self.assertEqual(len(self.pairs(proc)), 12)
        self.assertIn("[repoa] Common-AP-Con-SHACL.ttl", self.pairs(proc))
        self.assertIn("[repob] Schedule-AP-Con-Simple-SHACL.ttl", self.pairs(proc))
        self.assertNotIn("login failed", proc.stdout.lower())

    def test_dry_run_repository(self):
        proc = self.run_script("--dry-run", "--repository", "repob")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("PARTIAL RUN", proc.stdout)
        self.assertEqual(len(self.pairs(proc)), 6)
        self.assertTrue(all(pair.startswith("[repob]") for pair in self.pairs(proc)))

    def test_dry_run_profile_alias(self):
        proc = self.run_script("--profile", "EQ", "--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("profiles: EQ", proc.stdout)
        self.assertIn("SHACL files: 2 of 6", proc.stdout)
        self.assertEqual(
            self.pairs(proc),
            [f"[{repo}] Equipment-AP-Con-{kind}-SHACL.ttl"
             for repo in ("repoa", "repob") for kind in ("Complex", "Simple")],
        )

    def test_dry_run_family_and_repository(self):
        proc = self.run_script("--dry-run", "--family", "NCP", "--repository", "repob")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            self.pairs(proc),
            ["[repob] Schedule-AP-Con-Simple-SHACL.ttl", "[repob] Topology-AP-Con-Simple-SHACL.ttl"],
        )

    def test_repeated_and_comma_separated_options_and_equals_form(self):
        proc = self.run_script("--dry-run", "--profile=EQ", "--profile", "schedule,tp", "--repository=repoa")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.pairs(proc)), 2 + 1 + 2)  # EQ + schedule + topology (both families)

    def test_environment_variables_and_cli_precedence(self):
        env = {"VALIDATE_PROFILE": "EQ", "VALIDATE_REPOSITORY": "repoa", "VALIDATE_DRY_RUN": "true"}
        proc = self.run_script(env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("DRY RUN", proc.stdout)
        self.assertEqual(len(self.pairs(proc)), 2)
        proc = self.run_script("--profile", "schedule", env=env)  # the option replaces the variable
        self.assertEqual(self.pairs(proc), ["[repoa] Schedule-AP-Con-Simple-SHACL.ttl"])
        proc = self.run_script("--dry-run", env={"VALIDATE_PROFILE": "", "VALIDATE_REPOSITORY": "",
                                                 "VALIDATE_FAMILY": ""})
        self.assertIn("FULL RUN", proc.stdout)

    def test_dry_run_flag_false_in_env_does_not_dry_run(self):
        # With VALIDATE_DRY_RUN=false the script proceeds past the selection and
        # stops at the missing credentials -- still before any network access.
        proc = self.run_script(env={"VALIDATE_DRY_RUN": "false"})
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn("DRY RUN", proc.stdout)
        self.assertIn("GDBUSER", proc.stderr)

    def assert_fails_fast(self, proc, *needles):
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertEqual(self.pairs(proc), [])
        self.assertNotIn("START", proc.stdout)
        self.assertNotIn("login", (proc.stdout + proc.stderr).lower().replace("nothing was validated", ""))
        for needle in needles:
            self.assertIn(needle, proc.stderr)

    def test_unknown_profile_fails_fast(self):
        self.assert_fails_fast(self.run_script("--profile", "nope"),
                               "unknown profile 'nope'", "equipment (EQ)")
        self.assert_fails_fast(self.run_script("--profile", "nope", "--dry-run"),
                               "unknown profile 'nope'")

    def test_unknown_family_and_repository_fail_fast(self):
        self.assert_fails_fast(self.run_script("--family", "XYZ"), "unknown family 'XYZ'", "CGMES, NCP")
        self.assert_fails_fast(self.run_script("--repository", "nope"),
                               "unknown data repository 'nope'", "repoa, repob")

    def test_zero_file_selection_fails_fast(self):
        self.assert_fails_fast(self.run_script("--profile", "schedule", "--family", "CGMES"),
                               "matches no SHACL file")

    def test_bad_usage(self):
        proc = self.run_script("--bogus")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown option", proc.stderr)
        proc = self.run_script("--profile")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("needs a value", proc.stderr)

    def test_script_syntax(self):
        proc = subprocess.run([BASH, "-n", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)


CURL_SHIM = """#!/usr/bin/env bash
# Stands in for curl: a login answers with a token header, a validate POST with HTTP 200.
echo "$*" >> "$SHIM_CALLS"
out=""; hdr=""
while [[ $# -gt 0 ]]; do
  case "$1" in -D) hdr="$2"; shift ;; -o) out="$2"; shift ;; esac
  shift
done
[[ -z "$hdr" ]] || echo "authorization: GDB shim-token" > "$hdr"
[[ -z "$out" ]] || echo "ok" > "$out"
printf 200
"""


@unittest.skipUnless(BASH, "bash is not available")
class RunWithStubsTests(Workspace):
    """A real (non-dry) run of the script with curl and the GraphDB writers stubbed."""

    def run_stubbed(self, *args):
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work, True)
        for name in ("validate-all-and-write-to-gdb.sh", "dashboard_config.py"):
            shutil.copy(ROOT / name, work / name)
        calls = work / "calls.txt"
        (work / "write-validation-run-to-gdb.py").write_text(
            "import sys\nopen(%r, 'a').write('WRITE ' + ' '.join(sys.argv[1:]) + '\\n')\n" % str(calls))
        (work / "gdb_history.py").write_text(
            "import sys\nopen(%r, 'a').write('PRUNE ' + ' '.join(sys.argv[1:]) + '\\n')\n" % str(calls))
        (work / "build_dashboard_gdb.py").write_text(
            "open(%r, 'a').write('BUILD\\n')\n" % str(calls))
        bin_dir = work / "bin"
        bin_dir.mkdir()
        (bin_dir / "curl").write_text(CURL_SHIM)
        (bin_dir / "curl").chmod(0o755)
        env = {k: v for k, v in os.environ.items() if not k.startswith("VALIDATE_")}
        env.update({
            "DASHBOARD_CONFIG": str(self.config_path), "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "GDBUSER": "u", "GDBPASS": "p", "SHIM_CALLS": str(work / "curl.txt"),
        })
        proc = subprocess.run([BASH, str(work / "validate-all-and-write-to-gdb.sh"), *args],
                              capture_output=True, text=True, env=env, timeout=120, cwd=work)
        lines = calls.read_text().splitlines() if calls.exists() else []
        log = (work / "batch-gdb.log").read_text() if (work / "batch-gdb.log").exists() else ""
        return proc, lines, log

    def test_profile_run_writes_and_prunes_only_the_selected_files(self):
        proc, lines, log = self.run_stubbed("--profile", "EQ", "--repository", "repoa")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        writes = [line for line in lines if line.startswith("WRITE")]
        self.assertEqual(len(writes), 2)
        self.assertTrue(all("--data-repository-id repoa" in line and "Equipment-AP-Con" in line
                            for line in writes))
        prunes = [line for line in lines if line.startswith("PRUNE")]
        self.assertEqual(len(prunes), 1)  # one retention pass, for the one selected repository
        self.assertIn("--graphdb-repository repo-a", prunes[0])
        self.assertEqual(prunes[0].count("--file"), 2)
        self.assertIn("--file Equipment-AP-Con-Complex-SHACL.ttl", prunes[0])
        self.assertNotIn("Topology", prunes[0])
        self.assertIn("BUILD", lines)
        for text in (proc.stdout, log):
            self.assertIn("Selection: PARTIAL RUN", text)
            self.assertIn("profiles: EQ", text)
        self.assertIn("Partial run: SHACL files and data repositories outside the selection", proc.stdout)

    def test_full_run_prunes_the_whole_graph_of_each_repository(self):
        proc, lines, log = self.run_stubbed()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(len([l for l in lines if l.startswith("WRITE")]), 12)
        prunes = [line for line in lines if line.startswith("PRUNE")]
        self.assertEqual(len(prunes), 2)
        self.assertTrue(all("--file" not in line for line in prunes))
        self.assertIn("Selection: FULL RUN", log)
        self.assertNotIn("Partial run", proc.stdout)

    def test_repository_only_run_still_prunes_that_whole_graph(self):
        proc, lines, _ = self.run_stubbed("--repository", "repob")
        prunes = [line for line in lines if line.startswith("PRUNE")]
        self.assertEqual(len(prunes), 1)
        self.assertIn("--graphdb-repository repo-b", prunes[0])
        self.assertNotIn("--file", prunes[0])
        self.assertEqual(len([l for l in lines if l.startswith("WRITE")]), 6)

    def test_unknown_profile_stops_before_login(self):
        proc, lines, _ = self.run_stubbed("--profile", "nope")
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(lines, [])  # no writer, no prune, no build ...
        self.assertFalse((Path(proc.args[1]).parent / "curl.txt").exists())  # ... and curl never ran


class RetentionSelectionTests(unittest.TestCase):
    """Which files a (partial) run's retention pass touches."""

    def test_files_to_prune(self):
        everything = lambda: ["a", "b", "c"]  # noqa: E731
        self.assertEqual(gh.files_to_prune("", everything), ["a", "b", "c"])
        self.assertEqual(gh.files_to_prune([], everything), ["a", "b", "c"])
        self.assertEqual(gh.files_to_prune("b", everything), ["b"])
        self.assertEqual(gh.files_to_prune(["c", "a", "c"], everything), ["c", "a"])

    def test_only_listed_files_are_pruned_and_the_graph_is_not_listed(self):
        history = {"graph": "g", "sparql": "unused", "repository": "r", "base_url": "http://x/"}
        with mock.patch.object(gh, "prune_file") as prune, \
                mock.patch.object(gh, "history_files", side_effect=AssertionError("listed the graph")):
            count = gh.prune_all(history, 2, 1, "", only=["a.ttl", "b.ttl"], verbose=False)
        self.assertEqual(count, 2)
        self.assertEqual([call.args[1] for call in prune.call_args_list], ["a.ttl", "b.ttl"])

    def test_no_selection_prunes_every_file_in_the_graph(self):
        history = {"graph": "g", "sparql": "unused", "repository": "r", "base_url": "http://x/"}
        with mock.patch.object(gh, "prune_file") as prune, \
                mock.patch.object(gh, "history_files", return_value=["a.ttl", "b.ttl", "c.ttl"]):
            gh.prune_all(history, 2, 1, "", verbose=False)
        self.assertEqual([call.args[1] for call in prune.call_args_list], ["a.ttl", "b.ttl", "c.ttl"])

    def test_cli_accepts_repeated_file(self):
        with mock.patch.object(sys, "argv", ["gdb_history.py", "--file", "a.ttl", "--file", "b.ttl"]):
            self.assertEqual(gh.parse_args().file, ["a.ttl", "b.ttl"])
        with mock.patch.object(sys, "argv", ["gdb_history.py"]):
            self.assertEqual(gh.parse_args().file, [])


try:
    from rdflib import BNode, Dataset, Literal, Namespace, RDF, URIRef, XSD
    import rdflib.plugins.sparql as _sparql_engine  # needs a compatible pyparsing
except (ImportError, AttributeError):  # pragma: no cover - rdflib is a documented dependency
    Dataset = None

SH = Namespace("http://www.w3.org/ns/shacl#")
EX = Namespace("http://example.org/ns#")
GRAPH = "https://example.org/history"


def add_run(graph, shacl_file, finished_at, n_results=2, error=False):
    report = BNode()
    graph.add((report, RDF.type, SH.ValidationReport))
    graph.add((report, EX.file, Literal(shacl_file)))
    graph.add((report, EX.dataRepositoryId, Literal("repoa")))
    graph.add((report, EX.finishedAt, Literal(finished_at, datatype=XSD.dateTime)))
    graph.add((report, EX.durationSeconds, Literal("1.5", datatype=XSD.decimal)))
    graph.add((report, EX.httpStatus, Literal("200", datatype=XSD.integer)))
    if error:
        graph.add((report, EX.executionError, Literal(True)))
        graph.add((report, EX.errorText, Literal("boom")))
        return
    graph.add((report, SH.conforms, Literal(n_results == 0)))
    for number in range(n_results):
        result = BNode()
        graph.add((report, SH.result, result))
        graph.add((result, RDF.type, SH.ValidationResult))
        graph.add((result, SH.focusNode, URIRef(f"urn:node:{shacl_file}:{finished_at}:{number}")))
        graph.add((result, SH.resultSeverity, SH.Violation))


def json_bindings(result):
    """rdflib SELECT result -> the SPARQL JSON bindings gdb_source expects."""
    rows = []
    for row in result:
        binding = {}
        for name, term in row.asdict().items():
            if isinstance(term, Literal):
                entry = {"type": "literal", "value": str(term)}
                if term.datatype:
                    entry["datatype"] = str(term.datatype)
            elif isinstance(term, BNode):
                entry = {"type": "bnode", "value": str(term)}
            else:
                entry = {"type": "uri", "value": str(term)}
            binding[name] = entry
        rows.append(binding)
    return rows


@unittest.skipIf(Dataset is None, "rdflib with a working SPARQL engine is not installed")
class PartialRunHistoryTests(unittest.TestCase):
    """The real retention + reader SPARQL, run against an in-memory dataset.

    File A is re-validated (a partial run); file B is not. The retention pass for
    A must leave B's latest results alone, and the reader must show the newest
    run of each file -- A's new one, B's older one.
    """

    def setUp(self):
        self.ds = Dataset()
        self.graph = self.ds.graph(URIRef(GRAPH))
        self.history = {"graph": GRAPH, "repository": "r", "base_url": "http://x/",
                        "sparql": "http://x/repositories/r"}
        self.updates = mock.patch.object(
            gh, "sparql_update", lambda history, update, auth="", timeout=0: self.ds.update(update)
        )
        self.reads = mock.patch.object(
            gs, "sparql_select",
            lambda endpoint, query, timeout=0: json_bindings(self.ds.query(query)),
        )
        self.updates.start()
        self.reads.start()
        self.addCleanup(self.updates.stop)
        self.addCleanup(self.reads.stop)

    def results_of(self, shacl_file):
        """{finishedAt: result count} for the runs of one file that still have results."""
        out = {}
        for report in self.graph.subjects(EX.file, Literal(shacl_file)):
            count = len(list(self.graph.objects(report, SH.result)))
            out[str(self.graph.value(report, EX.finishedAt))] = count
        return out

    def seed(self):
        # A has two old runs, B has one run from an earlier full run.
        add_run(self.graph, "A.ttl", "2026-01-01T10:00:00+00:00", 3)
        add_run(self.graph, "A.ttl", "2026-01-02T10:00:00+00:00", 3)
        add_run(self.graph, "B.ttl", "2026-01-02T11:00:00+00:00", 5)

    def test_pruning_a_revalidated_file_never_touches_other_files(self):
        self.seed()
        b_before = self.results_of("B.ttl")
        add_run(self.graph, "A.ttl", "2026-02-01T10:00:00+00:00", 4)  # the partial run
        gh.prune_all(self.history, 2, 1, "", only=["A.ttl"], verbose=False)

        a = self.results_of("A.ttl")
        self.assertEqual(sorted(a), ["2026-01-02T10:00:00+00:00", "2026-02-01T10:00:00+00:00"])
        self.assertEqual(a["2026-02-01T10:00:00+00:00"], 4)       # newest keeps its results
        self.assertEqual(a["2026-01-02T10:00:00+00:00"], 0)       # previous keeps only its timing
        self.assertEqual(self.results_of("B.ttl"), b_before)       # B is untouched
        self.assertEqual(b_before, {"2026-01-02T11:00:00+00:00": 5})

    def test_listed_only_pruning_leaves_an_over_long_history_of_other_files_alone(self):
        for day in ("01", "02", "03"):  # B holds more runs than the window keeps
            add_run(self.graph, "B.ttl", f"2026-01-{day}T11:00:00+00:00", 5)
        add_run(self.graph, "A.ttl", "2026-02-01T10:00:00+00:00", 4)
        gh.prune_all(self.history, 2, 1, "", only=["A.ttl"], verbose=False)
        self.assertEqual(len(self.results_of("B.ttl")), 3)          # untouched
        with mock.patch.object(gs, "sparql_select",
                               lambda e, q, timeout=0: json_bindings(self.ds.query(q))):
            gh.prune_all(self.history, 2, 1, "", verbose=False)     # the full-run form
        self.assertEqual(sorted(self.results_of("B.ttl").values()), [0, 5])  # window applied

    def test_whole_graph_window_is_per_file_so_it_is_also_safe(self):
        self.seed()
        add_run(self.graph, "A.ttl", "2026-02-01T10:00:00+00:00", 4)
        with mock.patch.object(gh.gs, "sparql_select", lambda e, q, timeout=0: json_bindings(self.ds.query(q))):
            gh.prune_all(self.history, 2, 1, "", verbose=False)
        self.assertEqual(self.results_of("B.ttl"), {"2026-01-02T11:00:00+00:00": 5})

    def test_pruning_with_no_listed_files_is_a_noop_for_the_listed_only_form(self):
        self.seed()
        before = (len(self.graph), self.results_of("A.ttl"), self.results_of("B.ttl"))
        gh.prune_all(self.history, 2, 1, "", only=["C.ttl"], verbose=False)  # a file with no runs
        self.assertEqual((len(self.graph), self.results_of("A.ttl"), self.results_of("B.ttl")), before)

    def test_reader_shows_the_latest_run_of_each_file(self):
        self.seed()
        add_run(self.graph, "A.ttl", "2026-02-01T10:00:00+00:00", 4)
        gh.prune_all(self.history, 2, 1, "", only=["A.ttl"], verbose=False)
        snapshot = gs.load_runs(self.history)
        selected = snapshot["selected"]
        self.assertEqual(sorted(selected), ["A.ttl", "B.ttl"])
        self.assertEqual(selected["A.ttl"]["finished_at"], "2026-02-01T10:00:00+00:00")
        self.assertEqual(len(selected["A.ttl"]["results"]), 4)
        self.assertEqual(selected["A.ttl"]["previous_finished_at"], "2026-01-02T10:00:00+00:00")
        # B comes from the earlier full run and keeps its results.
        self.assertEqual(selected["B.ttl"]["finished_at"], "2026-01-02T11:00:00+00:00")
        self.assertEqual(len(selected["B.ttl"]["results"]), 5)

    def test_error_run_replaces_only_its_own_files_results(self):
        # Documented behaviour (not partial-specific): a failed re-validation is
        # recorded as the newest run of THAT file, whose older results are stripped.
        self.seed()
        add_run(self.graph, "A.ttl", "2026-02-01T10:00:00+00:00", error=True)
        gh.prune_all(self.history, 2, 1, "", only=["A.ttl"], verbose=False)
        self.assertEqual(sum(self.results_of("A.ttl").values()), 0)
        self.assertEqual(self.results_of("B.ttl"), {"2026-01-02T11:00:00+00:00": 5})


if __name__ == "__main__":
    unittest.main()
