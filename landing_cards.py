#!/usr/bin/env python3
"""HTML for the landing page: repository cards, family cards, the template.

A library for ``cube_dashboard.py``; it has no ``main()`` and is never run as a
pipeline step. It does not import ``cube_dashboard`` (which imports it), so the
helpers it needs arrive in a :class:`Ctx`. Standard library only.

Every dynamic string is escaped with ``ctx.esc``. Zero counts are left out of
the status rows, as they are in the tables. The cards are plain links: nothing
on them needs JavaScript.
"""
from __future__ import annotations

import re
from collections import namedtuple
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import dashboard_config as dc

# esc: str -> str; rel: (from_dir, target) -> href; icons: severity -> HTML;
# out_dir: directory of the page being written.
Ctx = namedtuple("Ctx", "esc rel icons out_dir")

MARKER = re.compile(r"<!--@([a-z-]+)-->")
REQUIRED_MARKERS = (
    "head",
    "repository-cards",
    "family-cards",
    "summary-tiles",
    "validation-table",
    "scripts",
)
# May be left out of the template (then the text is simply not shown), but if
# present must appear once like the others.
OPTIONAL_MARKERS = ("meta",)
KNOWN_MARKERS = REQUIRED_MARKERS + OPTIONAL_MARKERS
BODY_CLASSES = ("level-zero", "landing")


# ── template ────────────────────────────────────────────────────────────────

def check_template(text: str, name: str = "template") -> None:
    """Fail on a missing, duplicated, or unknown ``<!--@marker-->``."""
    found = MARKER.findall(text)
    unknown = sorted({marker for marker in found if marker not in KNOWN_MARKERS})
    if unknown:
        raise ValueError(
            f"{name}: unknown marker(s) {', '.join(f'<!--@{m}-->' for m in unknown)}; "
            f"known: {', '.join(KNOWN_MARKERS)}"
        )
    missing = [marker for marker in REQUIRED_MARKERS if marker not in found]
    if missing:
        raise ValueError(
            f"{name}: missing marker(s) {', '.join(f'<!--@{m}-->' for m in missing)}"
        )
    duplicated = sorted({marker for marker in found if found.count(marker) > 1})
    if duplicated:
        raise ValueError(
            f"{name}: marker(s) used more than once: "
            f"{', '.join(f'<!--@{m}-->' for m in duplicated)}"
        )
    if not re.search(r"<body\b[^>]*>", text, re.I):
        raise ValueError(f"{name}: no <body> tag")


def _with_body_classes(text: str) -> str:
    """Make sure ``<body>`` carries the classes the landing CSS is scoped to."""
    def patch(match: re.Match) -> str:
        attrs = match.group(1)
        existing = re.search(r'\sclass\s*=\s*"([^"]*)"', attrs)
        tokens = existing.group(1).split() if existing else []
        merged = " ".join(tokens + [c for c in BODY_CLASSES if c not in tokens])
        if existing:
            attrs = attrs[: existing.start()] + f' class="{merged}"' + attrs[existing.end():]
        else:
            attrs = f'{attrs} class="{merged}"'
        return f"<body{attrs}>"

    return re.sub(r"<body\b([^>]*)>", patch, text, count=1, flags=re.I)


def render_template(text: str, parts: dict[str, str], name: str = "template") -> str:
    check_template(text, name)
    return MARKER.sub(lambda match: parts[match.group(1)], _with_body_classes(text))


# ── shared pieces ───────────────────────────────────────────────────────────

def _parse_time(value: str):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None


def latest_finished(runs: dict) -> str:
    """Raw ``finished_at`` of the newest run in ``runs`` ('' when none has one)."""
    best_raw, best_key = "", None
    for run in runs.values():
        raw = str(run.get("finished_at") or "").strip()
        parsed = _parse_time(raw)
        if not raw:
            continue
        key = (1, parsed.timestamp()) if parsed and parsed.tzinfo else (0, raw)
        if best_key is None or key > best_key:
            best_raw, best_key = raw, key
    return best_raw


