"""Tools under test, each behind an adapter that returns findings in one common format.

Finding = {"file", "line", "category", "severity" (1-5), "message"}

A tool "raises an alarm" on a case when it returns a finding with severity >= ALARM_SEVERITY.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

ALARM_SEVERITY = 3
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


class SkipTool(Exception):
    """The tool cannot run in this environment (for example, no API key)."""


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
    stats = {"added": 0, "removed": 0, "removed_lines": [], "files": set()}
    path = None
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            path = line.split(" b/", 1)[-1]
        elif line.startswith(("+++", "---")):
            continue
        elif path and path.startswith("django/") and path.endswith(".py"):
            stats["files"].add(path)
            if line.startswith("+"):
                stats["added"] += 1
            elif line.startswith("-"):
                stats["removed"] += 1
                stats["removed_lines"].append(line[1:].strip())
    return stats


class Tool:
    name = "tool"

    @property
    def version(self) -> str:
        """Hash of the tool's own code and settings: a changed prompt or rule = a new version."""
        src = inspect.getsource(type(self)) + json.dumps(self.settings(), sort_keys=True)
        return hashlib.sha256(src.encode()).hexdigest()[:10]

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
            root = Path(tmp)
            for path, text in case["files_after"].items():
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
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
        proc = subprocess.run(
            ["ruff", "check", "--isolated", "--output-format", "json", "--exit-zero",
             "--select", self.settings()["select"], str(folder)],
            capture_output=True, text=True,
        )
        out = []
        for item in json.loads(proc.stdout or "[]"):
            code = item.get("code") or ""
            prefix = "PLE" if code.startswith("PLE") else code[:1]
            out.append({
                "file": str(Path(item["filename"]).relative_to(folder)),
                "line": item["location"]["row"], "category": code,
                "severity": self.SEVERITY.get(prefix, 1), "message": item["message"],
            })
        return out


class Bandit(_ScannerTool):
    """Security scanner; stands in for a commercial security-review product."""

    name = "bandit-security"
    SEVERITY = {"HIGH": 4, "MEDIUM": 3, "LOW": 2}

    def _scan(self, folder: Path) -> list[dict]:
        proc = subprocess.run(["bandit", "-q", "-r", "-f", "json", str(folder)],
                              capture_output=True, text=True)
        try:
            results = json.loads(proc.stdout).get("results", [])
        except json.JSONDecodeError:
            results = []
        return [{
            "file": str(Path(r["filename"]).relative_to(folder)), "line": r["line_number"],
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


class LLMReviewer(Tool):
    """A general-purpose LLM prompted to review the change. Needs ANTHROPIC_API_KEY."""

    name = "llm-reviewer"
    PROMPT = (
        "You are reviewing a pull request to the Django web framework.\n"
        "Find defects that could cause a regression: wrong behaviour, crashes, broken "
        "edge cases. Ignore style.\n"
        "Return only JSON: {\"findings\": [{\"file\": str, \"line\": int|null, "
        "\"category\": str, \"severity\": 1-5, \"message\": str}]}. "
        "Severity 3 or higher means you would block the merge. Return an empty list if "
        "the change looks correct.\n\n"
        "PR description:\n{description}\n\nDiff:\n{diff}"
    )
    # USD per million tokens; set to the current prices of the model you use.
    PRICE_IN, PRICE_OUT = 3.0, 15.0
    MAX_DIFF_CHARS = 60_000

    def __init__(self, model: str | None = None):
        self.model = model or os.environ.get("REVIEW_BENCH_MODEL", "claude-sonnet-5-5")

    def settings(self) -> dict:
        return {"model": self.model, "prompt": self.PROMPT}

    def review(self, case: dict) -> dict:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise SkipTool("ANTHROPIC_API_KEY is not set")
        import anthropic

        client = anthropic.Anthropic()
        prompt = self.PROMPT.replace("{description}", case["description"]).replace(
            "{diff}", case["diff"][: self.MAX_DIFF_CHARS])
        msg = client.messages.create(model=self.model, max_tokens=2000,
                                     messages=[{"role": "user", "content": prompt}])
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        match = re.search(r"\{.*\}", text, re.S)
        try:
            findings = json.loads(match.group(0))["findings"] if match else []
        except (json.JSONDecodeError, KeyError):
            findings = []
        cost = (msg.usage.input_tokens * self.PRICE_IN
                + msg.usage.output_tokens * self.PRICE_OUT) / 1e6
        return {"findings": findings, "cost_usd": cost}


REGISTRY = {
    "ruff-linter": Ruff,
    "bandit-security": Bandit,
    "risk-rules-v1": RiskRulesV1,
    "risk-rules-v2": RiskRulesV2,
    "flag-everything": FlagEverything,
    "llm-reviewer": LLMReviewer,
}
