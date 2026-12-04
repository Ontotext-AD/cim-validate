#!/usr/bin/env python3
"""Short profile-family descriptions taken from a family's GitHub page.

A library for ``cube_dashboard.py``; it has no ``main()`` and is never run as a
pipeline step. Standard library only.

Where a family card's text comes from, in order:

1. ``description`` on the family in ``dashboard-config.json`` (hand-written).
2. ``description_source`` — ``github_page`` (the default: ``og:description`` of
   ``https://github.com/<github_repository>``, minus GitHub's trailing
   `` - <owner>/<repo>``) or ``github_readme`` (first paragraph of the family
   folder's ``README.md``).
3. Nothing: the card shows its title, tags and counts, and the build prints one
   warning.

A fetch failure never fails the build unless ``landing.fail_on_fetch_error`` is
set: the last good text is served from ``landing.cache_dir`` instead. Fetched
text is untrusted; the caller escapes it when rendering.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urlparse

import dashboard_config as dc

MAX_BYTES = 1024 * 1024
MAX_CHARS = 400
USER_AGENT = "relicap-ap-shacl-eval-dashboard/1.0"
# What GitHub puts in og:description for a repository that has no About text.
NO_ABOUT = re.compile(
    r"^Contribute to .+ development by creating an account on GitHub\.?$", re.I
)


class FetchError(Exception):
    """A description could not be fetched (network, status, host, size)."""


class _MetaParser(HTMLParser):
    """Collects the first ``og:description`` and ``description`` meta contents."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        if tag != "meta":
            return
        values = dict(attrs)
        key = (values.get("property") or values.get("name") or "").lower()
        content = values.get("content")
        if key in ("og:description", "description") and content and key not in self.meta:
            self.meta[key] = content


def clip(text: str, limit: int = MAX_CHARS) -> str:
    """Collapse whitespace and cut at a word boundary."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:.-")
    return f"{cut}…"


def extract_github_page_description(page_html: str, repo: str) -> str:
    """The repository About text from a github.com repository page."""
    parser = _MetaParser()
    parser.feed(page_html)
    text = clip(parser.meta.get("og:description") or parser.meta.get("description") or "")
    suffix = f" - {repo}"
    if text.lower().endswith(suffix.lower()):
        text = text[: -len(suffix)].strip()
    if not text or text.lower() == repo.lower() or NO_ABOUT.match(text):
        return ""
    return text


def first_paragraph(markdown: str) -> str:
    """First prose paragraph of a Markdown file, as plain text."""
    lines = markdown.splitlines()
    fence = False
    paragraph: list[str] = []
    for position, raw in enumerate(lines):
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence:
            continue
        if not line:
            if paragraph:
                break
            continue
        following = lines[position + 1].strip() if position + 1 < len(lines) else ""
        setext = bool(following) and set(following) <= {"=", "-"} and len(following) >= 2
        skip = line.startswith(("#", "![", "[![", "<", "|", ">", "---", "***", "===")) or setext
        if skip or re.match(r"^([-*+]|\d+\.)\s", line):
            if paragraph:
                break
            continue
        paragraph.append(line)
    text = " ".join(paragraph)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(\*\*|__|\*|`)", "", text)
    return clip(text)


def _check_url(url: str, allowed_hosts: list[str]) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise FetchError(f"{url}: only https URLs are fetched")
    if parsed.hostname.lower() not in allowed_hosts:
        raise FetchError(
            f"{url}: host {parsed.hostname!r} is not in landing.allowed_hosts "
            f"({', '.join(allowed_hosts)})"
        )


def fetch_text(url: str, timeout: float, allowed_hosts: list[str], opener=None) -> str:
    """GET ``url`` (https, allow-listed host, redirects re-checked, size-capped)."""
    _check_url(url, allowed_hosts)
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain;q=0.9"}
    )
    opener = opener or urllib.request.urlopen
    try:
        with opener(request, timeout=timeout) as response:
            _check_url(response.geturl(), allowed_hosts)
            body = response.read(MAX_BYTES + 1)
            charset = response.headers.get_content_charset() or "utf-8"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise FetchError(f"{url}: {exc}") from exc
    if len(body) > MAX_BYTES:
        raise FetchError(f"{url}: response is larger than {MAX_BYTES} bytes")
    return body.decode(charset, errors="replace")


def default_url(repo: dict, family: dict, kind: str) -> str:
    slug = repo["github_repository"]
    if kind == "github_readme":
        ref = quote(repo.get("github_ref") or "main", safe="/")
        folder = quote(dc.family_dir(family), safe="/")
        path = f"{folder}/README.md" if folder else "README.md"
        return f"https://raw.githubusercontent.com/{slug}/{ref}/{path}"
    return f"https://github.com/{slug}"


def _cache_file(cache_dir: Path, key: str) -> Path:
    return cache_dir / f"{hashlib.sha1(key.encode()).hexdigest()[:16]}.json"


def _read_cache(cache_dir: Path, key: str) -> str:
    try:
        record = json.loads(_cache_file(cache_dir, key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return clip(str(record.get("text") or "")) if record.get("key") == key else ""


def _write_cache(cache_dir: Path, key: str, text: str) -> None:
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        _cache_file(cache_dir, key).write_text(
            json.dumps({"key": key, "text": text, "fetched_at": int(time.time())}),
            encoding="utf-8",
        )
    except OSError:
        pass  # a cache that cannot be written only costs a refetch next time


def resolve_family_description(
    repo: dict, family: dict, settings: dict, root: Path, fetch=fetch_text
) -> tuple[str, str]:
    """``(text, warning)`` for one family; ``warning`` is empty when all is well."""
    card = dc.family_card_settings(family)
    label = f"{repo['id']}/{family['id']}"
    if card["description"]:
        return card["description"], ""
    source = card["description_source"]
    kind = source["type"]
    if kind == "none" or not settings["fetch_descriptions"]:
        return "", ""
    url = source["url"] or default_url(repo, family, kind)
    key = f"{kind}\n{url}"
    cache_dir = root / settings["cache_dir"]
    try:
        body = fetch(url, settings["fetch_timeout_seconds"], settings["allowed_hosts"])
    except FetchError as exc:
        if settings["fail_on_fetch_error"]:
            raise
        cached = _read_cache(cache_dir, key)
        if cached:
            return cached, f"{label}: {exc}; using the cached description"
        return "", f"{label}: {exc}; no description for this family card"
    if kind == "github_readme":
        text = first_paragraph(body)
    else:
        text = extract_github_page_description(body, repo["github_repository"])
    if not text:
        cached = _read_cache(cache_dir, key)
        if cached:
            return cached, f"{label}: {url} has no description now; using the cached one"
        return "", f"{label}: {url} has no description; add one under families[].description"
    _write_cache(cache_dir, key, text)
    return text, ""