def _time_html(raw: str, ctx: Ctx) -> str:
    if not raw:
        return ""
    parsed = _parse_time(raw)
    shown = parsed.strftime("%Y-%m-%d %H:%M") if parsed else raw
    return f'<time datetime="{ctx.esc(raw)}" title="{ctx.esc(raw)}">{ctx.esc(shown)}</time>'


def _count(scope: dict, key: str) -> int:
    return int(scope.get(key) or 0)


def status_pills(scope: dict, ctx: Ctx, execution_href: str = "") -> str:
    """Errors / warnings / good / not validated (and execution errors); zero counts are omitted."""
    errors, warnings = _count(scope, "v_count"), _count(scope, "w_count")
    good, total = _count(scope, "g_count"), _count(scope, "t_count")
    not_validated = _count(scope, "nv_count")

    def pill(css: str, label: str, icon: str, value: int) -> str:
        return (
            f'<li class="lp-pill {css}">{ctx.icons[icon]}'
            f"<span>{label}</span> <strong>{value}</strong></li>"
        )

    # Two fixed columns: errors / good / execution errors on the left,
    # warnings / not validated on the right. Zero counts are omitted.
    left, right = [], []
    if errors:
        left.append(pill("violation", "Errors", "Violation", errors))
    if good:
        left.append(pill("good", "Good", "Good", good))
    if not total:
        left.append('<li class="lp-pill muted"><span>No shapes validated</span></li>')
    exec_errors = _count(scope, "execution_err")
    if exec_errors:
        value = f"<strong>{exec_errors}</strong>"
        if execution_href:
            value = f'<a href="{ctx.esc(execution_href)}">{value}</a>'
        left.append(f'<li class="lp-pill exec"><span>Execution errors</span> {value}</li>')
    if warnings:
        right.append(pill("warning", "Warnings", "Warning", warnings))
    if not_validated:
        right.append(pill("notvalidated", "Not validated", "NotValidated", not_validated))
    columns = "".join(
        f'<ul class="lp-status-col">{"".join(items)}</ul>' for items in (left, right)
    )
    return f'<div class="lp-status">{columns}</div>'


def _tags(tags: list[str], release: str, ctx: Ctx) -> str:
    items = [f'<li class="lp-badge">{ctx.esc(tag)}</li>' for tag in tags]
    if release:
        items.append(f'<li class="lp-badge release">{ctx.esc(release)}</li>')
    return f'<ul class="lp-badges">{"".join(items)}</ul>' if items else ""


def _facts(rows: list[tuple[str, str]]) -> str:
    rows = [(label, value) for label, value in rows if value]
    if not rows:
        return ""
    cells = "".join(f"<div><dt>{label}</dt><dd>{value}</dd></div>" for label, value in rows)
    return f'<dl class="lp-facts">{cells}</dl>'


def _ext_link(label: str, url: str, ctx: Ctx) -> str:
    return (
        f'<li><a href="{ctx.esc(url)}" target="_blank" rel="noopener">'
        f"{ctx.esc(label)}</a></li>"
    )


def _foot(links: list[tuple[str, str]], ctx: Ctx) -> str:
    if not links:
        return ""
    items = "".join(_ext_link(label, url, ctx) for label, url in links)
    return f'<footer class="lp-card-foot"><ul>{items}</ul></footer>'


def _head(index: int, title_html: str) -> str:
    return (
        '<header class="lp-card-head">'
        f'<span class="lp-card-num" aria-hidden="true">{index + 1:02d}</span>'
        f'<h3 class="lp-card-title">{title_html}</h3></header>'
    )


def _grid(cards: list[str], empty: str) -> str:
    if not cards:
        return f'<p class="lp-empty">{empty}</p>'
    return '<ul class="lp-grid">' + "".join(f"<li>{card}</li>" for card in cards) + "</ul>"


# ── repository cards ────────────────────────────────────────────────────────

