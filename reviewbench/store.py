"""Storage: SQLite locally, with the same tables as db/schema.sql (PostgreSQL).

Table names carry their bounded context as a prefix. Labels live in a separate database file,
ground_truth.sqlite. Only connect_scorer() attaches it, and only the Evaluation context calls that:
connect() never does, so planning, execution, reporting and the web server cannot read a label.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases_dataset (
    id TEXT PRIMARY KEY, repo TEXT NOT NULL, end_requested TEXT, end_commit TEXT NOT NULL,
    end_date TEXT NOT NULL, depth_months INTEGER NOT NULL, maturation_days INTEGER NOT NULL,
    builder_version TEXT NOT NULL, period_from TEXT, period_to TEXT,
    case_count INTEGER NOT NULL, problem_count INTEGER NOT NULL, severe_count INTEGER NOT NULL,
    fast_count INTEGER NOT NULL, fast_problem_count INTEGER NOT NULL, fast_severe_count INTEGER NOT NULL,
    left_out_by_maturation INTEGER NOT NULL,
    payload_path TEXT NOT NULL, built_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS cases_review_case (
    dataset_id TEXT NOT NULL REFERENCES cases_dataset(id), case_id TEXT NOT NULL,
    change_ref TEXT NOT NULL, base_commit TEXT NOT NULL, merged_at TEXT NOT NULL,
    in_fast_sample INTEGER NOT NULL, is_holdout INTEGER NOT NULL,
    input_tokens_estimate INTEGER NOT NULL, subject TEXT,
    PRIMARY KEY (dataset_id, case_id)
);

CREATE TABLE IF NOT EXISTS catalogue_model (
    id TEXT PRIMARY KEY, provider TEXT NOT NULL, tier TEXT NOT NULL, adapter TEXT NOT NULL,
    base_url TEXT, key_env TEXT, batch_api INTEGER NOT NULL DEFAULT 0,
    effort_levels TEXT NOT NULL, default_effort TEXT, effort_verified INTEGER NOT NULL DEFAULT 1,
    open_weight INTEGER NOT NULL DEFAULT 0, retired_on TEXT
);
CREATE TABLE IF NOT EXISTS catalogue_model_price (
    id INTEGER PRIMARY KEY AUTOINCREMENT, model_id TEXT NOT NULL REFERENCES catalogue_model(id),
    valid_from TEXT NOT NULL, valid_to TEXT,
    input_per_mtok REAL NOT NULL, cached_per_mtok REAL, output_per_mtok REAL NOT NULL,
    batch_factor REAL NOT NULL DEFAULT 1.0,
    UNIQUE (model_id, valid_from)
);
CREATE TABLE IF NOT EXISTS catalogue_reviewer (
    id TEXT PRIMARY KEY, name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('prompt', 'rules', 'product_api', 'product_app'))
);
CREATE TABLE IF NOT EXISTS catalogue_reviewer_version (
    id TEXT PRIMARY KEY, reviewer_id TEXT NOT NULL REFERENCES catalogue_reviewer(id),
    content TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS planning_configuration (
    id TEXT PRIMARY KEY, reviewer_version_id TEXT NOT NULL REFERENCES catalogue_reviewer_version(id),
    model_id TEXT REFERENCES catalogue_model(id), effort TEXT,
    CHECK ((model_id IS NULL) = (effort IS NULL))
);
CREATE TABLE IF NOT EXISTS planning_run (
    id TEXT PRIMARY KEY, name TEXT NOT NULL,
    reviewer_version_id TEXT NOT NULL REFERENCES catalogue_reviewer_version(id),
    dataset_id TEXT NOT NULL REFERENCES cases_dataset(id),
    mode TEXT NOT NULL CHECK (mode IN ('fast', 'full')),
    baseline_config_id TEXT REFERENCES planning_configuration(id),
    simulate INTEGER NOT NULL DEFAULT 0, budget_usd REAL,
    estimate_usd REAL NOT NULL, estimate_unknown INTEGER NOT NULL DEFAULT 0,
    estimate_tokens INTEGER NOT NULL, estimate_hours REAL NOT NULL,
    code_goes_to TEXT NOT NULL DEFAULT '[]', code_out_confirmed INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('planned', 'approved', 'running', 'done', 'stopped')),
    plan TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')),
    approved_at TEXT
);
CREATE TABLE IF NOT EXISTS planning_run_configuration (
    run_id TEXT NOT NULL REFERENCES planning_run(id),
    configuration_id TEXT NOT NULL REFERENCES planning_configuration(id),
    role TEXT NOT NULL CHECK (role IN ('new', 'baseline')),
    simulated INTEGER NOT NULL, reused INTEGER NOT NULL,
    PRIMARY KEY (run_id, configuration_id)
);

CREATE TABLE IF NOT EXISTS execution_trial (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES planning_run(id),
    configuration_id TEXT NOT NULL REFERENCES planning_configuration(id),
    dataset_id TEXT NOT NULL REFERENCES cases_dataset(id),
    mode TEXT NOT NULL, repeat_no INTEGER NOT NULL,
    price_id INTEGER REFERENCES catalogue_model_price(id), simulated INTEGER NOT NULL DEFAULT 0,
    cases INTEGER NOT NULL,
    estimate_usd REAL, estimate_tokens INTEGER NOT NULL, estimate_hours REAL NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('planned', 'queued', 'running', 'done', 'failed', 'skipped')),
    lost_usd REAL NOT NULL DEFAULT 0, reason TEXT, started_at TEXT, finished_at TEXT,
    UNIQUE (run_id, configuration_id, repeat_no)
);
CREATE TABLE IF NOT EXISTS execution_case_result (
    trial_id TEXT NOT NULL REFERENCES execution_trial(id), case_id TEXT NOT NULL,
    alarm INTEGER NOT NULL, findings_count INTEGER NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0, cached_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0, reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0, latency_ms INTEGER,
    PRIMARY KEY (trial_id, case_id)
);
CREATE TABLE IF NOT EXISTS execution_finding (
    id INTEGER PRIMARY KEY AUTOINCREMENT, trial_id TEXT NOT NULL, case_id TEXT NOT NULL,
    file TEXT, line INTEGER, category TEXT, severity INTEGER, message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS execution_finding_case ON execution_finding (trial_id, case_id);

CREATE TABLE IF NOT EXISTS evaluation_result (
    id TEXT PRIMARY KEY, configuration_id TEXT NOT NULL REFERENCES planning_configuration(id),
    dataset_id TEXT NOT NULL REFERENCES cases_dataset(id), mode TEXT NOT NULL,
    simulated INTEGER NOT NULL, run_id TEXT NOT NULL REFERENCES planning_run(id),
    repeats INTEGER NOT NULL, n_cases INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (configuration_id, dataset_id, mode, simulated)
);
CREATE TABLE IF NOT EXISTS evaluation_metric (
    result_id TEXT NOT NULL REFERENCES evaluation_result(id), metric TEXT NOT NULL,
    value REAL, ci_low REAL, ci_high REAL, holdout_value REAL,
    PRIMARY KEY (result_id, metric)
);
CREATE TABLE IF NOT EXISTS evaluation_comparison (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES planning_run(id),
    dataset_id TEXT NOT NULL REFERENCES cases_dataset(id), mode TEXT NOT NULL,
    baseline_result_id TEXT REFERENCES evaluation_result(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS evaluation_comparison_member (
    comparison_id TEXT NOT NULL REFERENCES evaluation_comparison(id),
    result_id TEXT NOT NULL REFERENCES evaluation_result(id),
    role TEXT NOT NULL CHECK (role IN ('new', 'baseline', 'added_after')),
    started_catching INTEGER, stopped_catching INTEGER,
    new_false_alarms INTEGER, removed_false_alarms INTEGER,
    PRIMARY KEY (comparison_id, result_id)
);
CREATE TABLE IF NOT EXISTS evaluation_delta (
    comparison_id TEXT NOT NULL REFERENCES evaluation_comparison(id),
    result_id TEXT NOT NULL REFERENCES evaluation_result(id), metric TEXT NOT NULL,
    delta REAL, ci_low REAL, ci_high REAL,
    verdict TEXT NOT NULL CHECK (verdict IN ('better', 'worse', 'within_noise', 'unknown')),
    PRIMARY KEY (comparison_id, result_id, metric)
);
CREATE TABLE IF NOT EXISTS evaluation_holdout_access (
    reviewer_id TEXT NOT NULL, result_id TEXT NOT NULL REFERENCES evaluation_result(id),
    at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (reviewer_id, result_id)
);

CREATE TABLE IF NOT EXISTS reporting_report (
    id TEXT PRIMARY KEY, comparison_id TEXT NOT NULL REFERENCES evaluation_comparison(id),
    kind TEXT NOT NULL CHECK (kind IN ('quick_result', 'decision_report')),
    snapshot TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TRIGGER IF NOT EXISTS reporting_report_is_frozen BEFORE UPDATE ON reporting_report
BEGIN SELECT RAISE(ABORT, 'a stored report never changes'); END;

CREATE VIEW IF NOT EXISTS execution_trial_cost AS
SELECT t.id AS trial_id, t.run_id, t.dataset_id, t.mode, t.repeat_no, t.simulated,
       c.reviewer_version_id, v.reviewer_id, c.model_id, c.effort, m.provider,
       COUNT(r.case_id) AS cases,
       COALESCE(SUM(r.input_tokens + r.output_tokens), 0) AS tokens,
       COALESCE(SUM(r.reasoning_tokens), 0) AS reasoning_tokens,
       COALESCE(SUM(r.cost_usd), 0) + t.lost_usd AS cost_usd,
       COALESCE(SUM(r.latency_ms), 0) / 1000.0 AS call_seconds
FROM execution_trial t
JOIN planning_configuration c ON c.id = t.configuration_id
JOIN catalogue_reviewer_version v ON v.id = c.reviewer_version_id
LEFT JOIN catalogue_model m ON m.id = c.model_id
LEFT JOIN execution_case_result r ON r.trial_id = t.id
GROUP BY t.id;
"""

