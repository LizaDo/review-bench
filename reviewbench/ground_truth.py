"""Ground Truth context: which past changes caused trouble, and how badly.

Anticorruption layer over the source of truth. The demo reads git only: Django's fix commits say
"Regression in <hash>". A company would read its incident platform and Jira here instead; nothing
outside this module would change.

Severity 1-5 is a proxy from the fix message, decided up front and never tuned on results.
"""

from __future__ import annotations

import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

REGRESSION_RE = re.compile(r"regression in ((?:[0-9a-f]{7,40}(?:,?\s*(?:and\s+)?)?)+)", re.I)
HASH_RE = re.compile(r"[0-9a-f]{7,40}")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          encoding="utf-8", errors="replace").stdout


def parse_numstat(lines) -> list[tuple[int, int, str]]:
    rows = []
    for line in lines:
        parts = line.split("\t")
        if len(parts) == 3:
            added = int(parts[0]) if parts[0].isdigit() else 0
            removed = int(parts[1]) if parts[1].isdigit() else 0
            rows.append((added, removed, parts[2]))
    return rows


@dataclass
class Incident:
    severity: int = 0
    fixes: list[dict] = field(default_factory=list)
    fix_files: set[str] = field(default_factory=set)


def severity_from_fix(subject: str, body: str, files: list[str]) -> int:
    text = f"{subject}\n{body}".lower()
    if any(w in text for w in ("data loss", "security", "cve-", "vulnerab")):
        return 5
    if any(w in text for w in ("crash", "exception", "traceback", "infinite", "hang")):
        return 4
    code = [f for f in files if f.endswith(".py") and not f.startswith(("tests/", "docs/"))]
    if not code:
        return 2
    if any(w in text for w in ("admin", "message", "label", "display", "widget")):
        return 2
    return 3


def find_incidents(repo: Path, up_to_commit: str) -> dict[str, Incident]:
    """Changes named by a later fix, using only history up to `up_to_commit` (no future knowledge)."""
    incidents: dict[str, Incident] = defaultdict(Incident)
    log = git(repo, "log", "--format=%x1e%H%x1f%s%x1f%b%x1f", "--numstat", "-i", "--grep=regression in", up_to_commit)
    for record in log.split("\x1e")[1:]:
        fix_sha, subject, body, stat = record.split("\x1f", 3)
        fix_files = [f for _, _, f in parse_numstat(stat.splitlines())]
        sev = severity_from_fix(subject, body, fix_files)
        for group in REGRESSION_RE.findall(f"{subject}\n{body}"):
            for short in HASH_RE.findall(group):
                try:
                    full = git(repo, "rev-parse", "--verify", "-q", f"{short}^{{commit}}").strip()
                except subprocess.CalledProcessError:
                    continue
                inc = incidents[full]
                inc.severity = max(inc.severity, sev)
                inc.fixes.append({"sha": fix_sha, "subject": subject, "severity": sev})
                inc.fix_files.update(fix_files)
    return dict(incidents)


def mentioned_commits(repo: Path, up_to_commit: str) -> set[str]:
    """Short hashes any later message names: such changes are not safe to call clean."""
    return {h[:7] for h in HASH_RE.findall(git(repo, "log", "--format=%B", up_to_commit))}