def see_more_card(hidden: int, total: int, href: str, ctx: Ctx) -> str:
    """The last card of the landing list: a link to the page with every dataset."""
    noun = "dataset" if total == 1 else "datasets"
    text = (
        f"{hidden} more of {total} {noun}. Open the complete list."
        if hidden else f"Open the complete list of {total} {noun}."
    )
    return (
        '<article class="lp-card lp-card-all">'
        f'<a class="lp-card-link" href="{ctx.esc(href)}">See more…</a>'
        f'<p class="lp-card-text">{text}</p></article>'
    )


def repository_cards(
    cube: dict,
    data_repos: list[dict],
    ctx: Ctx,
    limit: int = 0,
    more_href: str = "",
    graphdb_links: bool = False,
) -> str:
    """One card per configured GraphDB data repository, in ``order`` order.

    With ``limit`` > 0 and ``more_href`` set, at most ``limit`` cards are shown,
    always followed by a "See more…" card linking to ``more_href`` (the page
    that lists every repository). With ``graphdb_links``, a repository
    configured with ``public_access`` also links to its GraphDB Workbench page.
    """
    nodes = {child["id"]: child for child in cube["children"]}
    ordered = sorted(
        (repo for repo in data_repos if not repo["hidden"] and repo["id"] in nodes),
        key=lambda repo: (repo["order"], repo["title"].lower()),
    )
    with_more = bool(limit) and bool(more_href)
    shown = ordered[:limit] if with_more else ordered
    cards = []
    for position, repo in enumerate(shown):
        node = nodes[repo["id"]]
        href = ctx.rel(ctx.out_dir, node["page"])
        execution = (
            ctx.rel(ctx.out_dir, node["metric_dir"] / "execution_err" / "index.html")
            if _count(node, "execution_err") else ""
        )
        text = repo["summary"] or repo["description"] or (
            f"Validation results for GraphDB repository {repo['graphdb_repository']}."
        )
        longer = (
            f'<p class="lp-card-more">{ctx.esc(repo["description"])}</p>'
            if repo["summary"] and repo["description"] else ""
        )
        facts = _facts([
            ("Families", str(len(node["children"]))),
            ("Total shapes", str(_count(node, "t_count"))),
            ("Last validated", _time_html(latest_finished(node["runs"]), ctx)),
            ("GraphDB repository", f"<code>{ctx.esc(repo['graphdb_repository'])}</code>"),
            ("Version", ctx.esc(repo["version"])),
            ("License", ctx.esc(repo["license"])),
        ])
        links = []
        if graphdb_links and repo.get("public_access") and repo.get("graphdb_page"):
            links.append(("Open in GraphDB", repo["graphdb_page"]))
        slug = repo["instance_github_repository"]
        if slug:
            ref = repo["instance_github_ref"]
            suffix = f"/tree/{quote(ref, safe='/')}" if ref else ""
            links.append(("Instance data on GitHub", f"https://github.com/{slug}{suffix}"))
        links.extend((link["label"], link["url"]) for link in repo["links"])
        cards.append(
            '<article class="lp-card">'
            + _head(
                position,
                f'<a class="lp-card-link" href="{ctx.esc(href)}">{ctx.esc(repo["title"])}</a>',
            )
            + f'<p class="lp-card-text">{ctx.esc(text)}</p>{longer}'
            + _tags(repo["tags"], "", ctx)
            + status_pills(node, ctx, execution)
            + facts
            + _foot(links, ctx)
            + "</article>"
        )
    if with_more:
        cards.append(see_more_card(len(ordered) - len(shown), len(ordered), more_href, ctx))
    return _grid(cards, "No dataset is configured to be shown.")


# ── family cards ────────────────────────────────────────────────────────────

