"""Regression tests for tracked paths in scripts/search.sh."""

import subprocess
import tempfile
import unittest
from pathlib import Path

SEARCH = Path(__file__).resolve().parents[1] / "scripts" / "search.sh"


class SearchTest(unittest.TestCase):
    def test_matching_paths(self):
        for name in (
            "café.md",
            "2026-12-29T12:00.md",
            " -note.md",
            "-flag.md",
            "[draft].md",
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                subprocess.run(["git", "init", "-q"], cwd=root, check=True)
                subprocess.run(
                    ["git", "config", "core.quotePath", "true"], cwd=root, check=True
                )
                (root / name).write_text("before\nneedle: here\nafter\nignored\n")
                subprocess.run(["git", "add", "--", name], cwd=root, check=True)
                result = subprocess.run(
                    ["bash", str(SEARCH), "needle", "1"],
                    cwd=root,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(result.stderr, "")
                self.assertEqual(
                    result.stdout,
                    f"```{name}:1-3\nbefore\nneedle: here\nafter\n```\n\n",
                )

    def test_binary_file_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            (root / "a.bin").write_bytes(b"needle\x00binary")
            (root / "z.md").write_text("needle\n")
            subprocess.run(["git", "add", "--", "a.bin", "z.md"], cwd=root, check=True)
            result = subprocess.run(
                ["bash", str(SEARCH), "needle"],
                cwd=root,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            self.assertEqual(result.stdout, "```z.md:1\nneedle\n```\n\n")
