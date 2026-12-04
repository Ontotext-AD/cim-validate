#!/usr/bin/env bash
# The whole pipeline, end to end:
#
#   1. validate the selected SHACL files (default: every configured one)
#      against EACH selected instance-data repository in dashboard-config.json
#      (data_repositories[]), one POST per file per data repository;
#   2. parse each response and append it to THAT data repository under the
#      shared named-graph IRI (write-validation-run-to-gdb.py) -- no report or
#      timing files are written to disk;
#   3. re-apply the retention window to EACH selected data repository
#      (gdb_history.py) -- to the whole graph after a full run, to only the
#      files that were validated after a profile/family run;
#   4. rebuild the dashboard from all data repositories (build_dashboard_gdb.py),
#      unless SKIP_DASHBOARD_BUILD=1 (the GitHub validation workflow sets this
#      and then starts the dashboard workflow, which publishes the pages).
#      A failed POST is logged and counted. The script still exits 0 so the
#      workflow publishes the runs that were recorded.
#
# Run it with --help for the selection options (--repository, --profile,
# --family, --dry-run).
#
# GraphDB URLs, data repositories, the history named graph, and the SHACL file
# list all come from dashboard-config.json. GDB_BASE_URL and
# GDB_HISTORY_GRAPH still override the matching JSON fields.
#
# Re-running does not overwrite previous runs, but history is bounded: each
# SHACL file keeps its last two timings and the validation results of the very
# last run only, so the dashboard can show the current state and how it differs
# from the run before it. The window is per file, so a partial run never
# touches the latest results of the files it did not validate; the dashboard
# shows, per data repository and file, the newest run that exists.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

usage() {
  cat <<'EOF'
Usage: validate-all-and-write-to-gdb.sh [options]

Validates SHACL files against data repositories (GraphDB), records each run in
GraphDB, applies the retention window and rebuilds the dashboard. With no
selection options everything is validated: every SHACL file against every
data repository in dashboard-config.json.

Selection (each option is repeatable and takes comma-separated lists):
  --repository ID   Validate only this data repository (data_repositories[].id,
                    e.g. relicapgrid, realgrid10).
  --profile ID      Validate only the SHACL files of this ontology profile, as
                    the dashboard knows it (e.g. 61970-600-2-equipment) or by
                    alias (EQ, SSH, SV, TP, DL, GL, DY, OP, SC, EQBD, FH).
                    Files in the "shared constraints" bucket are only chosen by
                    --profile shared-constraints.
  --family ID       Narrow to one profile family (e.g. CGMES, NCP). Combined
                    with --profile, a profile must belong to a selected family.
  --dry-run         Print the (data repository, SHACL file) pairs that WOULD be
                    validated and exit 0: no GraphDB login, no credentials, no
                    requests, no writes, no retention, no dashboard build.
  -h, --help        Show this help.

Environment equivalents (used when the matching option is not given; empty =
no selection; a command-line option replaces the variable):
  VALIDATE_REPOSITORY   same as --repository
  VALIDATE_PROFILE      same as --profile
  VALIDATE_FAMILY       same as --family
  VALIDATE_DRY_RUN      1/true/yes = --dry-run

Other environment:
  GDBUSER, GDBPASS      GraphDB credentials (required unless --dry-run)
  SKIP_DASHBOARD_BUILD  1 = do not rebuild the dashboard at the end

An unknown repository, family or profile id, or a selection that matches no
SHACL file, stops the script (exit 2) before any login, with the valid ids.
Files and repositories outside the selection keep their latest recorded run.

Examples:
  ./validate-all-and-write-to-gdb.sh --profile EQ --dry-run
  ./validate-all-and-write-to-gdb.sh --repository relicapgrid --profile EQ,SSH
  ./validate-all-and-write-to-gdb.sh --family NCP --repository realgrid10
  VALIDATE_PROFILE=EQ VALIDATE_REPOSITORY=relicapgrid ./validate-all-and-write-to-gdb.sh
EOF
}

