#!/usr/bin/env python3
"""Configuration and source indexing for the static SHACL cube."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "dashboard-config.json"
# Older checkouts keep both families in one tree. Each family still uses the
# same relative directories as entsoe/CGMES-AP and entsoe/NC-AP (CGMES/SHACL,
# NCP/SHACL), so that tree can stand in when the dedicated clone is absent.
LEGACY_CHECKOUT = (ROOT / "../application-profiles-library").resolve()

RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
DCT = "http://purl.org/dc/terms/"
PROF = "http://www.w3.org/ns/dx/prof/"
PROF_ROLE = "http://www.w3.org/ns/dx/prof/role/"


def slug(value: str, fallback: str = "item") -> str:
    text = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return (text or fallback)[:120]


def artifact_name(value: str) -> str:
    return Path(unquote(urlparse(value).path)).name


def github_blob(repo: dict, subpath: str, line: int | None = None) -> str:
    base = (
        f"https://github.com/{repo['github_repository']}/blob/"
        f"{repo.get('github_ref') or 'main'}/{subpath}"
    )
    return f"{base}#L{line}" if line else base


def github_tree(repo: dict) -> str:
    return (
        f"https://github.com/{repo['github_repository']}/tree/"
        f"{repo.get('github_ref') or 'main'}"
    )


DESCRIPTION_SOURCE_TYPES = ("github_page", "github_readme", "none")
DEFAULT_LANDING_TEMPLATE = "index.template.html"
# Data-repository cards shown on the landing page before a "See more…" card
# links to the page with all of them.
DEFAULT_REPOSITORY_CARDS_LIMIT = 2
DEFAULT_ALLOWED_HOSTS = ("github.com", "raw.githubusercontent.com")
SUMMARY_MAX = 300
DESCRIPTION_MAX = 1200


def _text(raw: dict, key: str, path: str, limit: int = 200) -> str:
    value = raw.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"dashboard-config.json {path}.{key} must be a string")
    value = value.strip()
    if len(value) > limit:
        raise ValueError(f"dashboard-config.json {path}.{key} is longer than {limit} characters")
    return value


def _http_url(value: str, path: str, schemes: tuple = ("http", "https")) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in schemes or not parsed.netloc:
        raise ValueError(
            f"dashboard-config.json {path} must be an {'/'.join(schemes)} URL, got {value!r}"
        )
    return value


def _string_list(raw: dict, key: str, path: str) -> list[str]:
    value = raw.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"dashboard-config.json {path}.{key} must be a list of strings")
    return [item.strip() for item in value if item.strip()]


def _links(raw: dict, path: str) -> list[dict]:
    value = raw.get("links")
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"dashboard-config.json {path}.links must be a list")
    links = []
    for position, item in enumerate(value):
        where = f"{path}.links[{position}]"
        if not isinstance(item, dict):
            raise ValueError(f"dashboard-config.json {where} must be an object")
        label = _text(item, "label", where, 80)
        url = _text(item, "url", where, 500)
        if not label or not url:
            raise ValueError(f"dashboard-config.json {where} needs both label and url")
        links.append({"label": label, "url": _http_url(url, f"{where}.url")})
    return links


def _access_fields(raw: dict, path: str) -> dict:
    """``public_access`` (GraphDB needs no login) and the optional ``graphdb_page`` override."""
    public = raw.get("public_access", False)
    if not isinstance(public, bool):
        raise ValueError(f"dashboard-config.json {path}.public_access must be true or false")
    page = _text(raw, "graphdb_page", path, 500)
    return {
        "public_access": public,
        "graphdb_page": _http_url(page, f"{path}.graphdb_page") if page else "",
    }


def _card_fields(raw: dict, path: str) -> dict:
    """The optional, hand-edited landing-card fields shared by both card kinds."""
    order = raw.get("order", 1000)
    if isinstance(order, bool) or not isinstance(order, int):
        raise ValueError(f"dashboard-config.json {path}.order must be an integer")
    hidden = raw.get("hidden", False)
    if not isinstance(hidden, bool):
        raise ValueError(f"dashboard-config.json {path}.hidden must be true or false")
    return {
        "order": order,
        "hidden": hidden,
        "summary": _text(raw, "summary", path, SUMMARY_MAX),
        "description": _text(raw, "description", path, DESCRIPTION_MAX),
        "tags": _string_list(raw, "tags", path),
        "version": _text(raw, "version", path, 60),
        "links": _links(raw, path),
    }


def family_dir(family: dict) -> str:
    """Top-level folder of a family in its shapes repository (``CGMES``, ``NCP``)."""
    for directory in family.get("shacl_dirs") or []:
        head = str(directory).strip("/").split("/", 1)[0]
        if head:
            return head
    return ""


def family_card_settings(family: dict, path: str = "families[]") -> dict:
    """Landing-card fields of one family, defaults filled in and types checked."""
    card = _card_fields(family, path)
    card["release"] = _text(family, "release", path, 60)
    source = family.get("description_source")
    if source is None:
        source = {}
    if not isinstance(source, dict):
        raise ValueError(f"dashboard-config.json {path}.description_source must be an object")
    kind = str(source.get("type") or "github_page")
    if kind not in DESCRIPTION_SOURCE_TYPES:
        raise ValueError(
            f"dashboard-config.json {path}.description_source.type must be one of "
            f"{', '.join(DESCRIPTION_SOURCE_TYPES)}, got {kind!r}"
        )
    url = _text(source, "url", f"{path}.description_source", 500)
    if url:
        _http_url(url, f"{path}.description_source.url", ("https",))
    card["description_source"] = {"type": kind, "url": url}
    return card


def landing_settings(config: dict | None = None) -> dict:
    """Settings of the hand-edited landing page and its description fetching."""
    config = config if config is not None else load_config()
    raw = config.get("landing")
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("dashboard-config.json landing must be an object")
    for key in ("enabled", "fetch_descriptions", "fail_on_fetch_error"):
        if key in raw and not isinstance(raw[key], bool):
            raise ValueError(f"dashboard-config.json landing.{key} must be true or false")
    timeout = raw.get("fetch_timeout_seconds", 10)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError("dashboard-config.json landing.fetch_timeout_seconds must be a positive number")
    limit = raw.get("repository_cards_limit", DEFAULT_REPOSITORY_CARDS_LIMIT)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise ValueError(
            "dashboard-config.json landing.repository_cards_limit must be an integer >= 0 "
            "(0 shows every card on the landing page)"
        )
    hosts = raw.get("allowed_hosts")
    hosts = list(DEFAULT_ALLOWED_HOSTS) if hosts is None else _string_list(raw, "allowed_hosts", "landing")
    return {
        "enabled": raw.get("enabled", True),
        "template": _text(raw, "template", "landing", 200) or DEFAULT_LANDING_TEMPLATE,
        "repository_cards_limit": limit,
        "fetch_descriptions": raw.get("fetch_descriptions", True),
        "fetch_timeout_seconds": float(timeout),
        "cache_dir": _text(raw, "cache_dir", "landing", 200) or ".cache/pages",
        "fail_on_fetch_error": raw.get("fail_on_fetch_error", False),
        "allowed_hosts": [host.lower() for host in hosts],
    }


def load_config(path: Path | None = None) -> dict:
    """Read and validate the configuration.

    ``path`` defaults to ``$DASHBOARD_CONFIG`` (used by the offline tests to
    point the scripts at a throw-away config) and then to ``dashboard-config.json``.
    """
    if path is None:
        path = Path(os.environ.get("DASHBOARD_CONFIG") or CONFIG_PATH)
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    repositories = raw.get("repositories")
    if not isinstance(repositories, list) or not repositories:
        raise ValueError("dashboard-config.json must contain a non-empty repositories list")
    seen_repos: set[str] = set()
    for repo in repositories:
        repo_id = str(repo.get("id") or "")
        if not repo_id or repo_id in seen_repos:
            raise ValueError(f"Repository id is missing or duplicated: {repo_id!r}")
        seen_repos.add(repo_id)
        shacl_dirs = [
            directory
            for family in repo.get("families") or []
            for directory in (family.get("shacl_dirs") or [])
        ]
        repo["checkout_path"] = resolve_checkout(str(repo["checkout"]), shacl_dirs)
        seen_families: set[str] = set()
        for family in repo.get("families") or []:
            family_id = str(family.get("id") or "")
            if not family_id or family_id in seen_families:
                raise ValueError(
                    f"Family id is missing or duplicated in {repo_id}: {family_id!r}"
                )
            seen_families.add(family_id)
            family_card_settings(family, f"repositories[{repo_id}].families[{family_id}]")
    landing_settings(raw)
    # Prefer data_repositories[]; migrate legacy single ``data`` object.
    if "data" in raw and "data_repositories" not in raw:
        print(
            "Warning: 'data' object is deprecated. Use 'data_repositories' array instead.",
            file=sys.stderr,
        )
        raw["data_repositories"] = [
            {"id": "default", "title": "Instance Data", **raw["data"]}
        ]
    data_repositories = raw.get("data_repositories")
    if not isinstance(data_repositories, list) or not data_repositories:
        raise ValueError(
            "dashboard-config.json must contain a non-empty data_repositories list"
        )
    seen_data: set[str] = set()
    for data_repo in data_repositories:
        data_repo_id = str(data_repo.get("id") or "")
        if not data_repo_id or data_repo_id in seen_data:
            raise ValueError(
                f"Data repository id is missing or duplicated: {data_repo_id!r}"
            )
        seen_data.add(data_repo_id)
        _card_fields(data_repo, f"data_repositories[{data_repo_id}]")
        _access_fields(data_repo, f"data_repositories[{data_repo_id}]")
        _field(
            data_repo,
            "graphdb_repository",
            f"data_repositories[{data_repo_id}].graphdb_repository",
        )

    _section(raw, "validation_history")
    _field(raw["validation_history"], "base_url", "validation_history.base_url")
    _field(raw["validation_history"], "graph", "validation_history.graph")
    # validation_history.repository is optional: reports live in each data
    # repository under the shared named-graph IRI.
    return raw


def _has_shacl(path: Path, shacl_dirs: list[str]) -> bool:
    for directory in shacl_dirs:
        if any((path / directory).glob("*.ttl")):
            return True
    return False


def resolve_checkout(checkout: str, shacl_dirs: list[str] | None = None) -> Path:
    """Directory that contains this repository's ``CGMES/`` or ``NCP/`` tree.

    ``checkout`` is relative to this repository, for example ``../CGMES-AP``.
    A combined ``application-profiles-library`` checkout is used only when the
    configured directory is absent and that older tree actually contains SHACL
    files. An empty checkout — ``entsoe/application-profiles-library`` without
    its ``CGMES`` and ``NCP`` submodules — is not a substitute.
    """
    dirs = shacl_dirs or ["CGMES/SHACL", "NCP/SHACL"]
    path = (ROOT / checkout).resolve()
    if _has_shacl(path, dirs):
        return path
    if path.is_dir():
        return path
    if _has_shacl(LEGACY_CHECKOUT, dirs):
        return LEGACY_CHECKOUT
    return path


def _section(raw: dict, name: str) -> dict:
    section = raw.get(name)
    if not isinstance(section, dict) or not section:
        raise ValueError(f"dashboard-config.json must contain a non-empty {name} object")
    return section


def _field(section: dict, key: str, path: str) -> str:
    value = str(section.get(key) or "").strip()
    if not value:
        raise ValueError(f"dashboard-config.json missing {path}")
    return value


def history_settings(config: dict | None = None) -> dict:
    """Shared validation-history settings from dashboard-config.json.

    ``GDB_BASE_URL`` and ``GDB_HISTORY_GRAPH`` override the matching JSON
    fields. Each data repository stores reports under the same named-graph
    IRI; ``validation_history.repository`` is optional (legacy single-repo).
    """
    config = config if config is not None else load_config()
    raw = _section(config, "validation_history")
    base_url = os.environ.get("GDB_BASE_URL") or _field(
        raw, "base_url", "validation_history.base_url"
    )
    graph = os.environ.get("GDB_HISTORY_GRAPH") or _field(
        raw, "graph", "validation_history.graph"
    )
    if not str(base_url).endswith("/"):
        base_url = f"{base_url}/"
    repository = (
        os.environ.get("GDB_HISTORY_REPOSITORY")
        or str(raw.get("repository") or "").strip()
    )
    result = {
        "base_url": base_url,
        "graph": graph,
        "index": str(raw.get("index") or "").strip() or "index.html",
        "dashboard_dir": str(raw.get("dashboard_dir") or "").strip() or "dashboard",
        "keep_timings": int(raw.get("keep_timings") or 2),
        "keep_results": int(raw.get("keep_results") or 1),
    }
    if repository:
        result["repository"] = repository
        result["sparql"] = str(raw.get("sparql") or "").strip() or (
            f"{base_url.rstrip('/')}/repositories/{repository}"
        )
    return result


def data_repositories_settings(config: dict | None = None) -> list[dict]:
    """Instance-data GraphDB targets from ``data_repositories``."""
    config = config if config is not None else load_config()
    data_repositories = config.get("data_repositories")
    if not isinstance(data_repositories, list):
        raise ValueError("dashboard-config.json must contain a data_repositories list")
    base = history_settings(config)["base_url"].rstrip("/")
    result = []
    for raw in data_repositories:
        repo_id = str(raw.get("id") or "")
        repository = _field(
            raw, "graphdb_repository", f"data_repositories[{repo_id}].graphdb_repository"
        )
        access = _access_fields(raw, f"data_repositories[{repo_id}]")
        # GraphDB Workbench's page for one repository (its description and settings).
        access["graphdb_page"] = access["graphdb_page"] or (
            f"{base}/repository/edit/{quote(repository, safe='')}"
        )
        result.append({
            "id": repo_id,
            "title": str(raw.get("title") or "").strip() or repo_id,
            "graphdb_repository": repository,
            "graphdb_resource": str(raw.get("graphdb_resource") or "").strip()
            or f"{base}/resource",
            "graphdb_sparql": str(raw.get("graphdb_sparql") or "").strip()
            or f"{base}/repositories/{repository}",
            "instance_github_repository": str(
                raw.get("instance_github_repository") or ""
            ).strip(),
            "instance_github_ref": str(raw.get("instance_github_ref") or "").strip(),
            **_card_fields(raw, f"data_repositories[{repo_id}]"),
            **access,
            "license": _text(raw, "license", f"data_repositories[{repo_id}]", 60),
        })
    return result


def data_settings(config: dict | None = None) -> dict:
    """First data repository settings (backward-compatible single-repo helper)."""
    repos = data_repositories_settings(config)
    if not repos:
        raise ValueError("No data repositories configured")
    return repos[0]


class SelectionError(ValueError):
    """A ``--repository`` / ``--family`` / ``--profile`` selection that cannot be honoured."""


# Short names for the CGMES profiles, so ``--profile EQ`` works next to the
# dashboard's own ids (``61970-600-2-equipment``). They are only a fallback
# after an exact id match; a family can add its own in
# ``profile_aliases`` (alias -> profile id) in dashboard-config.json.
PROFILE_ALIASES = {
    "eq": "equipment",
    "eqbd": "equipmentboundary",
    "ssh": "steadystatehypothesis",
    "sv": "statevariables",
    "tp": "topology",
    "dl": "diagramlayout",
    "gl": "geographicallocation",
    "dy": "dynamics",
    "op": "operation",
    "sc": "shortcircuit",
    "fh": "header",
}


def split_ids(values) -> list[str]:
    """Flatten repeated and comma/space-separated option values, order kept, no duplicates."""
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    out: list[str] = []
    for value in values:
        for item in re.split(r"[,\s]+", str(value)):
            if item and item not in out:
                out.append(item)
    return out


def select_data_repositories(config: dict | None = None, ids=()) -> list[dict]:
    """Data repositories to validate, in configuration order.

    ``ids`` empty selects every ``data_repositories[]`` entry. An id is matched
    exactly first and case-insensitively second; an unknown id raises
    :class:`SelectionError` that lists the valid ones.
    """
    repos = data_repositories_settings(config)
    wanted = split_ids(ids)
    if not wanted:
        return repos
    chosen: set[str] = set()
    for item in wanted:
        exact = [repo["id"] for repo in repos if repo["id"] == item]
        folded = [repo["id"] for repo in repos if repo["id"].lower() == item.lower()]
        if not (exact or folded):
            valid = ", ".join(repo["id"] for repo in repos)
            raise SelectionError(
                f"unknown data repository {item!r}; valid --repository ids: {valid}"
            )
        chosen.update(exact or folded)
    return [repo for repo in repos if repo["id"] in chosen]


def _family_aliases(family: dict) -> dict:
    raw = family.get("profile_aliases") or {}
    if not isinstance(raw, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in raw.items()
    ):
        raise ValueError(
            f"dashboard-config.json families[{family.get('id')}].profile_aliases "
            "must map alias strings to profile ids"
        )
    return {slug(key): slug(value) for key, value in raw.items()}


def _profile_index(catalog: dict) -> dict[tuple, dict]:
    """``(family id, profile id) -> {name, aliases, files}`` over the catalog's sources."""
    index: dict[tuple, dict] = {}
    for repo in catalog["repositories"]:
        for family in repo.get("families_index") or []:
            aliases = _family_aliases(family)
            for source in family.get("sources") or []:
                key = (family["id"], source["profile_id"])
                entry = index.setdefault(
                    key, {"name": source["profile_name"], "aliases": set(), "files": 0}
                )
                entry["files"] += 1
                short = source["profile_id"].rsplit("-", 1)[-1]
                entry["aliases"].update(
                    alias.upper()
                    for alias, target in {**PROFILE_ALIASES, **aliases}.items()
                    if target in (source["profile_id"], short)
                )
    return index


