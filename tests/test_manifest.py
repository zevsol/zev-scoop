import importlib.util
import json
import tempfile
import unittest
import urllib.error
import zipfile
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("validate_manifest", ROOT / "scripts" / "validate-manifest.py")
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)
UPDATE_SPEC = importlib.util.spec_from_file_location("update_qoder", ROOT / "scripts" / "update-qoder.py")
updater = importlib.util.module_from_spec(UPDATE_SPEC)
UPDATE_SPEC.loader.exec_module(updater)
CN_SPEC = importlib.util.spec_from_file_location("update_qoder_cn", ROOT / "scripts" / "update-qoder-cn-cli.py")
cn_updater = importlib.util.module_from_spec(CN_SPEC)
CN_SPEC.loader.exec_module(cn_updater)
AGY_SPEC = importlib.util.spec_from_file_location("update_antigravity", ROOT / "scripts" / "update-antigravity-cli.py")
agy_updater = importlib.util.module_from_spec(AGY_SPEC)
AGY_SPEC.loader.exec_module(agy_updater)
IDE_SPEC = importlib.util.spec_from_file_location("update_antigravity_ide", ROOT / "scripts" / "update-antigravity-ide.py")
ide_updater = importlib.util.module_from_spec(IDE_SPEC)
IDE_SPEC.loader.exec_module(ide_updater)
RENDER_SPEC = importlib.util.spec_from_file_location("render_update_pr", ROOT / "scripts" / "render-update-pr.py")
pr_renderer = importlib.util.module_from_spec(RENDER_SPEC)
RENDER_SPEC.loader.exec_module(pr_renderer)
NOTES_SPEC = importlib.util.spec_from_file_location("fetch_release_notes", ROOT / "scripts" / "fetch-release-notes.py")
notes_fetcher = importlib.util.module_from_spec(NOTES_SPEC)
NOTES_SPEC.loader.exec_module(notes_fetcher)


class ManifestTests(unittest.TestCase):
    def test_checked_in_manifest_passes(self):
        self.assertEqual([], validator.validate(ROOT / "bucket" / "qoder-cli.json"))

    def test_all_checked_in_manifests_pass_package_rules(self):
        for manifest in (ROOT / "bucket").glob("*.json"):
            with self.subTest(manifest=manifest.name):
                self.assertEqual([], validator.validate(manifest))

    def test_hash_must_be_sha256(self):
        manifest = json.loads((ROOT / "bucket" / "qoder-cli.json").read_text(encoding="utf-8"))
        manifest["architecture"]["64bit"]["hash"] = "bad"
        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory) / "qoder-cli.json"
            candidate.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertIn("architecture.64bit.hash must be a 64-character SHA256", validator.validate(candidate))