# --- selection: environment first, command-line options replace it ---------
env_repository="${VALIDATE_REPOSITORY:-}"
env_profile="${VALIDATE_PROFILE:-}"
env_family="${VALIDATE_FAMILY:-}"
cli_repository=""
cli_profile=""
cli_family=""
dry_run=0
case "$(printf '%s' "${VALIDATE_DRY_RUN:-}" | tr '[:upper:]' '[:lower:]')" in
  1|true|yes|y|on) dry_run=1 ;;
esac

need_value() {
  if [[ $# -lt 2 || -z "${2:-}" ]]; then
    echo "ERROR: $1 needs a value (see --help)" >&2
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --dry-run) dry_run=1; shift ;;
    --repository|--profile|--family)
      need_value "$@"
      case "$1" in
        --repository) cli_repository="${cli_repository:+$cli_repository,}$2" ;;
        --profile) cli_profile="${cli_profile:+$cli_profile,}$2" ;;
        --family) cli_family="${cli_family:+$cli_family,}$2" ;;
      esac
      shift 2 ;;
    --repository=*|--profile=*|--family=*)
      need_value "${1%%=*}" "${1#*=}"
      case "$1" in
        --repository=*) cli_repository="${cli_repository:+$cli_repository,}${1#*=}" ;;
        --profile=*) cli_profile="${cli_profile:+$cli_profile,}${1#*=}" ;;
        --family=*) cli_family="${cli_family:+$cli_family,}${1#*=}" ;;
      esac
      shift ;;
    *)
      echo "ERROR: unknown option: $1" >&2
      echo >&2
      usage >&2
      exit 2 ;;
  esac
done

sel_repository="${cli_repository:-$env_repository}"
sel_profile="${cli_profile:-$env_profile}"
sel_family="${cli_family:-$env_family}"

repo_args=()
family_args=()
profile_args=()
[[ -z "$sel_repository" ]] || repo_args=(--repository "$sel_repository")
[[ -z "$sel_family" ]] || family_args=(--family "$sel_family")
[[ -z "$sel_profile" ]] || profile_args=(--profile "$sel_profile")

# Resolve the selection BEFORE anything touches GraphDB. Capturing the output
# in a variable (not eval "$(...)") keeps a failing resolver fatal under set -e.
if ! shell_exports="$(python3 "$SCRIPT_DIR/dashboard_config.py" --export-shell ${repo_args[@]+"${repo_args[@]}"})"; then
  echo "Selection failed; nothing was validated." >&2
  exit 2
fi
eval "$shell_exports"
: "${GDB_URL:?}" "${HISTORY_GRAPH:?}" "${DATA_REPO_IDS:?}" "${DATA_REPO_GRAPHDB_NAMES:?}"

if ! shacl_list="$(python3 "$SCRIPT_DIR/dashboard_config.py" --list-shacl \
    ${family_args[@]+"${family_args[@]}"} ${profile_args[@]+"${profile_args[@]}"})"; then
  echo "Selection failed; nothing was validated." >&2
  exit 2
fi

shacl_files=()
while IFS= read -r file; do
  [[ -n "$file" ]] || continue
  base=$(basename "$file")
  [[ "$base" == "validation-report.ttl" || "$base" == "relicap-val-report.ttl" ]] && continue
  shacl_files+=("$file")
