-- Review Bench v3 for PostgreSQL 16: the same tables as reviewbench/store.py.
-- A table's name starts with its bounded context. Hidden labels have a schema and roles of their own.
-- The Python code works with SQLite today. This file is the target for a team server; the code that talks to
-- PostgreSQL is not written yet.
--
--   createdb reviewbench && psql -v ON_ERROR_STOP=1 -d reviewbench -f db/schema.sql

BEGIN;

CREATE TABLE cases_dataset (
    id text PRIMARY KEY, repo text NOT NULL, end_requested text, end_commit text NOT NULL,
    end_date date NOT NULL, depth_months integer NOT NULL, maturation_days integer NOT NULL,
    builder_version text NOT NULL, period_from date, period_to date,
    case_count integer NOT NULL, problem_count integer NOT NULL, severe_count integer NOT NULL,
    fast_count integer NOT NULL, fast_problem_count integer NOT NULL, fast_severe_count integer NOT NULL,
    left_out_by_maturation integer NOT NULL,
    payload_path text NOT NULL, built_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE cases_review_case (
    dataset_id text NOT NULL REFERENCES cases_dataset(id), case_id text NOT NULL,
    change_ref text NOT NULL, base_commit text NOT NULL, merged_at date NOT NULL,
    in_fast_sample boolean NOT NULL, is_holdout boolean NOT NULL,
    input_tokens_estimate integer NOT NULL, subject text,
    PRIMARY KEY (dataset_id, case_id)
);

CREATE TABLE catalogue_model (
    id text PRIMARY KEY, provider text NOT NULL, tier text NOT NULL, adapter text NOT NULL,
    base_url text, key_env text, batch_api boolean NOT NULL DEFAULT false,
    effort_levels jsonb NOT NULL, default_effort text, effort_verified boolean NOT NULL DEFAULT true,
    open_weight boolean NOT NULL DEFAULT false, retired_on date
);
CREATE TABLE catalogue_model_price (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, model_id text NOT NULL REFERENCES catalogue_model(id),
    valid_from date NOT NULL, valid_to date,
    input_per_mtok numeric(14,6) NOT NULL, cached_per_mtok numeric(14,6), output_per_mtok numeric(14,6) NOT NULL,
    batch_factor double precision NOT NULL DEFAULT 1.0,
    UNIQUE (model_id, valid_from)
);
CREATE TABLE catalogue_reviewer (
    id text PRIMARY KEY, name text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('prompt', 'rules', 'product_api', 'product_app'))
);
CREATE TABLE catalogue_reviewer_version (
    id text PRIMARY KEY, reviewer_id text NOT NULL REFERENCES catalogue_reviewer(id),
    content jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE planning_configuration (
    id text PRIMARY KEY, reviewer_version_id text NOT NULL REFERENCES catalogue_reviewer_version(id),
    model_id text REFERENCES catalogue_model(id), effort text,
    CHECK ((model_id IS NULL) = (effort IS NULL))
);
CREATE TABLE planning_run (
    id text PRIMARY KEY, name text NOT NULL,
    reviewer_version_id text NOT NULL REFERENCES catalogue_reviewer_version(id),
    dataset_id text NOT NULL REFERENCES cases_dataset(id),
    mode text NOT NULL CHECK (mode IN ('fast', 'full')),
    baseline_config_id text REFERENCES planning_configuration(id),
    simulate boolean NOT NULL DEFAULT false, budget_usd numeric(14,6),
    estimate_usd numeric(14,6) NOT NULL, estimate_unknown boolean NOT NULL DEFAULT false,
    estimate_tokens integer NOT NULL, estimate_hours double precision NOT NULL,
    code_goes_to jsonb NOT NULL DEFAULT '[]', code_out_confirmed boolean NOT NULL DEFAULT false,
    status text NOT NULL CHECK (status IN ('planned', 'approved', 'running', 'done', 'stopped')),
    plan jsonb NOT NULL, created_by text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    approved_at timestamptz
);
CREATE TABLE planning_run_configuration (
    run_id text NOT NULL REFERENCES planning_run(id),
    configuration_id text NOT NULL REFERENCES planning_configuration(id),
    role text NOT NULL CHECK (role IN ('new', 'baseline')),
    simulated boolean NOT NULL, reused boolean NOT NULL,
    PRIMARY KEY (run_id, configuration_id)
);

CREATE TABLE execution_trial (
    id text PRIMARY KEY, run_id text NOT NULL REFERENCES planning_run(id),
    configuration_id text NOT NULL REFERENCES planning_configuration(id),
    dataset_id text NOT NULL REFERENCES cases_dataset(id),
    mode text NOT NULL, repeat_no integer NOT NULL,
    price_id bigint REFERENCES catalogue_model_price(id), simulated boolean NOT NULL DEFAULT false,
    cases integer NOT NULL,
    estimate_usd numeric(14,6), estimate_tokens integer NOT NULL, estimate_hours double precision NOT NULL,
    status text NOT NULL CHECK (status IN ('planned', 'queued', 'running', 'done', 'failed', 'skipped')),
    lost_usd numeric(14,6) NOT NULL DEFAULT 0, reason text, started_at timestamptz, finished_at timestamptz,
    UNIQUE (run_id, configuration_id, repeat_no)
);
CREATE TABLE execution_case_result (
    trial_id text NOT NULL REFERENCES execution_trial(id), case_id text NOT NULL,
    alarm boolean NOT NULL, findings_count integer NOT NULL,
    input_tokens integer NOT NULL DEFAULT 0, cached_tokens integer NOT NULL DEFAULT 0,
    output_tokens integer NOT NULL DEFAULT 0, reasoning_tokens integer NOT NULL DEFAULT 0,
    cost_usd numeric(14,6) NOT NULL DEFAULT 0, latency_ms integer,
    PRIMARY KEY (trial_id, case_id)
);
CREATE TABLE execution_finding (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, trial_id text NOT NULL REFERENCES execution_trial(id), case_id text NOT NULL,
    file text, line integer, category text, severity integer, message text NOT NULL
);
CREATE INDEX execution_finding_case ON execution_finding (trial_id, case_id);

CREATE TABLE evaluation_result (
    id text PRIMARY KEY, configuration_id text NOT NULL REFERENCES planning_configuration(id),
    dataset_id text NOT NULL REFERENCES cases_dataset(id), mode text NOT NULL,
    simulated boolean NOT NULL, run_id text NOT NULL REFERENCES planning_run(id),
    repeats integer NOT NULL, n_cases integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (configuration_id, dataset_id, mode, simulated)
);
CREATE TABLE evaluation_metric (
    result_id text NOT NULL REFERENCES evaluation_result(id), metric text NOT NULL,
    value double precision, ci_low double precision, ci_high double precision, holdout_value double precision,
    PRIMARY KEY (result_id, metric)
);
CREATE TABLE evaluation_comparison (
    id text PRIMARY KEY, run_id text NOT NULL REFERENCES planning_run(id),
    dataset_id text NOT NULL REFERENCES cases_dataset(id), mode text NOT NULL,
    baseline_result_id text REFERENCES evaluation_result(id),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE evaluation_comparison_member (
    comparison_id text NOT NULL REFERENCES evaluation_comparison(id),
    result_id text NOT NULL REFERENCES evaluation_result(id),
    role text NOT NULL CHECK (role IN ('new', 'baseline', 'added_after')),
    started_catching integer, stopped_catching integer,
    new_false_alarms integer, removed_false_alarms integer,
    PRIMARY KEY (comparison_id, result_id)
);
CREATE TABLE evaluation_delta (
    comparison_id text NOT NULL REFERENCES evaluation_comparison(id),
    result_id text NOT NULL REFERENCES evaluation_result(id), metric text NOT NULL,
    delta double precision, ci_low double precision, ci_high double precision,
    verdict text NOT NULL CHECK (verdict IN ('better', 'worse', 'within_noise', 'unknown')),
    PRIMARY KEY (comparison_id, result_id, metric)
);
CREATE TABLE evaluation_holdout_access (
    reviewer_id text NOT NULL, result_id text NOT NULL REFERENCES evaluation_result(id),
    at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (reviewer_id, result_id)
);

CREATE TABLE reporting_report (
    id text PRIMARY KEY, comparison_id text NOT NULL REFERENCES evaluation_comparison(id),
    kind text NOT NULL CHECK (kind IN ('quick_result', 'decision_report')),
    snapshot jsonb NOT NULL, created_by text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE FUNCTION reporting_report_is_frozen() RETURNS trigger LANGUAGE plpgsql AS
$$ BEGIN RAISE EXCEPTION 'a stored report never changes'; END $$;
CREATE TRIGGER reporting_report_is_frozen BEFORE UPDATE ON reporting_report
FOR EACH ROW EXECUTE FUNCTION reporting_report_is_frozen();

CREATE VIEW execution_trial_cost AS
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
GROUP BY t.id, c.id, v.id, m.id;

-- Hidden labels -------------------------------------------------------------------------------------------
CREATE SCHEMA ground_truth;

CREATE TABLE ground_truth.label (
    dataset_id text NOT NULL, case_id text NOT NULL,
    severity integer NOT NULL CHECK (severity BETWEEN 0 AND 5),
    evidence text NOT NULL, fix_files jsonb NOT NULL DEFAULT '[]',
    PRIMARY KEY (dataset_id, case_id)
);

-- Roles ---------------------------------------------------------------------------------------------------
-- Give each process a login that belongs to one of these. PUBLIC gets nothing.
--   bench_builder  builds datasets and writes labels; reads no results
--   bench_app      plans, runs, reports, serves the page; has no right to the labels
--   bench_scorer   the only role that reads both results and labels
DO $$ DECLARE r text; BEGIN
  FOREACH r IN ARRAY ARRAY['bench_builder', 'bench_app', 'bench_scorer'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN EXECUTE format('CREATE ROLE %I NOLOGIN', r); END IF;
  END LOOP;
END $$;

REVOKE ALL ON SCHEMA public, ground_truth FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO bench_builder, bench_app, bench_scorer;

GRANT SELECT, INSERT ON cases_dataset, cases_review_case TO bench_builder;
GRANT USAGE ON SCHEMA ground_truth TO bench_builder, bench_scorer;
GRANT INSERT ON ground_truth.label TO bench_builder;

GRANT SELECT ON ALL TABLES IN SCHEMA public TO bench_app, bench_scorer;
GRANT INSERT, UPDATE ON catalogue_model, catalogue_model_price, catalogue_reviewer, catalogue_reviewer_version,
  planning_configuration, planning_run, planning_run_configuration,
  execution_trial, execution_case_result, execution_finding TO bench_app;
GRANT INSERT ON reporting_report TO bench_app;

GRANT SELECT ON ground_truth.label TO bench_scorer;
GRANT INSERT ON evaluation_result, evaluation_metric, evaluation_comparison, evaluation_comparison_member,
  evaluation_delta, evaluation_holdout_access TO bench_scorer;
COMMIT;