def _profile_matches(token: str, index: dict[tuple, dict], catalog: dict) -> set[tuple]:
    """``(family, profile)`` keys a ``--profile`` token names: exact id, then alias/short name."""
    wanted = slug(token)
    exact = {key for key in index if key[1] == wanted}
    if exact:
        return exact
    targets = {wanted}
    for repo in catalog["repositories"]:
        for family in repo.get("families_index") or []:
            targets.add(_family_aliases(family).get(wanted, ""))
    if wanted in PROFILE_ALIASES:
        targets.add(PROFILE_ALIASES[wanted])
    targets.discard("")
    return {
        key for key in index
        if any(key[1] == target or key[1].endswith("-" + target) for target in targets)
    }


def _valid_profiles_text(index: dict[tuple, dict]) -> str:
    by_family: dict[str, list[str]] = defaultdict(list)
    for (family_id, profile_id), entry in sorted(index.items()):
        label = profile_id
        if entry["aliases"]:
            label += f" ({'/'.join(sorted(entry['aliases']))})"
        by_family[family_id].append(label)
    return "; ".join(f"{fam}: {', '.join(items)}" for fam, items in by_family.items())


def select_sources(
    config: dict | None = None, families=(), profiles=(), catalog: dict | None = None
) -> list[dict]:
    """SHACL sources chosen by ``families`` and ``profiles`` (both empty = every file).

    Values inside one option are alternatives; the two options narrow each
    other (a profile must belong to a selected family). A profile selects only
    the files the catalog maps to it -- files in the ``shared-constraints``
    bucket (no single ontology, or shared by several profiles) are chosen by
    ``--profile shared-constraints``, never as a side effect of another profile.
    Each file is returned once, in the catalog's order (sorted by source id).
    Unknown ids and a selection that matches no file raise :class:`SelectionError`.
    """
    catalog = catalog if catalog is not None else build_catalog(config)
    sources = sorted(catalog["sources"].values(), key=lambda item: item["id"])
    index = _profile_index(catalog)
    family_ids = sorted({source["family_id"] for source in sources})
    wanted_families = split_ids(families)
    wanted_profiles = split_ids(profiles)

    chosen_families: set[str] = set()
    for item in wanted_families:
        hits = [fid for fid in family_ids if fid == item] or [
            fid for fid in family_ids if fid.lower() == item.lower()
        ]
        if not hits:
            raise SelectionError(
                f"unknown family {item!r}; valid --family ids: {', '.join(family_ids)}"
            )
        chosen_families.update(hits)

    chosen_profiles: set[tuple] = set()
    for item in wanted_profiles:
        hits = _profile_matches(item, index, catalog)
        if not hits:
            raise SelectionError(
                f"unknown profile {item!r}; valid --profile ids -- "
                f"{_valid_profiles_text(index)}"
            )
        chosen_profiles.update(hits)

    selected: list[dict] = []
    seen_paths: set[str] = set()
    for source in sources:
        if wanted_families and source["family_id"] not in chosen_families:
            continue
        if wanted_profiles and (source["family_id"], source["profile_id"]) not in chosen_profiles:
            continue
        path_key = str(source["shacl_path"])
        if path_key in seen_paths:
            continue
        seen_paths.add(path_key)
        selected.append(source)
    if (wanted_families or wanted_profiles) and not selected:
        parts = []
        if wanted_families:
            parts.append(f"family {', '.join(wanted_families)}")
        if wanted_profiles:
            parts.append(f"profile {', '.join(wanted_profiles)}")
        raise SelectionError(
            f"selection ({'; '.join(parts)}) matches no SHACL file -- "
            "the profile is not part of the selected family"
        )
    return selected