def _chip(node: dict, repo_title: str, ctx: Ctx) -> str:
    errors, warnings, good = _count(node, "v_count"), _count(node, "w_count"), _count(node, "g_count")
    not_validated = _count(node, "nv_count")
    stats = []
    if errors:
        stats.append(f'{ctx.icons["Violation"]}<span class="lp-sr">Errors</span> {errors}')
    if warnings:
        stats.append(f'{ctx.icons["Warning"]}<span class="lp-sr">Warnings</span> {warnings}')
    if not_validated:
        stats.append(
            f'{ctx.icons["NotValidated"]}<span class="lp-sr">Not validated</span> {not_validated}'
        )
    if not stats and good:
        stats.append(f'{ctx.icons["Good"]}<span class="lp-sr">All shapes good</span>')
    return (
        f'<li><a class="lp-chip" href="{ctx.esc(ctx.rel(ctx.out_dir, node["page"]))}">'
        f'<span class="lp-chip-name">{ctx.esc(repo_title)}</span>'
        f'<span class="lp-chip-stat">{" ".join(stats)}</span></a></li>'
    )


def family_cards(
    cube: dict,
    catalog: dict,
    descriptions: dict[tuple[str, str], str],
    data_repo_titles: dict[str, str],
    ctx: Ctx,
    aggregate,
) -> str:
    """One card per configured family: a rollup over data repositories + chips.

    ``descriptions`` maps ``(shapes repository id, family id)`` to its text;
    ``data_repo_titles`` maps data repository id to title in the order the
    chips are listed (hidden data repositories included: their numbers still
    count in the rollup); ``aggregate`` is ``cube_dashboard.aggregate`` (additive roll-up).
    """
    entries = []
    for repo in catalog["repositories"]:
        for family in repo.get("families_index") or []:
            card = dc.family_card_settings(family)
            if not card["hidden"]:
                entries.append((card["order"], str(family.get("title") or family["id"]).lower(),
                                repo, family, card))
    entries.sort(key=lambda entry: entry[:2])
    cards = []
    for position, (_order, _title, repo, family, card) in enumerate(entries):
        per_repo = [
            (title, child)
            for repo_id, title in data_repo_titles.items()
            for node in cube["children"] if node["id"] == repo_id
            for child in node["children"] if child["id"] == family["id"]
        ]
        rollup = aggregate([child for _title2, child in per_repo]) if per_repo else {}
        text = (
            card["summary"]
            or descriptions.get((repo["id"], family["id"]), "")
        )
        longer = (
            f'<p class="lp-card-more">{ctx.esc(card["description"])}</p>'
            if card["summary"] and card["description"] else ""
        )
        facts = _facts([
            ("Profiles", str(len(family.get("profiles") or []))),
            ("SHACL files", str(len(family.get("sources") or []))),
            ("Total shapes", str(_count(rollup, "t_count")) if per_repo else ""),
            ("Version", ctx.esc(card["version"])),
        ])
        folder = dc.family_dir(family)
        ref = quote(repo.get("github_ref") or "main", safe="/")
        base = f"https://github.com/{repo['github_repository']}/tree/{ref}"
        links = [("Shapes on GitHub", f"{base}/{quote(folder, safe='/')}" if folder else base)]
        links.extend((link["label"], link["url"]) for link in card["links"])
        chips = (
            '<div class="lp-chips"><p class="lp-chips-label">Results by dataset</p>'
            f'<ul>{"".join(_chip(child, title, ctx) for title, child in per_repo)}</ul></div>'
            if per_repo else ""
        )
        cards.append(
            '<article class="lp-card">'
            + _head(position, ctx.esc(family.get("title") or family["id"]))
            + (f'<p class="lp-card-text">{ctx.esc(text)}</p>' if text else "")
            + longer
            + _tags(card["tags"], card["release"], ctx)
            + (status_pills(rollup, ctx) if per_repo else "")
            + facts
            + chips
            + _foot(links, ctx)
            + "</article>"
        )
    return _grid(cards, "No profile family is configured to be shown.")


def template_path(root: Path, settings: dict) -> Path:
    """The configured template, which must live inside the repository."""
    path = (root / settings["template"]).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError:
        raise ValueError(f"landing.template {settings['template']!r} is outside the repository")
    return path
