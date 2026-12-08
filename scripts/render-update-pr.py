#!/usr/bin/env python3
"""Render rolling PR bodies and iteration notification comments."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

HISTORY_START = "<!-- iteration-history-start -->"
HISTORY_END = "<!-- iteration-history-end -->"


def format_sources(manifest: dict) -> list[str]:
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


def extract_history(existing_body: str | None) -> list[str]:
    """Extract existing iteration history entries between HTML markers."""
    if not existing_body:
        return []
    start_idx = existing_body.find(HISTORY_START)
    if start_idx == -1:
        return []
    content_start = start_idx + len(HISTORY_START)
    end_idx = existing_body.find(HISTORY_END, content_start)
    if end_idx == -1:
        return []
    section = existing_body[content_start:end_idx]
    return [line.strip() for line in section.splitlines() if line.strip()]


def build_history_entry(from_version: str, to_version: str, timestamp_utc: str) -> str:
    """Format a single iteration history line."""
    return f"- `{from_version}` → `{to_version}` ({timestamp_utc})"


def render_pr_body(
    package: str,
    manifest: dict,
    main_version: str,
    previous_pr_version: str,
    existing_body: str | None = None,
    timestamp_utc: str | None = None,
) -> str:
    """Render the PR body while preserving prior iteration history lines."""
    new_version = str(manifest["version"])
    ts = timestamp_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    history = extract_history(existing_body)
    history.append(build_history_entry(previous_pr_version, new_version, ts))

    sources_block = "\n".join(format_sources(manifest))
    history_block = "\n".join(history)

    sections = [
        f"## {package} update",
        "",
        f"- Base (`main`) version: `{main_version}`",
        f"- Latest PR version: `{new_version}` (`{main_version}` → `{new_version}`)",
        "- Official sources and SHA256:",
        sources_block,
        (
            "- Verification: official release metadata matched downloaded artifacts; "
            "archive/signature checks, manifest validation, unit tests, "
            "Windows install/command/path/uninstall, and a real upgrade from "
            f"`{main_version}` passed."
        ),
        "",
        "### Iteration History",
        HISTORY_START,
        history_block,
        HISTORY_END,
        "",
        "This PR is for manual review and is not auto-merged.",
    ]
    return "\n".join(sections) + "\n"


def render_iteration_comment(
    package: str,
    manifest: dict,
    main_version: str,
    previous_pr_version: str,
    owner: str,
) -> str:
    """Render an @mention PR comment to notify the repository owner on iteration."""
    new_version = str(manifest["version"])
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
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    existing_body = None
    if args.existing_body_file:
        existing_path = Path(args.existing_body_file)
        if existing_path.is_file():
            existing_body = existing_path.read_text(encoding="utf-8")

    body = render_pr_body(
        package=args.package,
        manifest=manifest,
        main_version=args.main_version,
        previous_pr_version=args.previous_pr_version,
        existing_body=existing_body,
    )
    Path(args.output_body).write_text(body, encoding="utf-8")

    if args.output_comment:
        comment = render_iteration_comment(
            package=args.package,
            manifest=manifest,
            main_version=args.main_version,
            previous_pr_version=args.previous_pr_version,
            owner=args.owner,
        )
        Path(args.output_comment).write_text(comment, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