GROUND_TRUTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS label (
    dataset_id TEXT NOT NULL, case_id TEXT NOT NULL,
    severity INTEGER NOT NULL CHECK (severity BETWEEN 0 AND 5),
    evidence TEXT NOT NULL, fix_files TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (dataset_id, case_id)
);
"""


class Store:
    """Where the files live. The data folder is named after the version, so v2 files stay untouched."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.data = self.root / "data" / "v3"
        self.main_path = self.data / "bench.sqlite"
        self.ground_truth_path = self.data / "ground_truth.sqlite"
        self.data.mkdir(parents=True, exist_ok=True)
        for path, schema in ((self.main_path, SCHEMA), (self.ground_truth_path, GROUND_TRUTH_SCHEMA)):
            con = self._open(path)
            con.execute("PRAGMA journal_mode = WAL")
            con.executescript(schema)
            con.close()

    @staticmethod
    def _open(path: Path) -> sqlite3.Connection:
        con = sqlite3.connect(path, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        return con

    def connect(self) -> sqlite3.Connection:
        """Everything except labels."""
        return self._open(self.main_path)

    @contextmanager
    def session(self):
        """One piece of work: saved whole or, after an error, not at all. The connection is always closed."""
        con = self.connect()
        try:
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    def connect_ground_truth(self) -> sqlite3.Connection:
        """The labels alone. Used by the dataset builder to write them."""
        return self._open(self.ground_truth_path)

    def connect_scorer(self) -> sqlite3.Connection:
        """The only connection that sees both results and labels (as gt.label)."""
        con = self.connect()
        con.execute("ATTACH DATABASE ? AS gt", (str(self.ground_truth_path),))
        return con
