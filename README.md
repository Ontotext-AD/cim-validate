# ReliCapGrid ENTSO-E × Application-Profiles SHACL evaluation

SHACL validation of the **ReliCapGrid ENTSO-E** test data against the CGMES
and NCP (Network Code Profiles) Application-Profiles shapes. Every validation
run is recorded in a GraphDB named graph, and the latest run of each SHACL file
is rendered as a browsable static dashboard.

**[View the dashboard →](https://ontotext-ad.github.io/cim-validate/)**

## Links

- **Shapes** — [`entsoe/CGMES-AP`](https://github.com/entsoe/CGMES-AP) (`CGMES/SHACL`) and [`entsoe/NC-AP`](https://github.com/entsoe/NC-AP) (`NCP/SHACL`).
- **Data** — [`entsoe/relicapgrid`](https://github.com/entsoe/relicapgrid),
  loaded into the GraphDB repository
  [`relicapgrid` on a local GraphDB instance](http://localhost:7200/).
- **Results** — [dashboard on GitHub Pages](https://ontotext-ad.github.io/cim-validate/), with family matrices, timings, and focus-node drill-down pages.

## One pipeline

```bash
export GDBUSER=<username>
export GDBPASS=<password>
./validate-all-and-write-to-gdb.sh
```

That single script does everything:

1. **Validate** — POST every SHACL file listed in `dashboard-config.json` to
   each GraphDB data repository in `data_repositories[]`, one request per
   file per data repository.
2. **Record** — parse each response with `write-validation-run-to-gdb.py` and
   append it to the validation-history named graph. No `validation-report.ttl`
   or `timing.txt` is ever written to disk.
3. **Prune** — re-apply the retention window with `gdb_history.py`, so the
   graph keeps the last two timings per file and the results of the newest run.
4. **Build** — rebuild `index.html` and `dashboard/` from that graph with
   `build_dashboard_gdb.py`.

### Validate only part of it

You do not have to validate every profile against every repository. Each option is
repeatable and takes comma-separated lists; with none, everything is validated.

| Option | Env var | Validates only |
|---|---|---|
| `--repository ID` | `VALIDATE_REPOSITORY` | these `data_repositories[].id` values (`relicapgrid`, `realgrid10`) |
| `--family ID` | `VALIDATE_FAMILY` | these families (`CGMES`, `NCP`) |
| `--profile ID` | `VALIDATE_PROFILE` | the SHACL files of these ontology profiles |
| `--dry-run` | `VALIDATE_DRY_RUN` | prints the (repository, SHACL file) pairs and exits: no login, writes, or build |

```bash
./validate-all-and-write-to-gdb.sh --profile EQ --dry-run      # what would run
./validate-all-and-write-to-gdb.sh --repository relicapgrid --profile EQ,SSH
VALIDATE_FAMILY=NCP VALIDATE_REPOSITORY=realgrid10 ./validate-all-and-write-to-gdb.sh
```

`--profile` accepts the dashboard's profile id, its short last segment
(`equipment`), or an alias (`EQ`, `EQBD`, `SSH`, `SV`, `TP`, `DL`, `GL`, `DY`, `OP`,
`SC`, `FH`); a family can add aliases through an optional `profile_aliases` map in
`dashboard-config.json`. The "Shared constraints" files are selected only by
`--profile shared-constraints`. An unknown id, or a selection that matches no file,
stops before any login and lists the valid ids; `python3 dashboard_config.py
--list-profiles` prints them. A partial run is safe: retention is per SHACL file,
files and repositories outside the selection keep their latest run, and the
dashboard shows the newest run of each file. The GitHub **validate** workflow has
matching optional `repository` / `profile` / `family` inputs; the nightly run sends
none, so it stays a full run.

```mermaid
flowchart TB
  subgraph inputs["Inputs"]
    APL["entsoe/CGMES-AP · entsoe/NC-AP<br/>CGMES/SHACL · NCP/SHACL"]
    CFG["dashboard-config.json"]
    DATA["GraphDB data repositories<br/>data_repositories[]"]
  end

  subgraph pipeline["validate-all-and-write-to-gdb.sh"]
    CURL["curl POST<br/>/validate/file"]
    WR["write-validation-run-to-gdb.py"]
    GH["gdb_history.py"]
    BD["build_dashboard_gdb.py"]
  end

  subgraph graph["GraphDB history repository"]
    HIST[("named graph<br/>…/SHACL/reports")]
  end

  subgraph render["Dashboard build"]
    GS["gdb_source.py<br/>SPARQL → run records"]
    DC["dashboard_config.py<br/>PROF catalog"]
    CUBE["cube_dashboard.py<br/>build(collect=…)"]
    CR["collect-results.py<br/>library: IRI, SHACL index, links"]
    CT["collect-timings.py<br/>library: format_duration()"]
  end

  subgraph out["Published site"]
    HTML["index.html"]
    DASH["dashboard/<br/>cube.json · rows.json · runs/"]
  end

  APL --> CURL
  DATA --> CURL
  CURL -->|"temp Turtle, then deleted"| WR
  WR --> HIST
  WR -->|"prune_file() per SHACL file"| GH
  GH -->|"whole-graph prune at batch end"| HIST
  HIST --> GS
  CFG --> DC
  APL --> DC
  GS --> BD
  DC --> CUBE
  BD -->|"injects collect()"| CUBE
  CR -.->|"loaded by filename"| CUBE
  CT -.->|"loaded by filename"| CUBE
  CUBE --> HTML
  CUBE --> DASH
```

`collect-results.py` and `collect-timings.py` are libraries loaded by
`cube_dashboard.py`, not pipeline steps.

Rebuilding the dashboard without revalidating is one command:

```bash
python3 build_dashboard_gdb.py
```

When GraphDB security is on, export the same `GDBUSER` and `GDBPASS` the batch
script uses. The build logs in against `validation_history.base_url` and sends
that token on history reads and focus-node presence checks. Leave both unset
for an anonymous GraphDB. Neither value is read from `dashboard-config.json`.

## Layout

```
relicap-ap-shacl-eval/
├── validate-all-and-write-to-gdb.sh  # the pipeline: validate → record → prune → build
├── write-validation-run-to-gdb.py    # writes one validation run into the history graph
├── gdb_history.py              # retention window for that graph + standalone pruner
├── gdb_source.py               # SPARQL reader for the GraphDB validation-history graph
├── build_dashboard_gdb.py      # dashboard entry point + run-history page
├── cube_dashboard.py           # cube construction and static page generation
├── landing_cards.py            # landing template + repository/family cards
├── pages_descriptions.py       # family blurbs from GitHub (cached at build)
├── dashboard_config.py         # validated config + PROF source catalog
├── dashboard-config.json       # repositories, families, history graph, retention, links
├── index.template.html         # hand-edited landing (banner, hero, sections)
├── tests/test_landing.py       # offline tests for landing pieces
├── collect-results.py          # library: IRI shortening, SHACL index, GitHub/GraphDB links
├── collect-timings.py          # library: duration formatting
├── dashboard.css               # shared styles for the dashboard
├── favicon/                    # Graphwise favicon pack (SVG/ICO/PNG + manifest)
├── validation-result-model.ttl # the shape of what is written into the graph
├── index.html                  # generated landing (cards + stats + table; git-ignored)
└── dashboard/
    ├── r/                      # repository/family/profile/shape pages
    ├── runs/                   # every recorded run, with Δ against the previous one
    ├── **/rows.json            # per-scope sort payload, fetched on first sort
    └── cube.json               # whole cube as one machine-readable artifact
```

`collect-results.py` and `collect-timings.py` are helper libraries loaded by
`cube_dashboard.py`, not commands — they have no `main()` and read no files.

## The dashboard

`build_dashboard_gdb.py` writes a static cube:

```
all data repositories → data repository → family → ontology profile → SHACL file → individual SHACL shape
```

- `index.html` is built from **`index.template.html`**: banner and hero (edit by
  hand), **data repository cards**, **profile family cards** (rollup plus a chip
  per data repository), summary tiles, and a sortable table with one row per
  configured GraphDB data repository. Generated output is git-ignored; edit the
  template and `dashboard-config.json`, not `index.html`.
- `dashboard/r/<data-repository>/index.html` aggregates configured families.
- `dashboard/r/<data-repository>/f/<family>/index.html` aggregates ontology profiles.
- `.../p/<profile>/index.html` aggregates the profile's SHACL files. The
  frontmatter links to the profile's RDFS ontology on GitHub.
- `.../sf/<file>/index.html` lists that file's individual shapes, with the same
  measures and column sorting as the levels above. The frontmatter links to
  the SHACL file on GitHub. Shape rows carry no timing: GraphDB times a whole
  SHACL file, not its shapes.
- `.../s/<shape>/index.html` grounds one shape. Its frontmatter links to the exact
  SHACL declaration line; error and warning counts open focus-node evidence.

Every level uses timing sum/max, errors, warnings, shapes with errors, shapes with
warnings, good shapes, not validated shapes, and total shapes. Landing, data-repository, and family
frontmatter also shows **Validation execution errors**: runs that produced no
SHACL `sh:ValidationReport`, plus configured SHACL files with no run in that
data repository's graph. The tile links to the affected SHACL files, HTTP
statuses, and returned error text. Validation measures are additive, and the
build checks every rollup. A shape is classified in exactly one of four buckets
(error takes precedence over warning), so:

```
shapes with errors + shapes with warnings + good shapes + not validated shapes = total shapes
```

Errors and warnings count distinct focus nodes **per individual shape** and are
summed upward. Timing uses unique SHACL-file validation runs, so a run is counted
once at profile/family/repository levels. An individual shape has no timing of its
own (`time_sum` / `time_max` are `null` in `cube.json`, cells are blank).
A SHACL file whose run failed (an execution error), or that has no run, was not
validated: its declared shapes are counted as **Not validated**, never as good. The
*Not validated* column and the *Validation execution errors* tile describe the same
situation, one per shape and one per run.

All non-zero measures are links. Aggregate links open lower-level rows ordered
by that measure. Shape-level error/warning links open paginated evidence with
`sh:focusNode`, GitHub, `sh:message`, and `sh:sourceConstraint` columns.

### Sorting

Every column header on an aggregation table reorders the table by that measure:
first click descending, second ascending, third back to the default order. The
order is written into the page address as `#sort=<measure>&dir=<asc|desc>&page=<n>`,
so a sorted view can be bookmarked or shared, and measure links from the level
above land on an already-sorted table.

Sorting covers the scope's whole child set, not just the rows on the current
page, so it stays correct on profiles large enough to paginate. Each scope
directory carries a `rows.json` sidecar with its child rows; the browser fetches
it on the first sort only, so the default view costs no extra request. With
JavaScript off, or if the sidecar cannot be fetched, the pre-rendered tables and
their `p<n>.html` pages work exactly as before.

`dashboard/cube.json` holds the whole cube — every repository, family, profile,
and shape with all measures — for cross-cutting questions that no single page
answers. Pages do not read it. Shape entries carry no `page`: it is always the
parent SHACL file's page directory plus `s/<id>/index.html`. The file is
self-describing: top-level `description`, `levels` and `metric_descriptions` explain
every level and measure. `cube_quality_problems()` (enforced by `build()`) and
`cube_json_problems()` check the invariants (`dv + dw + good + not validated = total` everywhere,
parents equal the sum of their children, distinct-run timing); audit a build with
`python3 -c "import json, cube_dashboard as cd; print(cd.cube_json_problems(json.load(open('dashboard/cube.json'))))"`.

Links on the drill-down pages:

- `sh:focusNode` → GraphDB resource explorer when the IRI is in `data.graphdb_repository`; otherwise unlinked text.
- GitHub → code search in `data.instance_github_repository` for the same IRI.
- `sh:sourceConstraint` / shape name → the matching constraint in the profile SHACL file (`CGMES/SHACL` or `NCP/SHACL`).

### Landing page

Hand-edit **`index.template.html`** for the banner, brand, title, lead text, and section
headings. The build inserts generated blocks at markers (`head`, `repository-cards`,
`family-cards`, `summary-tiles`, `validation-table`, `scripts`); each required marker
must appear exactly once or the build stops. `meta` is optional (intro under the stats
table).

The landing shows `landing.repository_cards_limit` repository cards (default 2) plus a
**See more…** card to `dashboard/all/repositories/index.html`, the **Available
Datasets** page with a card for every configured repository. A repository with
`"public_access": true` gets an **Open in GraphDB** link there (to `graphdb_page`, by
default the Workbench page under `validation_history.base_url`).
Summary tiles use labels such as **Errors total** and **Shapes with errors** (same on
all cube pages).

Card text and ordering come from **`dashboard-config.json`**:

- `landing` — template path, `repository_cards_limit`, description fetch/cache settings.
- `data_repositories[]` — optional `order`, `hidden`, `summary`, `description`, `tags`, `links`,
  `public_access` (no GraphDB login; default `false`), `graphdb_page`.
- `repositories[].families[]` — optional `order`, `tags`, `description` (wins over fetch),
  `description_source` (default: GitHub repo page), and the same card fields.

Run offline checks: `python3 -m unittest discover -s tests`.

### Configuration

`dashboard-config.json` is the source of repository/family configuration. A
repository defines its checkout, upstream GitHub repository/ref, and an
extensible family list. Each family defines SHACL, RDFS, and PROF directories
plus optional `profile_overrides`.

PROF manifests provide the SHACL-to-ontology mapping, including CGMES
many-SHACL-to-one-RDFS mappings. Artifacts referenced by multiple profiles are
counted once under `Shared constraints (no single ontology)`. An explicit
override maps a SHACL filename to a PROF-derived profile ID.

## Truncation in the source reports

GraphDB caps each report at **1,000 results per constraint component** and
**10,000 per report**. When a cap is hit the report carries
`rdf4j:truncated true` and that profile's count is a **lower bound**.
Re-run with higher `validationResultsLimitPerConstraint` /
`validationResultsLimitTotal` for exact counts.

## How the runs are produced and stored

Validation runs against the instance-data repository named in
`data.graphdb_repository` (currently `relicapgrid`) on the GraphDB at
`validation_history.base_url`, which requires authentication.
`validate-all-and-write-to-gdb.sh` reads those values from
`dashboard-config.json`, logs in to obtain a bearer token, then validates
each configured SHACL file:

```bash
eval "$(python3 dashboard_config.py --export-shell)"
# authenticate and extract the bearer token
auth_header=$(curl -s "${GDB_URL}rest/login/<username>" \
  -X POST -H 'X-GraphDB-Password: <password>' -I | grep -i "authorization:")
token=${auth_header#*: }

# validate a shape file using the token
curl -X POST --header 'Accept: text/turtle' \
  -H "Authorization: Bearer ${token%$'\r'}" \
  "${GDB_URL}rest/repositories/${VALIDATE_REPO}/validate/file" \
  -F 'file=@<shape>.ttl;type=text/turtle'
```

Each response is parsed and appended immediately into
`validation_history.repository` / `validation_history.graph` by
`write-validation-run-to-gdb.py`. Nothing is kept on disk between the
validation request and the graph write, and the batch is re-runnable — there
is no resume script, because re-running simply appends fresh runs and the
retention window discards what falls outside it.

Each run is one `sh:ValidationReport` node carrying its own `ex:file`,
`ex:finishedAt`, `ex:durationSeconds`, `ex:httpStatus` and its own
`sh:result` → `sh:ValidationResult` nodes (`sh:focusNode`, `sh:sourceShape`,
`sh:resultSeverity`, `sh:resultMessage`, …), following
`validation-result-model.ttl`. The target graph is never dropped, so
re-running the script over time gives each SHACL file several timings, each
with the results that were valid at that time:

```sparql
PREFIX sh: <http://www.w3.org/ns/shacl#>
PREFIX ex: <http://example.org/ns#>
SELECT ?finishedAt ?durationSeconds ?focusNode ?severity WHERE {
  ?report a sh:ValidationReport ;
          ex:file "61970-456_StateVariables-AP-Con-Complex-SHACL.ttl" ;
          ex:finishedAt ?finishedAt ;
          ex:durationSeconds ?durationSeconds .
  OPTIONAL {
    ?report sh:result ?result .
    ?result sh:focusNode ?focusNode ; sh:resultSeverity ?severity .
  }
} ORDER BY ?finishedAt
```

Runs that return an error instead of a report are still recorded, flagged with
`ex:executionError true` and `ex:errorText`. Override the destination with
`GDB_HISTORY_REPOSITORY`, `GDB_HISTORY_GRAPH`, or `GDB_BASE_URL`.

## Building the dashboard from the graph

`build_dashboard_gdb.py` renders the cube from that history graph. It is the
only generator, and it writes `index.html` and `dashboard/`.

```bash
python3 build_dashboard_gdb.py                                # latest run per SHACL file
python3 build_dashboard_gdb.py --as-of 2026-09-20T00:00:00+03:00   # as of a point in time
python3 gdb_source.py                                         # just list the runs, no pages
```

A dashboard shows one state of the world, so the cube is built from the
**latest run per SHACL file** (or the latest at or before `--as-of`). The
landing frontmatter names the source repository and graph and links to
`dashboard/runs/index.html`. That page has two tables, with quick links to both:
the latest run of every SHACL file in every dataset (the runs the pages were
built from) with its `ex:finishedAt`, `ex:durationSeconds`, the change in run
time against the previous run, HTTP status, result count and outcome; and the
run before each of them (timing, HTTP status and outcome — older runs keep no
results). Each file links to a GraphDB SPARQL query over its own runs.

### History retention

The graph does not grow without bound. Per SHACL file it keeps:

| Kept | Default | Config key |
|------|---------|------------|
| Most recent runs (timings) | 2 | `validation_history.keep_timings` |
| Runs that keep their `sh:result` nodes | 1 (the newest) | `validation_history.keep_results` |

Two timings are what make the comparison possible: the landing page reports how
many files got slower or faster against the previous run, and the run-history
page shows a per-file Δ. Older runs keep their timing and status but no
results, which is where almost all the volume was — one full batch is roughly
19,000 result nodes.

Retention is applied per file as each run is written, so it is a property of
the upload rather than a cleanup job. Apply it to the whole graph at any time:

```bash
python3 gdb_history.py --dry-run   # report current size and the window
python3 gdb_history.py             # apply it (idempotent)
```

`validate-all-and-write-to-gdb.sh` runs it once more at the end of a batch, so
an interrupted batch still converges. Pass `--no-prune` to
`write-validation-run-to-gdb.py` to append without trimming.

Deletion is not reversible. Back the graph up before changing the window:

```bash
url=$(python3 -c "import dashboard_config as dc; from urllib.parse import quote; h=dc.history_settings(); print(f\"{h['sparql']}/statements?context={quote('<'+h['graph']+'>')}\")")
curl -s -H 'Accept: application/n-quads' "$url" -o history-backup.nq
```

Two things follow from reading runs out of a graph rather than a folder:

- A configured SHACL file with no run in the graph counts as one **validation
  execution error**, and shows up on the tile's evidence page.
- Reports in the graph that carry no `ex:file` cannot be attributed to a SHACL
  file. They are excluded, and their count is stated in the landing
  frontmatter.

Configure the source under `validation_history` in `dashboard-config.json`:

```json
"validation_history": {
  "base_url": "http://localhost:7200/",
  "repository": "cim-shacl",
  "graph": "https://github.com/entsoe/application-profiles/SHACL/reports",
  "index": "index.html",
  "dashboard_dir": "dashboard",
  "keep_timings": 2,
  "keep_results": 1
}
```

`GDB_BASE_URL`, `GDB_HISTORY_REPOSITORY`, and `GDB_HISTORY_GRAPH` override the
first three JSON fields. Scripts do not hardcode a history repository name;
they read `dashboard-config.json` through `dashboard_config.history_settings()`.

## Publishing

`.github/workflows/dashboard.yml` rebuilds `index.html` and `dashboard/` on
GitHub-hosted `ubuntu-latest` from the GraphDB history graph (public URL in
`dashboard-config.json`) and publishes that copy to GitHub Pages at
[ontotext-ad.github.io/cim-validate](https://ontotext-ad.github.io/cim-validate/).
Those generated files are git-ignored. `dashboard.css` and `favicon/` are
tracked assets copied alongside them. On the org free plan the repository must
stay **public** for Pages to be available. Validation stays on the self-hosted
runner; only the dashboard publish uses hosted runners.

The `build-dashboard` job passes repository secrets `GDBUSER` and `GDBPASS`
into that step only. Create both under **Settings → Secrets and variables →
Actions** on this repository. `deploy-dashboard` does not receive them, and
they are not written into `dashboard-config.json`.

`.github/workflows/validate.yml` runs `./validate-all-and-write-to-gdb.sh` on
the same runner, using the CPython 3.10.3 build for Ubuntu 18.04 because this
runner is Debian 10 and `actions/setup-python` has no build for it. **Run
workflow** starts the file on the branch selected in the UI. A push does not
start a batch. The daily run at 4:00 UTC is
`.github/workflows/schedule-validate.yml` on the default branch, which
dispatches this workflow at ref `main`. The script records and prunes
the history graph, then this workflow starts **Build dashboard** on
`main`.

Preview locally over HTTP (not `file://`, which blocks relative navigation):

```bash
python3 -m http.server 8765 --bind 127.0.0.1
# open http://127.0.0.1:8765/index.html
```
