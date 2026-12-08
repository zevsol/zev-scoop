#!/usr/bin/env python3
"""Fetch best-effort official release notes for Zev Scoop packages."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ANTIGRAVITY_CLI_API_URL = (
    "https://api.github.com/repos/google-antigravity/antigravity-cli/releases?per_page=30"
)
ANTIGRAVITY_IDE_CHANGELOG_URL = "https://antigravity.google/docs/changelog/"
QODER_CLI_CHANGELOG_URL = "https://changelog.qoder.com/cli"
QODER_CN_CLI_CHANGELOG_URL = "https://changelog.qoder.cn/cli"

SOURCE_URLS = {
    "antigravity-cli": "https://github.com/google-antigravity/antigravity-cli/releases",
    "antigravity-ide": ANTIGRAVITY_IDE_CHANGELOG_URL,
    "qoder-cli": QODER_CLI_CHANGELOG_URL,
    "qoder-cn-cli": QODER_CN_CLI_CHANGELOG_URL,
}

MAX_METADATA_BYTES = 5_000_000
MAX_CHANGELOG_BYTES = 5_000_000
MAX_QODER_CHANGELOG_BYTES = 3_000_000
USER_AGENT = "zev-scoop-release-notes/1.0"

SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def parse_semver(version: str | None) -> tuple[int, int, int] | None:
    """Parse a semantic version string (with optional leading 'v') into an int tuple."""
    if not isinstance(version, str):
        return None
    match = SEMVER_RE.fullmatch(version.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def in_version_range(candidate: str | None, from_version: str, to_version: str) -> bool:
    """Return True if candidate is strictly greater than from_version and <= to_version."""
    cand_t = parse_semver(candidate)
    from_t = parse_semver(from_version)
    to_t = parse_semver(to_version)
    if cand_t is None or from_t is None or to_t is None:
        return False
    return from_t < cand_t <= to_t


class _InlineMarkdownParser(HTMLParser):
    """Convert inline HTML fragments into clean single-line Markdown."""

    IGNORED_TAGS = {"svg", "script", "style"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[list[str]] = [[]]
        self._tag_stack: list[tuple[str, str | None]] = []
        self._ignore_depth = 0

    def _emit(self, text: str) -> None:
        if self._ignore_depth == 0 and text:
            self._stack[-1].append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self.IGNORED_TAGS:
            self._ignore_depth += 1
            return
        if self._ignore_depth > 0:
            return
        if tag == "br":
            self._emit(" ")
            return
        if tag in {"code", "strong", "b", "em", "i", "a"}:
            href = None
            if tag == "a":
                attr_map = dict(attrs)
                href = attr_map.get("href")
            self._tag_stack.append((tag, href))
            self._stack.append([])

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self.IGNORED_TAGS:
            if self._ignore_depth > 0:
                self._ignore_depth -= 1
            return
        if self._ignore_depth > 0:
            return
        if not self._tag_stack:
            return
        expected_tag, href = self._tag_stack[-1]
        if tag != expected_tag:
            return
        self._tag_stack.pop()
        inner = re.sub(r"[ \t\r\n]+", " ", "".join(self._stack.pop())).strip()
        if not inner:
            return
        if tag == "code":
            inner_clean = inner.strip("`")
            self._emit(f"`{inner_clean}`" if inner_clean else "")
        elif tag in {"strong", "b"}:
            self._emit(f"**{inner}**")
        elif tag in {"em", "i"}:
            self._emit(f"*{inner}*")
        elif tag == "a":
            if isinstance(href, str) and (href.startswith("https://") or href.startswith("http://")):
                self._emit(f"[{inner}]({href})")
            else:
                self._emit(inner)

    def handle_data(self, data: str) -> None:
        self._emit(data)

    def get_markdown(self) -> str:
        while self._tag_stack:
            tag, _ = self._tag_stack[-1]
            self.handle_endtag(tag)
        raw = "".join(self._stack[0])
        return re.sub(r"[ \t\r\n]+", " ", raw).strip()


def html_fragment_to_markdown(fragment: str) -> str:
    """Convert an HTML fragment into normalized single-line Markdown."""
    if not fragment:
        return ""
    parser = _InlineMarkdownParser()
    parser.feed(fragment)
    parser.close()
    return parser.get_markdown()


class _QoderContentParser(HTMLParser):
    """Walk Qoder changelog update-content HTML into headline, summary, and sections."""

    IGNORED_TAGS = {"svg", "script", "style"}
    BLOCK_TAGS = {"h3", "h4", "p", "li"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.headline = ""
        self.summary_parts: list[str] = []
        self.sections: list[dict[str, Any]] = []
        self._ignore_depth = 0
        self._in_li = False
        self._block_tag: str | None = None
        self._inline_parser: _InlineMarkdownParser | None = None

    def _start_block(self, tag: str) -> None:
        self._block_tag = tag
        self._inline_parser = _InlineMarkdownParser()

    def _finish_block(self) -> None:
        if not self._block_tag or not self._inline_parser:
            self._block_tag = None
            self._inline_parser = None
            return
        self._inline_parser.close()
        text = self._inline_parser.get_markdown()
        tag = self._block_tag
        self._block_tag = None
        self._inline_parser = None
        if not text:
            return
        if tag == "h3" and not self.headline:
            self.headline = text
        elif tag in {"h3", "h4"}:
            self.sections.append({"title": text, "items": []})
        elif tag == "li":
            if not self.sections:
                self.sections.append({"title": "", "items": []})
            self.sections[-1]["items"].append(text)
        elif tag == "p":
            if not self.sections and not self.summary_parts:
                self.summary_parts.append(text)
            elif not self.sections:
                self.summary_parts.append(text)
            else:
                self.sections[-1]["items"].append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self.IGNORED_TAGS:
            self._ignore_depth += 1
            return
        if self._ignore_depth > 0:
            return
        if tag == "li":
            if self._block_tag is not None:
                self._finish_block()
            self._in_li = True
            self._start_block("li")
            return
        if tag == "p" and self._in_li:
            return
        if tag in {"h3", "h4", "p"}:
            if self._block_tag is not None:
                self._finish_block()
            self._start_block(tag)
            return
        if self._inline_parser is not None:
            self._inline_parser.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self.IGNORED_TAGS:
            if self._ignore_depth > 0:
                self._ignore_depth -= 1
            return
        if self._ignore_depth > 0:
            return
        if tag == "li":
            if self._block_tag == "li":
                self._finish_block()
            self._in_li = False
            return
        if tag == "p" and self._in_li:
            if self._inline_parser is not None:
                self._inline_parser.handle_data(" ")
            return
        if tag in {"h3", "h4", "p"} and self._block_tag == tag:
            self._finish_block()
            return
        if self._inline_parser is not None:
            self._inline_parser.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._ignore_depth == 0 and self._inline_parser is not None:
            self._inline_parser.handle_data(data)


def cap_sections(
    sections: list[dict[str, Any]],
    *,
    max_items_per_section: int = 10,
    max_total_items: int = 18,
    max_chars: int = 2400,
) -> tuple[list[dict[str, Any]], bool]:
    """Limit section counts and character size while preserving original wording."""
    capped: list[dict[str, Any]] = []
    truncated = False
    total_items = 0
    total_chars = 0

    for section in sections:
        title = str(section.get("title") or "").strip()
        raw_items = [str(item).strip() for item in section.get("items", []) if str(item).strip()]
        if not raw_items:
            continue
        if total_items >= max_total_items:
            truncated = True
            break

        kept_items: list[str] = []
        section_chars = len(title)
        for idx, item in enumerate(raw_items):
            if idx >= max_items_per_section or total_items >= max_total_items:
                truncated = True
                break
            projected = total_chars + (section_chars if not kept_items else 0) + len(item)
            if projected > max_chars and (capped or kept_items):
                truncated = True
                break
            kept_items.append(item)
            total_items += 1
            if len(kept_items) == 1:
                total_chars += section_chars
            total_chars += len(item)

        if kept_items:
            capped.append({"title": title, "items": kept_items})
        if len(kept_items) < len(raw_items):
            truncated = True

    return capped, truncated


def _fetch_bytes(url: str, *, expected_host: str, max_bytes: int, headers: dict[str, str]) -> bytes:
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        final = urlsplit(response.geturl())
        if final.scheme.lower() != "https" or final.hostname != expected_host:
            raise ValueError(f"Refusing non-official redirect URL: {response.geturl()}")
        data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"Official changelog response exceeded {max_bytes} bytes")
    return data


def _parse_markdown_release_body(body: str) -> tuple[str, list[dict[str, Any]]]:
    summary_lines: list[str] = []
    sections: list[dict[str, Any]] = []
    current_title = ""
    current_items: list[str] = []
    in_bullet = False

    def flush_section() -> None:
        nonlocal current_title, current_items
        if current_items:
            sections.append({"title": current_title, "items": current_items})
        current_items = []

    for raw_line in body.replace("\r\n", "\n").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            in_bullet = False
            continue
        heading_match = re.match(r"^#{1,6}\s+(.+)$", stripped)
        if heading_match:
            in_bullet = False
            flush_section()
            current_title = heading_match.group(1).strip()
            continue
        bullet_match = re.match(r"^[-*]\s+(.+)$", stripped)
        if bullet_match:
            current_items.append(bullet_match.group(1).strip())
            in_bullet = True
            continue
        if in_bullet and current_items:
            current_items[-1] = f"{current_items[-1]} {stripped}"
            continue
        if not sections and not current_items and not current_title:
            summary_lines.append(stripped)
        else:
            current_items.append(stripped)

    flush_section()
    return (" ".join(summary_lines).strip(), sections)


def parse_antigravity_cli_releases(
    releases: list[dict[str, Any]],
    from_version: str,
    to_version: str,
) -> list[dict[str, Any]]:
    """Extract release entries for (from_version, to_version] from GitHub Releases JSON."""
    entries: list[dict[str, Any]] = []
    for release in releases:
        if not isinstance(release, dict):
            continue
        if release.get("draft") or release.get("prerelease"):
            continue
        tag = str(release.get("tag_name") or "").strip()
        if not in_version_range(tag, from_version, to_version):
            continue
        version = tag.lstrip("v")
        html_url = str(release.get("html_url") or "").strip()
        parsed_url = urlsplit(html_url)
        if parsed_url.scheme != "https" or parsed_url.hostname != "github.com":
            html_url = f"https://github.com/google-antigravity/antigravity-cli/releases/tag/{tag}"

        published_at = str(release.get("published_at") or "").strip()
        date_str = published_at[:10] if len(published_at) >= 10 else ""
        summary, raw_sections = _parse_markdown_release_body(str(release.get("body") or ""))
        sections, truncated = cap_sections(raw_sections)
        entries.append(
            {
                "version": version,
                "date": date_str,
                "url": html_url,
                "headline": "",
                "summary": summary,
                "sections": sections,
                "truncated": truncated,
            }
        )

    entries.sort(key=lambda item: parse_semver(item["version"]) or (0, 0, 0), reverse=True)
    return entries


def parse_antigravity_ide_html(
    html_text: str,
    from_version: str,
    to_version: str,
) -> list[dict[str, Any]]:
    """Extract IDE release entries (rel-ide-*) from antigravity.google changelog HTML."""
    article_re = re.compile(
        r'<article\b[^>]*\bid="rel-ide-(\d+\.\d+\.\d+)"[^>]*>(.*?)</article>',
        re.DOTALL | re.IGNORECASE,
    )
    entries: list[dict[str, Any]] = []
    seen_versions: set[str] = set()

    for match in article_re.finditer(html_text):
        version = match.group(1)
        if version in seen_versions or not in_version_range(version, from_version, to_version):
            continue
        seen_versions.add(version)
        block = match.group(2)

        date_match = re.search(
            r'<time\b[^>]*class="[^"]*rn-date-text[^"]*"[^>]*>(.*?)</time>',
            block,
            re.DOTALL | re.IGNORECASE,
        )
        headline_match = re.search(
            r'<h3\b[^>]*class="[^"]*rn-headline[^"]*"[^>]*>(.*?)</h3>',
            block,
            re.DOTALL | re.IGNORECASE,
        )
        summary_match = re.search(
            r'<div\b[^>]*class="[^"]*rn-summary[^"]*"[^>]*>(.*?)</div>',
            block,
            re.DOTALL | re.IGNORECASE,
        )

        raw_sections: list[dict[str, Any]] = []
        accordion_re = re.compile(
            r'<details\b[^>]*class="[^"]*rn-accordion[^"]*"[^>]*>(.*?)</details>',
            re.DOTALL | re.IGNORECASE,
        )
        for acc_match in accordion_re.finditer(block):
            acc_tag_end = block.find(">", acc_match.start())
            acc_open_tag = block[acc_match.start():acc_tag_end] if acc_tag_end != -1 else ""
            title_attr = re.search(r'data-item-title="([^"]+)"', acc_open_tag)
            if title_attr:
                title = html.unescape(title_attr.group(1)).strip()
            else:
                cat_match = re.search(
                    r'<span\b[^>]*class="[^"]*rn-cat-title[^"]*"[^>]*>(.*?)</span>',
                    acc_match.group(1),
                    re.DOTALL | re.IGNORECASE,
                )
                title = html_fragment_to_markdown(cat_match.group(1)) if cat_match else ""
                title = re.sub(r"\(\d+\)\s*$", "", title).strip()

            items = [
                html_fragment_to_markdown(item_match.group(1))
                for item_match in re.finditer(
                    r'<li\b[^>]*class="[^"]*rn-item[^"]*"[^>]*>(.*?)</li>',
                    acc_match.group(1),
                    re.DOTALL | re.IGNORECASE,
                )
            ]
            items = [item for item in items if item]
            if items:
                raw_sections.append({"title": title, "items": items})

        sections, truncated = cap_sections(raw_sections)
        entries.append(
            {
                "version": version,
                "date": html_fragment_to_markdown(date_match.group(1)) if date_match else "",
                "url": f"{ANTIGRAVITY_IDE_CHANGELOG_URL}#rel-ide-{version}",
                "headline": html_fragment_to_markdown(headline_match.group(1)) if headline_match else "",
                "summary": html_fragment_to_markdown(summary_match.group(1)) if summary_match else "",
                "sections": sections,
                "truncated": truncated,
            }
        )

    entries.sort(key=lambda item: parse_semver(item["version"]) or (0, 0, 0), reverse=True)
    return entries


def parse_qoder_cli_html(
    html_text: str,
    from_version: str,
    to_version: str,
    base_url: str,
) -> list[dict[str, Any]]:
    """Extract release entries from Qoder CLI / Qoder CN CLI changelog HTML."""
    anchor_re = re.compile(r'<a\b[^>]*\bid="(\d+\.\d+\.\d+)"[^>]*>\s*</a>', re.IGNORECASE)
    matches = list(anchor_re.finditer(html_text))
    entries: list[dict[str, Any]] = []
    seen_versions: set[str] = set()

    for idx, match in enumerate(matches):
        version = match.group(1)
        if version in seen_versions or not in_version_range(version, from_version, to_version):
            continue
        seen_versions.add(version)
        start = match.end()
        if idx + 1 < len(matches):
            end = matches[idx + 1].start()
        else:
            main_end = html_text.find("</main>", start)
            end = main_end if main_end != -1 else min(len(html_text), start + 30_000)
        block = html_text[start:end]

        date_match = re.search(
            r'data-component-part="update-label"[^>]*>(.*?)</div>',
            block,
            re.DOTALL | re.IGNORECASE,
        )
        content_match = re.search(
            r'data-component-part="update-content"[^>]*>(.*)',
            block,
            re.DOTALL | re.IGNORECASE,
        )
        content_html = content_match.group(1) if content_match else block
        for boundary in ('<div id="cli-', 'class="update update-container', "</main>"):
            b_idx = content_html.find(boundary)
            if b_idx != -1:
                content_html = content_html[:b_idx]

        parser = _QoderContentParser()
        parser.feed(content_html)
        parser.close()

        sections, truncated = cap_sections(parser.sections)
        entries.append(
            {
                "version": version,
                "date": html_fragment_to_markdown(date_match.group(1)) if date_match else "",
                "url": f"{base_url}#{version}",
                "headline": parser.headline,
                "summary": " ".join(parser.summary_parts).strip(),
                "sections": sections,
                "truncated": truncated,
            }
        )

    entries.sort(key=lambda item: parse_semver(item["version"]) or (0, 0, 0), reverse=True)
    return entries


def fetch_release_notes(package: str, from_version: str, to_version: str) -> dict[str, Any]:
    """Fetch official release notes for (from_version, to_version] without raising."""
    source_url = SOURCE_URLS.get(package, "")
    result: dict[str, Any] = {
        "package": package,
        "from_version": from_version,
        "to_version": to_version,
        "source_url": source_url,
        "entries": [],
        "warning": None,
    }
    try:
        if package == "antigravity-cli":
            headers = {
                "Accept": "application/vnd.github+json",
                "User-Agent": USER_AGENT,
            }
            token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
            if token:
                headers["Authorization"] = f"Bearer {token}"
            raw = _fetch_bytes(
                ANTIGRAVITY_CLI_API_URL,
                expected_host="api.github.com",
                max_bytes=MAX_METADATA_BYTES,
                headers=headers,
            )
            releases = json.loads(raw)
            if not isinstance(releases, list):
                raise ValueError("GitHub Releases API response must be a JSON array")
            result["entries"] = parse_antigravity_cli_releases(releases, from_version, to_version)
        elif package == "antigravity-ide":
            raw = _fetch_bytes(
                ANTIGRAVITY_IDE_CHANGELOG_URL,
                expected_host="antigravity.google",
                max_bytes=MAX_CHANGELOG_BYTES,
                headers={"User-Agent": USER_AGENT},
            )
            result["entries"] = parse_antigravity_ide_html(
                raw.decode("utf-8", errors="replace"), from_version, to_version
            )
        elif package == "qoder-cli":
            raw = _fetch_bytes(
                QODER_CLI_CHANGELOG_URL,
                expected_host="changelog.qoder.com",
                max_bytes=MAX_QODER_CHANGELOG_BYTES,
                headers={"User-Agent": USER_AGENT},
            )
            result["entries"] = parse_qoder_cli_html(
                raw.decode("utf-8", errors="replace"),
                from_version,
                to_version,
                QODER_CLI_CHANGELOG_URL,
            )
        elif package == "qoder-cn-cli":
            raw = _fetch_bytes(
                QODER_CN_CLI_CHANGELOG_URL,
                expected_host="changelog.qoder.cn",
                max_bytes=MAX_QODER_CHANGELOG_BYTES,
                headers={"User-Agent": USER_AGENT},
            )
            result["entries"] = parse_qoder_cli_html(
                raw.decode("utf-8", errors="replace"),
                from_version,
                to_version,
                QODER_CN_CLI_CHANGELOG_URL,
            )
        else:
            result["warning"] = f"Unsupported package for release notes: {package}"
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError) as exc:
        result["warning"] = str(exc)

    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", required=True, help="Scoop package name")
    parser.add_argument("--from-version", required=True, help="Exclusive lower version bound")
    parser.add_argument("--to-version", required=True, help="Inclusive upper version bound")
    parser.add_argument("--output", help="Optional path to write JSON output")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    payload = json.dumps(
        fetch_release_notes(args.package, args.from_version, args.to_version),
        ensure_ascii=False,
        indent=2,
    ) + "\n"
    if args.output:
        Path(args.output).write_text(payload, encoding="utf-8")
    else:
        sys.stdout.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