def list_shacl(config: dict | None = None, families=(), profiles=()) -> list[Path]:
    """Paths of the SHACL files to validate (catalog order); see :func:`select_sources`."""
    return [source["shacl_path"] for source in select_sources(config, families, profiles)]


def list_profiles(config: dict | None = None) -> list[dict]:
    """One record per ontology profile: family, id, name, aliases, SHACL file count."""
    index = _profile_index(build_catalog(config))
    return [
        {
            "family": family_id,
            "id": profile_id,
            "name": entry["name"],
            "aliases": sorted(entry["aliases"]),
            "files": entry["files"],
        }
        for (family_id, profile_id), entry in sorted(index.items())
    ]


def export_shell(config: dict | None = None, repositories=()) -> None:
    """Print ``KEY=value`` lines for ``eval`` in the batch script.

    ``repositories`` narrows ``DATA_REPO_*`` to the selected data repositories
    (see :func:`select_data_repositories`); empty keeps every one.
    """
    history = history_settings(config)
    data_repos = select_data_repositories(config, repositories)
    values = {
        "GDB_URL": history["base_url"],
        "HISTORY_GRAPH": history["graph"],
        "DATA_REPO_IDS": " ".join(shlex.quote(repo["id"]) for repo in data_repos),
        "DATA_REPO_TITLES": " ".join(shlex.quote(repo["title"]) for repo in data_repos),
        "DATA_REPO_GRAPHDB_NAMES": " ".join(
            shlex.quote(repo["graphdb_repository"]) for repo in data_repos
        ),
    }
    # Backward-compatible single-repo exports used by older helpers.
    if data_repos:
        values["VALIDATE_REPO"] = data_repos[0]["graphdb_repository"]
    if history.get("repository"):
        values["HISTORY_REPO"] = history["repository"]
    for key, value in values.items():
        print(f"{key}={shlex.quote(value)}")


