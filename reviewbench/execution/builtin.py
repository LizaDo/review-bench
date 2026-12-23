"""Built-in reviewers that need no model: rule sets and static scanners.

Each returns findings in the common format. They are deterministic, so they run once in every mode.

Finding = {"file", "line", "category", "severity" (1-5), "message"}

A reviewer "raises an alarm" on a case when it returns a finding with severity >= ALARM_SEVERITY.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
import subprocess
import tempfile
from pathlib import Path, PurePath

ALARM_SEVERITY = 3
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


class SkipTool(Exception):
    """The reviewer cannot run in this environment (for example, no API key)."""


def added_lines(diff: str) -> dict[str, set[int]]:
    """Line numbers (in the new file) that the change added, per file."""
    result: dict[str, set[int]] = {}
    path, line_no = None, 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
            result.setdefault(path, set()) if path else None
        elif line.startswith("@@"):
            m = HUNK_RE.match(line)
            line_no = int(m.group(1)) if m else 0
        elif path and line.startswith("+"):
            result[path].add(line_no)
            line_no += 1
        elif path and not line.startswith("-"):
            line_no += 1
    return result


def diff_stats(diff: str) -> dict:
    """Added/removed lines in non-test Django code, plus the removed lines themselves."""
    stats = {"added": 0, "removed": 0, "removed_lines": [], "files": {}}    # files in the order of the diff
    path = None
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            path = line.split(" b/", 1)[-1]
        elif line.startswith(("+++", "---")):
            continue
        elif path and path.startswith("django/") and path.endswith(".py"):
            stats["files"][path] = True
            if line.startswith("+"):
                stats["added"] += 1
            elif line.startswith("-"):
                stats["removed"] += 1
                stats["removed_lines"].append(line[1:].strip())
    return stats


def _call(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        raise SkipTool(f"{cmd[0]} is not installed") from None


def _relative(path: PurePath, folder: PurePath) -> str:
    """Path as git writes it, with forward slashes, so findings match the diff on Windows too."""
    return path.relative_to(folder).as_posix()


class Tool:
    name = "tool"

    def settings(self) -> dict:
        return {}

    def review(self, case: dict) -> dict:
        """Return {"findings": [...], "cost_usd": float}."""
        raise NotImplementedError


class _ScannerTool(Tool):
    """Runs a static scanner on the files as they were after the change; keeps added lines only."""

    def _scan(self, folder: Path) -> list[dict]:
        raise NotImplementedError

    def review(self, case: dict) -> dict:
        if not case["files_after"]:
            return {"findings": [], "cost_usd": 0.0}
        added = added_lines(case["diff"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for path, text in case["files_after"].items():
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8", newline="\n")
            raw = self._scan(root)
        findings = [f for f in raw if f["line"] in added.get(f["file"], set())]
        return {"findings": findings, "cost_usd": 0.0}


class Ruff(_ScannerTool):
    """Fast linter; stands in for a commercial static-analysis product."""

    name = "ruff-linter"
    SEVERITY = {"F": 4, "B": 3, "PLE": 4}

    def settings(self) -> dict:
        return {"select": "E9,F,B,PLE,W6"}

    def _scan(self, folder: Path) -> list[dict]:
        proc = _call(
            ["ruff", "check", "--isolated", "--output-format", "json", "--exit-zero",
             "--select", self.settings()["select"], str(folder)])
        out = []
        for item in json.loads(proc.stdout or "[]"):
            code = item.get("code") or ""
            prefix = "PLE" if code.startswith("PLE") else code[:1]
            out.append({
                "file": _relative(Path(item["filename"]), folder),
                "line": item["location"]["row"], "category": code,
                "severity": self.SEVERITY.get(prefix, 1), "message": item["message"],
            })
        return out


class Bandit(_ScannerTool):
    """Security scanner; stands in for a commercial security-review product."""

    name = "bandit-security"
    SEVERITY = {"HIGH": 4, "MEDIUM": 3, "LOW": 2}

    def _scan(self, folder: Path) -> list[dict]:
        proc = _call(["bandit", "-q", "-r", "-f", "json", str(folder)])
        try:
            results = json.loads(proc.stdout).get("results", [])
        except json.JSONDecodeError:
            results = []
        return [{
            "file": _relative(Path(r["filename"]), folder), "line": r["line_number"],
            "category": r["test_id"], "severity": self.SEVERITY.get(r["issue_severity"], 2),
            "message": r["issue_text"],
        } for r in results]


class RiskRulesV1(Tool):
    """An engineer's own configuration, version 1 (the baseline).

    Rules were written before looking at any results, from general reviewing experience.
    """

    name = "risk-rules"

    def settings(self) -> dict:
        return {"version": 1, "large_change": 150, "big_removal": 20,
                "core_paths": ["django/db/models/sql/", "django/db/models/query.py",
                               "django/db/models/expressions.py"]}

    def rules(self, case: dict, s: dict) -> list[dict]:
        cfg = self.settings()
        found = []
        core = [f for f in s["files"] if any(f.startswith(p) for p in cfg["core_paths"])]
        if core:
            found.append({"file": core[0], "line": None, "category": "core-orm",
                          "severity": 3, "message": "Changes ORM query generation."})
        if s["added"] + s["removed"] > cfg["large_change"]:
            found.append({"file": None, "line": None, "category": "large-change",
                          "severity": 3, "message": "Large change, hard to review."})
        if s["removed"] > cfg["big_removal"]:
            found.append({"file": None, "line": None, "category": "removed-logic",
                          "severity": 2, "message": "Removes a lot of existing code."})
        if any(line.startswith(("def ", "async def ")) for line in s["removed_lines"]):
            found.append({"file": None, "line": None, "category": "signature",
                          "severity": 2, "message": "Changes an existing function signature."})
        return found

    def review(self, case: dict) -> dict:
        return {"findings": self.rules(case, diff_stats(case["diff"])), "cost_usd": 0.0}


class RiskRulesV2(RiskRulesV1):
    """Version 2 of the same configuration: the developer's new idea to test against v1."""

    name = "risk-rules"

    def settings(self) -> dict:
        cfg = super().settings()
        cfg.update({"version": 2, "large_change": 100,
                    "core_paths": cfg["core_paths"] + ["django/db/models/sql/compiler.py",
                                                       "django/db/backends/",
                                                       "django/db/models/fields/"]})
        return cfg

    def rules(self, case: dict, s: dict) -> list[dict]:
        found = super().rules(case, s)
        flow = [x for x in s["removed_lines"]
                if x.startswith(("if ", "elif ", "return ", "except", "while "))]
        if len(flow) >= 3:
            found.append({"file": None, "line": None, "category": "control-flow",
                          "severity": 3, "message": "Rewrites existing conditions or returns."})
        return found


class FlagEverything(Tool):
    """Reference point, not a real tool: alarms on every case. Catches 100%, useless in practice."""

    name = "flag-everything"

    def review(self, case: dict) -> dict:
        return {"findings": [{"file": None, "line": None, "category": "any", "severity": 3,
                              "message": "Please review carefully."}], "cost_usd": 0.0}


BUILTINS = {
    "risk-rules-v1": RiskRulesV1,
    "risk-rules-v2": RiskRulesV2,
    "ruff-linter": Ruff,
    "bandit-security": Bandit,
    "flag-everything": FlagEverything,
}


def code_hash(key: str) -> str:
    """Hash of the rule set's own code: an edited rule is a new reviewer version, never a cache hit."""
    parts = [inspect.getsource(c) for c in (*BUILTINS[key].__mro__, diff_stats, added_lines) if c is not object]
    return hashlib.sha256("".join(parts).encode()).hexdigest()[:10]