done <<< "$shacl_list"
if [[ ${#shacl_files[@]} -eq 0 ]]; then
  echo "ERROR: the selection matches no SHACL file; nothing was validated." >&2
  exit 2
fi

IFS=' ' read -r -a repo_ids <<< "$DATA_REPO_IDS"
IFS=' ' read -r -a repo_names <<< "$DATA_REPO_GRAPHDB_NAMES"

# A family/profile selection is a partial run (some SHACL files are not
# re-validated); a repository selection alone still validates every file but
# leaves the other data repositories untouched.
file_selection=0
[[ -z "$sel_family" && -z "$sel_profile" ]] || file_selection=1
partial=0
[[ $file_selection -eq 1 || -n "$sel_repository" ]] && partial=1

all_file_count=${#shacl_files[@]}
if [[ $file_selection -eq 1 ]]; then
  all_file_count=$(python3 "$SCRIPT_DIR/dashboard_config.py" --list-shacl | grep -c . || true)
fi
repo_list="${DATA_REPO_IDS//\'/}"
repo_list="${repo_list// /, }"
selection_text="data repositories: ${repo_list}; families: ${sel_family:-all}; profiles: ${sel_profile:-all}; SHACL files: ${#shacl_files[@]} of ${all_file_count}"
if [[ $partial -eq 1 ]]; then
  selection_text="PARTIAL RUN -- $selection_text"
else
  selection_text="FULL RUN -- $selection_text"
fi

if [[ $dry_run -eq 1 ]]; then
  echo "DRY RUN: no GraphDB login, no validation requests, no writes, no retention, no dashboard build."
  echo "GraphDB: $GDB_URL"
  echo "History graph: $HISTORY_GRAPH"
  echo "Selection: $selection_text"
  echo "Would validate ${#shacl_files[@]} SHACL file(s) x ${#repo_ids[@]} data repositor$([[ ${#repo_ids[@]} -eq 1 ]] && echo y || echo ies) = $(( ${#shacl_files[@]} * ${#repo_ids[@]} )) POST(s):"
  for idx in "${!repo_ids[@]}"; do
    for file in "${shacl_files[@]}"; do
      echo "  [${repo_ids[$idx]}] $(basename "$file")"
    done
  done
  exit 0
fi

echo "GraphDB: $GDB_URL"
echo "History graph: $HISTORY_GRAPH"
echo "Data repositories: $DATA_REPO_IDS"
echo "Selection: $selection_text"

# GDBUSER/GDBPASS must be exported in the environment before running this script.
: "${GDBUSER:?GDBUSER env var must be set}"
: "${GDBPASS:?GDBPASS env var must be set}"

LOG="$SCRIPT_DIR/batch-gdb.log"
: > "$LOG"
echo "Selection: $selection_text" >> "$LOG"

GDB_AUTH_URL="${GDB_URL}rest/login/${GDBUSER}"
tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' EXIT
login_headers="$tmp_dir/login.headers"
login_body="$tmp_dir/login.body"
login_code=$(curl -sS -D "$login_headers" -o "$login_body" -X POST \
  -H "X-GraphDB-Password: $GDBPASS" \
  -w "%{http_code}" \
  "$GDB_AUTH_URL" || true)
auth_header=$(grep -i "^authorization:" "$login_headers" || true)
auth_header=${auth_header%$'\r'}
if [[ -z "$auth_header" ]]; then
  echo "GraphDB login failed: HTTP ${login_code:-curl error} from $GDB_AUTH_URL" | tee -a "$LOG"
  if [[ -s "$login_body" ]]; then
    cat "$login_body" | tee -a "$LOG"
    echo | tee -a "$LOG"
  fi
  echo "Export GDBUSER and GDBPASS for an account that can log in to this GraphDB, then re-run." | tee -a "$LOG"
  exit 1
fi
# GraphDB returns the scheme with the token (Authorization: GDB <jwt>).
# Send that value back unchanged.
token=${auth_header#*: }
token=${token#"${token%%[![:space:]]*}"}
AUTH_HEADER="Authorization: $token"

total_done_count=0
total_fail_count=0

for idx in "${!repo_ids[@]}"; do
  data_repo_id="${repo_ids[$idx]}"
  data_repo_name="${repo_names[$idx]}"

  echo "" | tee -a "$LOG"
  echo "======================================================================" | tee -a "$LOG"
  echo "[$(date -Iseconds)] VALIDATING DATA REPOSITORY: $data_repo_id ($data_repo_name)" | tee -a "$LOG"
  echo "======================================================================" | tee -a "$LOG"

  VALIDATE_ENDPOINT="${GDB_URL}rest/repositories/${data_repo_name}/validate/file"
  done_count=0
  fail_count=0
  validated_names=()

  for file in "${shacl_files[@]}"; do
    base=$(basename "$file")
    name="${base%.ttl}"
    tmp_report="$tmp_dir/$name-$data_repo_id.ttl"
    validated_names+=("$base")

    echo "[$(date -Iseconds)] [$data_repo_id] START $name" | tee -a "$LOG"
    start=$(python3 -c 'import time; print(time.perf_counter())')
    http_code=$(curl -s -X POST --header 'Accept: text/turtle' -H "$AUTH_HEADER" \
      "$VALIDATE_ENDPOINT" \
      -F "file=@$file;type=text/turtle" \
      -o "$tmp_report" \
      -w "%{http_code}")
    end=$(python3 -c 'import time; print(time.perf_counter())')
    duration=$(python3 -c "print(f'{$end - $start:.3f}')")
    finished_at="$(date -Iseconds)"

    set +e
    py_out=$(python3 "$SCRIPT_DIR/write-validation-run-to-gdb.py" \
      --shacl-file "$file" \
      --report "$tmp_report" \
      --data-repository-id "$data_repo_id" \
      --repository-validated "$data_repo_name" \
      --graphdb-repository "$data_repo_name" \
      --http-status "$http_code" \
      --duration-seconds "$duration" \
      --finished-at "$finished_at" \
      --gdb-url "$GDB_URL" \
      --graph "$HISTORY_GRAPH" \
      --auth-header "$AUTH_HEADER" 2>&1)
    py_status=$?
    set -e
    echo "$py_out" >> "$LOG"
    rm -f "$tmp_report"

    if [[ "$http_code" == "200" && $py_status -eq 0 ]]; then
      echo "[$(date -Iseconds)] [$data_repo_id] DONE $name (${duration}s) -> $data_repo_name" | tee -a "$LOG"
      ((done_count++)) || true
    else
      echo "[$(date -Iseconds)] [$data_repo_id] FAIL $name (HTTP $http_code, ${duration}s)" | tee -a "$LOG"
      ((fail_count++)) || true
    fi
  done

  echo "[$(date -Iseconds)] [$data_repo_id] COMPLETE: $done_count succeeded, $fail_count failed" | tee -a "$LOG"
  total_done_count=$((total_done_count + done_count))
  total_fail_count=$((total_fail_count + fail_count))

  # The writer already prunes each file right after appending its run. This
  # pass re-establishes the window: over the whole graph after a full run, but
  # only over the files validated here after a profile/family run, so files
  # outside the selection are not touched at all.
  if [[ $file_selection -eq 1 ]]; then
    echo "[$(date -Iseconds)] Applying retention window to $data_repo_name (${#validated_names[@]} validated file(s) only)" | tee -a "$LOG"
    file_args=()
    for validated in "${validated_names[@]}"; do
      file_args+=(--file "$validated")
    done
    python3 "$SCRIPT_DIR/gdb_history.py" \
      --graphdb-repository "$data_repo_name" \
      "${file_args[@]}" \
      --auth-header "$AUTH_HEADER" 2>>"$LOG" | tee -a "$LOG"
  else
    echo "[$(date -Iseconds)] Applying retention window to $data_repo_name" | tee -a "$LOG"
    python3 "$SCRIPT_DIR/gdb_history.py" \
      --graphdb-repository "$data_repo_name" \
      --auth-header "$AUTH_HEADER" 2>>"$LOG" | tee -a "$LOG"
  fi
done

echo "[$(date -Iseconds)] BATCH COMPLETE: $total_done_count succeeded, $total_fail_count failed" | tee -a "$LOG"
echo "[$(date -Iseconds)] Selection: $selection_text" | tee -a "$LOG"
if [[ $partial -eq 1 ]]; then
  echo "[$(date -Iseconds)] Partial run: SHACL files and data repositories outside the selection keep their latest recorded run." | tee -a "$LOG"
fi
echo "[$(date -Iseconds)] History written under named graph <$HISTORY_GRAPH> in each selected data repository" | tee -a "$LOG"

# The dashboard is rebuilt from the graph, never from files, so this is the
# only generation step: it rewrites index.html and dashboard/ in place.
# SKIP_DASHBOARD_BUILD=1 leaves that to .github/workflows/dashboard.yml, which
# the validation workflow starts after a successful batch.
if [[ "${SKIP_DASHBOARD_BUILD:-}" == "1" ]]; then
  echo "[$(date -Iseconds)] Skipping dashboard build (SKIP_DASHBOARD_BUILD=1)" | tee -a "$LOG"
else
  echo "[$(date -Iseconds)] GENERATING DASHBOARD FROM GRAPHDB" | tee -a "$LOG"
  python3 "$SCRIPT_DIR/build_dashboard_gdb.py" 2>>"$LOG" | tee -a "$LOG"
fi