def _prof_record(path: Path) -> dict | None:
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return None
    profile_desc = None
    for desc in root.findall(f".//{{{RDF}}}Description"):
        types = {
            node.get(f"{{{RDF}}}resource", "")
            for node in desc.findall(f"{{{RDF}}}type")
        }
        if f"{PROF}Profile" in types:
            profile_desc = desc
            break
    title = ""
    if profile_desc is not None:
        title = (profile_desc.findtext(f"{{{DCT}}}title") or "").strip()

    vocabularies: list[str] = []
    shapes: list[str] = []
    for desc in root.findall(f".//{{{RDF}}}Description"):
        roles = {
            node.get(f"{{{RDF}}}resource", "")
            for node in desc.findall(f"{{{PROF}}}hasRole")
        }
        artifacts = [
            artifact_name(node.get(f"{{{RDF}}}resource", ""))
            for node in desc.findall(f"{{{PROF}}}hasArtifact")
        ]
        artifacts = [name for name in artifacts if name]
        if f"{PROF_ROLE}vocabulary" in roles:
            vocabularies.extend(name for name in artifacts if name.lower().endswith((".rdf", ".xml")))
        if roles & {f"{PROF_ROLE}constraints", f"{PROF_ROLE}validation"}:
            shapes.extend(name for name in artifacts if name.lower().endswith(".ttl"))
    if not vocabularies and not shapes:
        return None
    ontology = vocabularies[0] if vocabularies else ""
    profile_id = (
        re.sub(r"-AP-Voc-RDFS.*$", "", ontology, flags=re.I)
        if ontology
        else re.sub(r"(?:-AP-RDFS2020|-PROF)$", "", path.stem, flags=re.I)
    )
    return {
        "id": slug(profile_id),
        "name": title or profile_id.replace("_", " "),
        "key": profile_id,
        "ontology_file": ontology,
        "shape_files": sorted(set(shapes)),
        "prof_file": path.name,
    }


