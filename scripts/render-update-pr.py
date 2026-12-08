#!/usr/bin/env python3
"""Render rolling PR bodies and iteration notification comments."""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HISTORY_START = "<!-- iteration-history-start -->"
HISTORY_END = "<!-- iteration-history-end -->"


def _load_notes_fetcher() -> Any:
    script_path = Path(__file__).resolve().with_name("fetch-release-notes.py")
    spec = importlib.util.spec_from_file_location("fetch_release_notes", script_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load release notes fetcher from {script_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def format_sources(manifest: dict[str, Any]) -> list[str]:
    """Return markdown bullet lines for every architecture source and SHA256."""
    architecture = manifest.get("architecture") or {}
    lines: list[str] = []
    for arch, entry in architecture.items():
        if not isinstance(entry, dict):
            continue
        url = entry.get("url", "")
        digest = entry.get("hash", "")
        lines.append(f"- {arch}: {url} (SHA256: `{digest}`)")
    return lines


def extract_history_block(existing_body: str | None) -> str:
    """Extract the raw preserved iteration history block between HTML markers."""
    if not existing_body:
        return ""
    start_idx = existing_body.find(HISTORY_START)
    if start_idx == -1:
        return ""
    content_start = start_idx + len(HISTORY_START)
    end_idx = existing_body.find(HISTORY_END, content_start)
    if end_idx == -1:
        return ""
    return existing_body[content_start:end_idx].strip()


def extract_history(existing_body: str | None) -> list[str]:
    """Extract existing non-empty iteration history lines between HTML markers."""
    block = extract_history_block(existing_body)
    if not block:
        return []
    return [line.strip() for line in block.splitlines() if line.strip()]


def collapse_open_details(markdown: str) -> str:
    """Convert any expanded <details open> tags into collapsed <details> tags."""
    return re.sub(r"<details\s+open\b[^>]*>", "<details>", markdown, flags=re.IGNORECASE)


def build_history_entry(from_version: str, to_version: str, timestamp_utc: str) -> str:
    """Format a single iteration history line."""
    return f"- `{from_version}` → `{to_version}` ({timestamp_utc})"


def format_release_notes_markdown(
    release_notes: dict[str, Any] | None,
    *,
    fallback_version: str,
) -> str:
    """Format extracted release notes entries as Markdown, with best-effort fallback."""
    entries = (release_notes or {}).get("entries") or []
    source_url = str((release_notes or {}).get("source_url") or "").strip()

    if not entries:
        if source_url:
            return (
                f"_Official release notes for `{fallback_version}` were not available at update time. "
                f"See [official changelog]({source_url})._"
            )
        return f"_Official release notes for `{fallback_version}` were not available at update time._"

    rendered_entries: list[str] = []
    for entry in entries:
        version = str(entry.get("version") or fallback_version).strip()
        date_str = str(entry.get("date") or "").strip()
        entry_url = str(entry.get("url") or source_url).strip()
        headline = str(entry.get("headline") or "").strip()
        summary = str(entry.get("summary") or "").strip()
        sections = entry.get("sections") or []
        truncated = bool(entry.get("truncated"))

        header_parts = [f"#### `{version}`"]
        if date_str:
            header_parts.append(f"({date_str})")
        if entry_url:
            header_parts.append(f"· [Changelog]({entry_url})")
        lines = [" ".join(header_parts)]

        if headline:
            lines.extend(["", f"**{headline}**"])
        if summary:
            lines.extend(["", summary])

        for section in sections:
            title = str(section.get("title") or "").strip()
            items = [str(item).strip() for item in section.get("items", []) if str(item).strip()]
            if not items:
                continue
            lines.append("")
            if title:
                lines.append(f"**{title}**")
            for item in items:
                lines.append(f"- {item}")

        if truncated:
            lines.append("")
            if entry_url:
                lines.append(f"_More details in [official changelog]({entry_url})._")
            else:
                lines.append("_Additional items omitted for brevity._")

        rendered_entries.append("\n".join(lines))

    return "\n\n".join(rendered_entries)


def _resolve_source_url(package: str, release_notes: dict[str, Any] | None) -> str:
    if release_notes and release_notes.get("source_url"):
        return str(release_notes["source_url"]).strip()
    try:
        fetcher = _load_notes_fetcher()
        return str(fetcher.SOURCE_URLS.get(package, "")).strip()
    except Exception:
        return ""


def render_pr_body(
    package: str,
    manifest: dict[str, Any],
    main_version: str,
    previous_pr_version: str,
    existing_body: str | None = None,
    timestamp_utc: str | None = None,
    release_notes: dict[str, Any] | None = None,
) -> str:
    """Render the PR body with newest-first collapsible per-version release notes."""
    new_version = str(manifest["version"])
    ts = timestamp_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    source_url = _resolve_source_url(package, release_notes)
    effective_notes = release_notes
    if effective_notes is None and source_url:
        effective_notes = {"source_url": source_url, "entries": []}

    notes_md = format_release_notes_markdown(effective_notes, fallback_version=new_version)
    new_block = "\n".join(
        [
            "<details open>",
            f"<summary><code>{previous_pr_version}</code> → <code>{new_version}</code> ({ts})</summary>",
            "",
            notes_md,
            "",
            "</details>",
        ]
    )

    previous_block = extract_history_block(existing_body)
    if previous_block:
        history_block = f"{new_block}\n\n{collapse_open_details(previous_block)}"
    else:
        history_block = new_block

    sources_block = "\n".join(format_sources(manifest))
    metadata_lines = [
        f"## {package} update",
        "",
        f"- Base (`main`) version: `{main_version}`",
        f"- Latest PR version: `{new_version}` (`{main_version}` → `{new_version}`)",
    ]
    if source_url:
        metadata_lines.append(f"- Official changelog: {source_url}")
    metadata_lines.extend(
        [
            "- Official sources and SHA256:",
            sources_block,
            (
                "- Verification: official release metadata matched downloaded artifacts; "
                "archive/signature checks, manifest validation, unit tests, "
                "Windows install/command/path/uninstall, and a real upgrade from "
                f"`{main_version}` passed."
            ),
            "",
            "### Release Notes & Iteration History",
            HISTORY_START,
            history_block,
            HISTORY_END,
            "",
            "This PR is for manual review and is not auto-merged.",
        ]
    )
    return "\n".join(metadata_lines) + "\n"


def render_iteration_comment(
    package: str,
    manifest: dict[str, Any],
    main_version: str,
    previous_pr_version: str,
    owner: str,
    release_notes: dict[str, Any] | None = None,
) -> str:
    """Render an @mention PR comment with inline release notes for email notifications."""
    new_version = str(manifest["version"])
    source_url = _resolve_source_url(package, release_notes)
    effective_notes = release_notes
    if effective_notes is None and source_url:
        effective_notes = {"source_url": source_url, "entries": []}
    notes_md = format_release_notes_markdown(effective_notes, fallback_version=new_version)

    sources_block = "\n".join(format_sources(manifest))
    lines = [
        f"@{owner} New upstream version verified and appended to this PR:",
        "",
        f"- Package: `{package}`",
        f"- Iteration: `{previous_pr_version}` → `{new_version}` (base `main`: `{main_version}`)",
        "- Official sources and SHA256:",
        sources_block,
        (
            "- Verification: official release metadata matched downloaded artifacts; "
            "archive/signature checks, manifest validation, unit tests, "
            "Windows install/command/path/uninstall, and a real upgrade from "
            f"`{main_version}` passed."
        ),
        "",
        "### Release Notes",
        "",
        notes_md,
    ]
    return "\n".join(lines) + "\n"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, help="Path to updated manifest JSON")
    parser.add_argument("--package", required=True, help="Scoop package name")
    parser.add_argument("--main-version", required=True, help="Version currently on base branch")
    parser.add_argument("--previous-pr-version", required=True, help="Previous version before this iteration")
    parser.add_argument("--owner", required=True, help="GitHub username to mention on iteration")
    parser.add_argument("--existing-body-file", help="Optional path to existing PR body markdown")
    parser.add_argument("--output-body", required=True, help="Output path for rendered PR body")
    parser.add_argument("--output-comment", help="Optional output path for iteration PR comment")
    parser.add_argument(
        "--fetch-notes",
        action="store_true",
        help="Best-effort fetch of official release notes for this iteration",
    )
    parser.add_argument(
        "--release-notes-file",
        help="Optional pre-fetched release notes JSON file (overrides --fetch-notes)",
    )
    return parser.parse_args()


def _resolve_release_notes(
    args: argparse.Namespace,
    new_version: str,
) -> dict[str, Any] | None:
    if args.release_notes_file:
        notes_path = Path(args.release_notes_file)
        if notes_path.is_file():
            return json.loads(notes_path.read_text(encoding="utf-8"))
    if args.fetch_notes:
        try:
            fetcher = _load_notes_fetcher()
            return fetcher.fetch_release_notes(
                args.package,
                args.previous_pr_version,
                new_version,
            )
        except Exception:
            return None
    return None


def main() -> int:
    args = parse_args()
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    existing_body = None
    if args.existing_body_file:
        existing_path = Path(args.existing_body_file)
        if existing_path.is_file():
            existing_body = existing_path.read_text(encoding="utf-8")

    release_notes = _resolve_release_notes(args, str(manifest["version"]))
    body = render_pr_body(
        package=args.package,
        manifest=manifest,
        main_version=args.main_version,
        previous_pr_version=args.previous_pr_version,
        existing_body=existing_body,
        release_notes=release_notes,
    )
    Path(args.output_body).write_text(body, encoding="utf-8")

    if args.output_comment:
        comment = render_iteration_comment(
            package=args.package,
            manifest=manifest,
            main_version=args.main_version,
            previous_pr_version=args.previous_pr_version,
            owner=args.owner,
            release_notes=release_notes,
        )
        Path(args.output_comment).write_text(comment, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