class UpdaterTests(unittest.TestCase):
    def test_qoder_cn_archive_layout_and_path_safety(self):
        with tempfile.TemporaryDirectory() as directory:
            archive_path = Path(directory) / "qoder.zip"
            expected = {"qoderclicn.exe", "LICENSE", "NOTICE", "PDF-THIRD-PARTY-NOTICES.txt", "THIRD-PARTY-LICENSES"}
            with zipfile.ZipFile(archive_path, "w") as archive:
                for member in expected:
                    archive.writestr(member, b"content")
            self.assertEqual(expected, set(cn_updater.validate_archive(archive_path)))
            for bad_member in ("../outside.txt", "docs/LICENSE", "LICENSE.exe", "NOTICE.dll", "unexpected.dll"):
                with zipfile.ZipFile(archive_path, "w") as archive:
                    archive.writestr("qoderclicn.exe", b"binary")
                    archive.writestr(bad_member, b"bad")
                with self.assertRaises(cn_updater.UpdateError):
                    cn_updater.validate_archive(archive_path)

    def test_antigravity_archive_requires_expected_executable_and_safe_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            archive_path = Path(directory) / "agy.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("antigravity.exe", b"binary")
            self.assertEqual(["antigravity.exe"], agy_updater.validate_archive(archive_path))
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("C:/outside.txt", b"unsafe")
                archive.writestr("antigravity.exe", b"binary")
            with self.assertRaises(agy_updater.UpdateError):
                agy_updater.validate_archive(archive_path)

    def test_selects_only_the_standard_official_x64_artifact(self):
        expected = "a" * 64
        channel = {
            "latest": "1.2.3",
            "files": [
                {"os": "windows", "arch": "amd64", "variant": "legacy", "url": "https://qoder-ide.oss-accelerate.aliyuncs.com/qodercli/releases/1.2.3/legacy.zip", "sha256": expected},
                {"os": "windows", "arch": "arm64", "url": "https://qoder-ide.oss-accelerate.aliyuncs.com/qodercli/releases/1.2.3/arm.zip", "sha256": expected},
                {"os": "windows", "arch": "amd64", "variant": "standard", "url": "https://qoder-ide.oss-accelerate.aliyuncs.com/qodercli/releases/1.2.3/qodercli-windows-x64.zip", "sha256": expected},
            ],
        }
        self.assertEqual(
            {"url": channel["files"][2]["url"], "hash": expected},
            updater.select_windows_x64(channel),
        )

    def test_rejects_unofficial_artifact_host(self):
        channel = {
            "latest": "1.2.3",
            "files": [{"os": "windows", "arch": "amd64", "url": "https://example.com/qodercli/releases/1.2.3/qodercli-windows-x64.zip", "sha256": "a" * 64}],
        }
        with self.assertRaises(updater.UpdateError):
            updater.select_windows_x64(channel)

    def test_failed_download_does_not_change_manifest(self):
        original = json.loads((ROOT / "bucket" / "qoder-cli.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qoder.json"
            path.write_text(json.dumps(original), encoding="utf-8")
            before = path.read_bytes()
            with (
                mock.patch.object(updater, "MANIFEST", path),
                mock.patch.object(updater, "load_channel", return_value={"latest": "9.9.9"}),
                mock.patch.object(updater, "select_windows_x64", return_value={"url": "https://official.invalid/package.zip", "hash": "a" * 64}),
                mock.patch.object(updater, "download_and_verify", side_effect=updater.UpdateError("checksum mismatch")),
            ):
                with self.assertRaises(updater.UpdateError):
                    updater.update()
            self.assertEqual(before, path.read_bytes())

    def test_url_must_match_official_host_and_version(self):
        manifest = json.loads((ROOT / "bucket" / "qoder-cli.json").read_text(encoding="utf-8"))
        manifest["architecture"]["64bit"]["url"] = "https://example.com/qoder.zip"
        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory) / "qoder-cli.json"
            candidate.write_text(json.dumps(manifest), encoding="utf-8")
            errors = validator.validate(candidate)
            self.assertTrue(any("official HTTPS host" in error for error in errors))

    def test_qoder_cn_selects_versioned_official_windows_artifact(self):
        digest = "b" * 64
        feed = {"latest": "2.3.4", "files": [
            {"os": "windows", "arch": "arm64", "variant": "standard", "url": "https://static.qoder.com.cn/qoder-cli-cn/releases/2.3.4/arm.zip", "sha256": digest},
            {"os": "windows", "arch": "amd64", "variant": "standard", "url": "https://static.qoder.com.cn/qoder-cli-cn/releases/2.3.4/qoderclicn-windows-x64.zip", "sha256": digest},
        ]}
        self.assertEqual(
            {"url": feed["files"][1]["url"], "hash": digest},
            cn_updater.select_windows_x64(feed),
        )

    def test_antigravity_selects_both_official_release_assets_and_digests(self):
        release = {"tag_name": "3.2.1", "draft": False, "prerelease": False, "assets": [
            {"id": 101, "url": "https://api.github.com/repos/google-antigravity/antigravity-cli/releases/assets/101", "name": "agy_cli_windows_x64.zip", "browser_download_url": "https://github.com/google-antigravity/antigravity-cli/releases/download/3.2.1/agy_cli_windows_x64.zip", "digest": "sha256:" + "c" * 64},
            {"id": 202, "url": "https://api.github.com/repos/google-antigravity/antigravity-cli/releases/assets/202", "name": "agy_cli_windows_arm64.zip", "browser_download_url": "https://github.com/google-antigravity/antigravity-cli/releases/download/3.2.1/agy_cli_windows_arm64.zip", "digest": "sha256:" + "d" * 64},
        ]}
        assets = agy_updater.select_assets(release)
        self.assertEqual("c" * 64, assets["64bit"]["hash"])
        self.assertEqual("d" * 64, assets["arm64"]["hash"])

    def test_qoder_archive_allows_licenses_and_rejects_unsafe_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            archive_path = Path(directory) / "qoder.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("qodercli.exe", b"binary")
            self.assertEqual(["qodercli.exe"], updater.validate_archive(archive_path))
            expected = {"qodercli.exe", "LICENSE", "NOTICE", "PDF-THIRD-PARTY-NOTICES.txt", "THIRD-PARTY-LICENSES"}
            with zipfile.ZipFile(archive_path, "w") as archive:
                for member in expected:
                    archive.writestr(member, b"content")
            self.assertEqual(expected, set(updater.validate_archive(archive_path)))
            for bad_member in ("../escape.txt", "docs/LICENSE", "LICENSE.exe", "NOTICE.dll", "unexpected.dll"):
                with zipfile.ZipFile(archive_path, "w") as archive:
                    archive.writestr("qodercli.exe", b"binary")
                    archive.writestr(bad_member, b"bad")
                with self.assertRaises(updater.UpdateError):
                    updater.validate_archive(archive_path)

    def test_antigravity_ide_parses_matching_official_urls(self):
        html = (
            '<a href="https://edgedl.me.gvt1.com/edgedl/release2/j0qc3/antigravity/stable/2.9.1-123456/windows-x64/Antigravity%20IDE.exe">x64</a>'
            '<a href="https://edgedl.me.gvt1.com/edgedl/release2/j0qc3/antigravity/stable/2.9.1-123456/windows-arm64/Antigravity%20IDE.exe">arm64</a>'
        )
        parsed = ide_updater.parse_download_page(html)
        self.assertEqual("2.9.1", parsed["version"])
        self.assertEqual("123456", parsed["build"])
        self.assertIn("windows-x64", parsed["architecture"]["64bit"])
        self.assertIn("windows-arm64", parsed["architecture"]["arm64"])

    def test_antigravity_ide_rejects_mismatched_builds_or_missing_arch(self):
        mismatched = (
            'https://edgedl.me.gvt1.com/edgedl/release2/j0qc3/antigravity/stable/2.9.1-111/windows-x64/Antigravity%20IDE.exe '
            'https://edgedl.me.gvt1.com/edgedl/release2/j0qc3/antigravity/stable/2.9.1-222/windows-arm64/Antigravity%20IDE.exe'
        )
        with self.assertRaises(ide_updater.UpdateError):
            ide_updater.parse_download_page(mismatched)
        missing_arm64 = (
            'https://edgedl.me.gvt1.com/edgedl/release2/j0qc3/antigravity/stable/2.9.1-111/windows-x64/Antigravity%20IDE.exe'
        )
        with self.assertRaises(ide_updater.UpdateError):
            ide_updater.parse_download_page(missing_arm64)

    def test_cmd_wrappers_use_setlocal(self):
        for pkg in ("antigravity-cli.json", "qoder-cn-cli.json"):
            data = json.loads((ROOT / "bucket" / pkg).read_text(encoding="utf-8"))
            self.assertIn("setlocal", "\n".join(data["pre_install"]))


class FetchReleaseNotesTests(unittest.TestCase):
    def test_antigravity_cli_multi_version_range_filters_drafts_and_sorts_desc(self):
        releases = [
            {
                "tag_name": "1.5.21",
                "draft": False,
                "prerelease": False,
                "published_at": "2026-12-01T00:00:00Z",
                "html_url": "https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.21",
                "body": "- Old version item",
            },
            {
                "tag_name": "1.5.23",
                "draft": False,
                "prerelease": False,
                "published_at": "2026-12-03T10:00:00Z",
                "html_url": "https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.23",
                "body": "- Middle release fix\n  wrapped line",
            },
            {
                "tag_name": "1.5.24",
                "draft": False,
                "prerelease": True,
                "published_at": "2026-12-04T00:00:00Z",
                "html_url": "https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.24",
                "body": "- Prerelease should be skipped",
            },
            {
                "tag_name": "1.5.25",
                "draft": False,
                "prerelease": False,
                "published_at": "2026-12-05T12:00:00Z",
                "html_url": "https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.25",
                "body": "### Highlights\n- Added Kitty passthrough\n* Fixed `agy` permissions",
            },
            {
                "tag_name": "1.5.26",
                "draft": True,
                "prerelease": False,
                "published_at": "2026-12-06T00:00:00Z",
                "html_url": "https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.26",
                "body": "- Draft should be skipped",
            },
        ]
        entries = notes_fetcher.parse_antigravity_cli_releases(releases, "1.5.21", "1.5.25")
        self.assertEqual(["1.5.25", "1.5.23"], [entry["version"] for entry in entries])
        self.assertEqual("2026-12-05", entries[0]["date"])
        self.assertEqual("Highlights", entries[0]["sections"][0]["title"])
        self.assertEqual(
            ["Added Kitty passthrough", "Fixed `agy` permissions"],
            entries[0]["sections"][0]["items"],
        )
        self.assertEqual(["Middle release fix wrapped line"], entries[1]["sections"][0]["items"])

    def test_antigravity_ide_parses_only_rel_ide_and_converts_inline_markdown(self):
        html_fixture = """
        <article class="rn-row release-entry" id="rel-hub-2.10.0">
          <time class="rn-date-text">August 24, 2026</time>
          <div class="rn-card">
            <h3 class="rn-headline">Hub Headline Should Be Ignored</h3>
            <div class="rn-summary"><p>Wrong product</p></div>
          </div>
        </article>
        <article class="rn-row release-entry" id="rel-ide-2.10.0">
          <time class="rn-date-text">December 4, 2026</time>
          <div class="rn-card">
            <h3 class="rn-headline">Download Logs &amp; Chat Fixes</h3>
            <div class="rn-summary"><p>Adds <strong>Logs</strong> and <code>Ctrl+Enter</code>.</p></div>
            <div class="rn-categories">
              <details class="rn-accordion" data-item-title="Improvements">
                <summary class="rn-accordion-summary"><span class="rn-cat-title">Improvements<span class="rn-count">(1)</span></span></summary>
                <ul class="rn-list"><li class="rn-item">Added <code>Ctrl+Enter</code> send option.</li></ul>
              </details>
              <details class="rn-accordion" data-item-title="Bug Fixes">
                <summary class="rn-accordion-summary"><span class="rn-cat-title">Bug Fixes<span class="rn-count">(1)</span></span></summary>
                <ul class="rn-list"><li class="rn-item">Fixed inline diff rendering.</li></ul>
              </details>
            </div>
          </div>
        </article>
        <article class="rn-row release-entry" id="rel-ide-2.9.0">
          <time class="rn-date-text">November 1, 2026</time>
          <div class="rn-card"><h3 class="rn-headline">Older IDE</h3></div>
        </article>
        """
        entries = notes_fetcher.parse_antigravity_ide_html(html_fixture, "2.9.0", "2.10.0")
        self.assertEqual(1, len(entries))
        entry = entries[0]
        self.assertEqual("2.10.0", entry["version"])
        self.assertEqual("December 4, 2026", entry["date"])
        self.assertEqual("https://antigravity.google/docs/changelog/#rel-ide-2.10.0", entry["url"])
        self.assertEqual("Download Logs & Chat Fixes", entry["headline"])
        self.assertEqual("Adds **Logs** and `Ctrl+Enter`.", entry["summary"])
        self.assertEqual(
            [
                {"title": "Improvements", "items": ["Added `Ctrl+Enter` send option."]},
                {"title": "Bug Fixes", "items": ["Fixed inline diff rendering."]},
            ],
            entry["sections"],
        )

    def test_qoder_cli_and_cn_parse_multi_version_range(self):
        en_html = """
        <main>
          <a id="1.1.107" style="display:block"></a>
          <div class="update">
            <div data-component-part="update-label">December 7, 2026</div>
            <div data-component-part="update-content">
              <h3>More Stable Sessions</h3>
              <ul><li>Auto-continue on output limit</li><li>Fixed <code>json</code> frame output</li></ul>
            </div>
          </div>
          <a id="1.1.106" style="display:block"></a>
          <div class="update">
            <div data-component-part="update-label">December 4, 2026</div>
            <div data-component-part="update-content">
              <h3>Context Limits</h3>
              <ul><li>Added <code>AGENTS.md</code> size limits</li></ul>
            </div>
          </div>
          <a id="1.1.105" style="display:block"></a>
          <div class="update"><div data-component-part="update-label">December 3, 2026</div></div>
        </main>
        """
        en_entries = notes_fetcher.parse_qoder_cli_html(
            en_html, "1.1.105", "1.1.107", "https://changelog.qoder.com/cli"
        )
        self.assertEqual(["1.1.107", "1.1.106"], [e["version"] for e in en_entries])
        self.assertEqual("More Stable Sessions", en_entries[0]["headline"])
        self.assertEqual(
            ["Auto-continue on output limit", "Fixed `json` frame output"],
            en_entries[0]["sections"][0]["items"],
        )

        cn_html = """
        <main>
          <a id="1.1.107" style="display:block"></a>
          <div class="update">
            <div data-component-part="update-label">2026年12月7日</div>
            <div data-component-part="update-content">
              <h3>会话更稳定，长任务输出更顺畅</h3>
              <ul><li>模型输出达到长度限制时自动续写</li></ul>
            </div>
          </div>
          <a id="1.1.106" style="display:block"></a>
          <div class="update">
            <div data-component-part="update-label">2026年12月4日</div>
            <div data-component-part="update-content">
              <h3>上下文加载限制与稳定性修复</h3>
              <ul><li>修复会话中频繁执行 Bash 命令的内存泄漏问题</li></ul>
            </div>
          </div>
        </main>
        """
        cn_entries = notes_fetcher.parse_qoder_cli_html(
            cn_html, "1.1.105", "1.1.107", "https://changelog.qoder.cn/cli"
        )
        self.assertEqual(["1.1.107", "1.1.106"], [e["version"] for e in cn_entries])
        self.assertEqual("2026年12月7日", cn_entries[0]["date"])
        self.assertEqual("会话更稳定，长任务输出更顺畅", cn_entries[0]["headline"])

    def test_best_effort_failure_returns_empty_entries_and_warning(self):
        with mock.patch.object(
            notes_fetcher.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError("network down"),
        ):
            result = notes_fetcher.fetch_release_notes("qoder-cli", "1.1.99", "1.1.107")
        self.assertEqual([], result["entries"])
        self.assertIn("network down", result["warning"])
        self.assertEqual("https://changelog.qoder.com/cli", result["source_url"])

    def test_cap_sections_truncates_excessive_items(self):
        raw_sections = [
            {"title": "Changes", "items": [f"Item {i}" for i in range(15)]},
            {"title": "Fixes", "items": ["Fix 1", "Fix 2"]},
        ]
        capped, truncated = notes_fetcher.cap_sections(
            raw_sections, max_items_per_section=5, max_total_items=6, max_chars=2000
        )
        self.assertTrue(truncated)
        self.assertEqual(5, len(capped[0]["items"]))
        self.assertEqual(1, len(capped[1]["items"]))


class RenderUpdatePrTests(unittest.TestCase):
    def _sample_manifest(self, version: str) -> dict:
        return {
            "version": version,
            "architecture": {
                "64bit": {
                    "url": f"https://example.invalid/pkg-{version}-x64.zip",
                    "hash": "a" * 64,
                },
                "arm64": {
                    "url": f"https://example.invalid/pkg-{version}-arm64.zip",
                    "hash": "b" * 64,
                },
            },
        }

    def _sample_notes(self, package: str, version: str, item: str) -> dict:
        return {
            "package": package,
            "source_url": f"https://example.invalid/{package}/changelog",
            "entries": [
                {
                    "version": version,
                    "date": "2026-12-08",
                    "url": f"https://example.invalid/{package}/changelog#{version}",
                    "headline": f"Release {version}",
                    "summary": "",
                    "sections": [{"title": "Improvements", "items": [item]}],
                    "truncated": False,
                }
            ],
            "warning": None,
        }

    def test_initial_pr_body_includes_expanded_details_and_notes(self):
        notes = self._sample_notes("antigravity-cli", "1.5.25", "Added Kitty graphics passthrough")
        body = pr_renderer.render_pr_body(
            package="antigravity-cli",
            manifest=self._sample_manifest("1.5.25"),
            main_version="1.5.21",
            previous_pr_version="1.5.21",
            timestamp_utc="2026-12-08T04:00:00Z",
            release_notes=notes,
        )
        self.assertIn("## antigravity-cli update", body)
        self.assertIn("https://example.invalid/pkg-1.5.25-x64.zip", body)
        self.assertIn("<details open>", body)
        self.assertIn("<summary><code>1.5.21</code> → <code>1.5.25</code> (2026-12-08T04:00:00Z)</summary>", body)
        self.assertIn("#### `1.5.25` (2026-12-08) · [Changelog](https://example.invalid/antigravity-cli/changelog#1.5.25)", body)
        self.assertIn("- Added Kitty graphics passthrough", body)

    def test_incremental_pr_body_prepends_new_and_collapses_previous_details(self):
        first_notes = self._sample_notes("qoder-cli", "1.1.107", "First release note")
        first_body = pr_renderer.render_pr_body(
            package="qoder-cli",
            manifest=self._sample_manifest("1.1.107"),
            main_version="1.1.99",
            previous_pr_version="1.1.99",
            timestamp_utc="2026-12-08T04:00:00Z",
            release_notes=first_notes,
        )
        second_notes = self._sample_notes("qoder-cli", "1.1.108", "Second release note")
        second_body = pr_renderer.render_pr_body(
            package="qoder-cli",
            manifest=self._sample_manifest("1.1.108"),
            main_version="1.1.99",
            previous_pr_version="1.1.107",
            existing_body=first_body,
            timestamp_utc="2026-12-09T03:23:00Z",
            release_notes=second_notes,
        )
        self.assertEqual(1, second_body.count("<details open>"))
        self.assertEqual(1, second_body.count("<details>"))
        self.assertIn("- Second release note", second_body)
        self.assertIn("- First release note", second_body)
        self.assertLess(second_body.index("1.1.107</code> → <code>1.1.108"), second_body.index("1.1.99</code> → <code>1.1.107"))

    def test_legacy_history_and_missing_markers_handled_gracefully(self):
        legacy_body = "\n".join(
            [
                "<!-- iteration-history-start -->",
                "- `1.1.99` → `1.1.107` (2026-12-08T04:00:00Z)",
                "<!-- iteration-history-end -->",
            ]
        )
        updated = pr_renderer.render_pr_body(
            package="qoder-cn-cli",
            manifest=self._sample_manifest("1.1.108"),
            main_version="1.1.99",
            previous_pr_version="1.1.107",
            existing_body=legacy_body,
            timestamp_utc="2026-12-09T03:41:00Z",
        )
        self.assertIn("<details open>", updated)
        self.assertIn("- `1.1.99` → `1.1.107` (2026-12-08T04:00:00Z)", updated)

        no_markers = pr_renderer.render_pr_body(
            package="qoder-cn-cli",
            manifest=self._sample_manifest("1.1.108"),
            main_version="1.1.99",
            previous_pr_version="1.1.107",
            existing_body="Legacy PR body without markers",
            timestamp_utc="2026-12-09T03:41:00Z",
        )
        self.assertNotIn("Legacy PR body without markers", no_markers)
        self.assertIn("<code>1.1.107</code>", no_markers)

    def test_empty_release_notes_renders_best_effort_fallback(self):
        body = pr_renderer.render_pr_body(
            package="qoder-cli",
            manifest=self._sample_manifest("1.1.108"),
            main_version="1.1.99",
            previous_pr_version="1.1.107",
            timestamp_utc="2026-12-09T03:23:00Z",
            release_notes={"source_url": "https://changelog.qoder.com/cli", "entries": []},
        )
        self.assertIn("Official release notes for `1.1.108` were not available at update time", body)
        self.assertIn("https://changelog.qoder.com/cli", body)

    def test_iteration_comment_mentions_owner_and_inlines_release_notes(self):
        notes = self._sample_notes("antigravity-ide", "2.11.0", "Improved terminal tabs")
        comment = pr_renderer.render_iteration_comment(
            package="antigravity-ide",
            manifest=self._sample_manifest("2.11.0"),
            main_version="2.9.0",
            previous_pr_version="2.10.0",
            owner="zevsol",
            release_notes=notes,
        )
        self.assertTrue(comment.startswith("@zevsol "))
        self.assertIn("`2.10.0` → `2.11.0`", comment)
        self.assertIn("base `main`: `2.9.0`", comment)
        self.assertIn("### Release Notes", comment)
        self.assertIn("- Improved terminal tabs", comment)
        self.assertNotIn("<details", comment)


if __name__ == "__main__":
    unittest.main()