def _locate_file(repo: dict, dirs: list[str], filename: str) -> tuple[Path | None, str]:
    for subdir in dirs:
        candidate = repo["checkout_path"] / subdir / filename
        if candidate.is_file():
            return candidate, candidate.relative_to(repo["checkout_path"]).as_posix()
    return None, ""


def _profile_base(shape_file: str) -> str:
    return re.split(r"[-_]AP-Con", Path(shape_file).stem, maxsplit=1, flags=re.I)[0]


def build_catalog(config: dict | None = None) -> dict:
    """Return repository-aware SHACL files and PROF-derived profile mappings."""
    config = config or load_config()
    catalog = {"config": config, "repositories": [], "sources": {}, "by_filename": defaultdict(list)}
    for repo in config["repositories"]:
        repo_out = {**repo, "families_index": []}
        for family in repo.get("families") or []:
            prof_records: list[dict] = []
            for prof_dir in family.get("prof_dirs") or []:
                for path in sorted((repo["checkout_path"] / prof_dir).glob("*.rdf")):
                    record = _prof_record(path)
                    if record:
                        record["prof_subpath"] = path.relative_to(repo["checkout_path"]).as_posix()
                        ontology_path, ontology_subpath = _locate_file(
                            repo, family.get("rdfs_dirs") or [], record["ontology_file"]
                        )
                        record["ontology_path"] = ontology_path
                        record["ontology_subpath"] = ontology_subpath
                        prof_records.append(record)

            artifact_profiles: dict[str, list[dict]] = defaultdict(list)
            for profile in prof_records:
                for filename in profile["shape_files"]:
                    artifact_profiles[filename].append(profile)

            discovered: dict[str, tuple[Path, str]] = {}
            for shacl_dir in family.get("shacl_dirs") or []:
                for path in sorted((repo["checkout_path"] / shacl_dir).glob("*.ttl")):
                    discovered.setdefault(
                        path.name, (path, path.relative_to(repo["checkout_path"]).as_posix())
                    )

            overrides = family.get("profile_overrides") or {}
            profiles_by_id = {p["id"]: p for p in prof_records}
            family_sources: list[dict] = []
            shared_profile = {
                "id": "shared-constraints",
                "name": "Shared constraints (no single ontology)",
                "key": "shared-constraints",
                "ontology_file": "",
                "ontology_path": None,
                "ontology_subpath": "",
                "shape_files": [],
                "prof_file": "",
                "prof_subpath": "",
            }
            for filename, (path, subpath) in discovered.items():
                override = overrides.get(filename)
                candidates = artifact_profiles.get(filename, [])
                shape_base = _profile_base(filename).lower()
                exact = [
                    p for p in prof_records
                    if p["key"].lower().split("_")[-1] == shape_base.split("_")[-1]
                    or p["key"].lower() == shape_base
                ]
                if override:
                    profile = profiles_by_id.get(slug(str(override)))
                    if profile is None:
                        raise ValueError(
                            f"Unknown profile override {override!r} for {family['id']}/{filename}"
                        )
                elif len(exact) == 1:
                    profile = exact[0]
                elif len(candidates) == 1:
                    profile = candidates[0]
                elif len(candidates) > 1:
                    profile = shared_profile
                else:
                    heuristic = [
                        p for p in prof_records
                        if p["key"].lower().split("_")[-1] in shape_base
                    ]
                    profile = heuristic[0] if len(heuristic) == 1 else shared_profile
                source_id = f"{repo['id']}::{family['id']}::{filename}"
                source = {
                    "id": source_id,
                    "repository_id": repo["id"],
                    "repository_title": repo.get("title") or repo["id"],
                    "family_id": family["id"],
                    "family_title": family.get("title") or family["id"],
                    "profile_id": profile["id"],
                    "profile_name": profile["name"],
                    "ontology_file": profile.get("ontology_file") or "",
                    "ontology_subpath": profile.get("ontology_subpath") or "",
                    "shacl_file": filename,
                    "shacl_path": path,
                    "shacl_subpath": subpath,
                    "repo": repo,
                }
                catalog["sources"][source_id] = source
                catalog["by_filename"][filename].append(source)
                family_sources.append(source)
            family_out = {**family, "profiles": prof_records, "sources": family_sources}
            repo_out["families_index"].append(family_out)
        catalog["repositories"].append(repo_out)
    catalog["by_filename"] = dict(catalog["by_filename"])
    return catalog


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--export-shell",
        action="store_true",
        help="Print GraphDB settings as KEY=value for the batch script "
        "(DATA_REPO_* are narrowed by --repository)",
    )
    parser.add_argument(
        "--list-shacl",
        action="store_true",
        help="Print the absolute path of every configured SHACL file "
        "(narrowed by --family / --profile)",
    )
    parser.add_argument(
        "--list-profiles",
        action="store_true",
        help="Print every ontology profile (family, id, aliases, file count) that --profile accepts",
    )
    parser.add_argument(
        "--repository",
        action="append",
        default=[],
        metavar="ID",
        help="Data repository id (data_repositories[].id); repeatable or comma-separated",
    )
    parser.add_argument(
        "--family",
        action="append",
        default=[],
        metavar="ID",
        help="Profile family id (e.g. CGMES, NCP); repeatable or comma-separated",
    )
    parser.add_argument(
        "--profile",
        action="append",
        default=[],
        metavar="ID",
        help="Ontology profile id or alias (e.g. EQ); repeatable or comma-separated",
    )
    args = parser.parse_args(argv)
    try:
        if args.export_shell:
            export_shell(repositories=args.repository)
            return 0
        if args.list_shacl:
            for path in list_shacl(families=args.family, profiles=args.profile):
                print(path)
            return 0
        if args.list_profiles:
            for record in list_profiles():
                aliases = "/".join(record["aliases"]) or "-"
                print(
                    f"{record['family']}\t{record['id']}\t{aliases}\t"
                    f"{record['files']} file(s)\t{record['name']}"
                )
            return 0
        if args.repository:
            select_data_repositories(ids=args.repository)
    except SelectionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    built = build_catalog()
    print(
        f"{len(built['repositories'])} repositories, "
        f"{len(built['sources'])} SHACL source files"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
