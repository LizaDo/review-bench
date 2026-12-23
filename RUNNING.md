# Running Review Bench

Version 3 (`reviewbench/`) is first. Version 1 (`bench/`) follows, unchanged.

## Version 3

Python 3.11 or later and git. Data goes to `data/v3/`, which git ignores.

```bash
pip install -r requirements.txt
git clone --no-checkout https://github.com/django/django.git /tmp/django
```

### Web page

```bash
python -m reviewbench serve
```

Open http://127.0.0.1:8765. Set the rules, look at the price, approve, wait for the run, tick what to compare with, read the report. The server answers this computer only.

### Command line

```bash
python -m reviewbench plan orders/rules-demo.yaml     # builds the dataset and prices the run
python -m reviewbench approve <run>                   # add --send-code-out when code leaves the machine
python -m reviewbench run <run>
python -m reviewbench candidates <run>                # what is stored and can be compared
python -m reviewbench compare <run> --with <configuration>
python -m reviewbench list
```

The first plan builds the dataset, which takes under a minute; later ones reuse it. Other examples: `orders/prompt-chosen.yaml` and `orders/prompt-all-models.yaml`, both simulated. `python -m reviewbench --help` lists every command.

### A real run of a prompt

1. Check the prices and models in `catalog/models.yaml`, then run `python -m reviewbench catalog sync`.
2. Set the provider's key in the environment. The variable names are in `catalog/models.yaml` (`key_env`).
3. Remove `simulate: true` from the order, keep a small `budget_usd`, and start with one combination: the adapters were never run against live services.

### Tests

```bash
python -m pytest -q
```

They need no network, no keys and no Django: they use small made-up data.

### Another repository

`python -m reviewbench --repo <path> ...`. Labels come from fix commits that say "Regression in <hash>", as Django writes them. For another convention, change `reviewbench/ground_truth.py`.

## Version 1

A demo MVP of a system that scores automated code-review tools on a repository's history:
would the tool have flagged the changes that later caused incidents, and how often does it
flag changes that were fine?

The demo runs on the public Django repository. Django has no Jira, Slack or incident
platform, so incidents are regression fixes whose message says "Regression in <hash>".

### Quick start

```bash
pip install ruff bandit            # anthropic too, for the LLM reviewer
git clone --no-checkout https://github.com/django/django.git /tmp/django

python -m bench build --repo /tmp/django
python -m bench run --tools risk-rules-v1,risk-rules-v2 --baseline risk-rules-v1      # developer
python -m bench run --tools ruff-linter,bandit-security,risk-rules-v1,risk-rules-v2,flag-everything \
                    --mode full --baseline risk-rules-v1                               # manager
python -m bench.export_report      # data files for the decision report page
```

To include the LLM reviewer, set `ANTHROPIC_API_KEY` (and optionally `REVIEW_BENCH_MODEL`)
and add `llm-reviewer` to `--tools`. Without a key it is skipped and the run says so.

### How it maps to the design

| Component | File | Notes |
| --- | --- | --- |
| Dataset builder | `bench/dataset.py` | Writes `data/cases.jsonl` (what tools see) and `data/labels.jsonl` (hidden truth) as separate files |
| Sampler | `bench/runner.py` | `fast`: no holdout, all severe incidents, 40 others, as many clean. `full`: everything |
| Runner + adapters | `bench/runner.py`, `bench/tools.py` | Same input for every tool, common finding format, cache per tool version |
| Scorer | `bench/scorer.py` | PR-level alarms, weighted detection, false alarms, noise, verified catch, lift, bootstrap intervals, paired delta to baseline |
| Reporter | `bench/report.py`, `bench/export_report.py` | Quick result for a developer; data for the decision report page |

Key rules the code enforces:

- The runner only reads `cases.jsonl`. Labels never reach a tool.
- A tool sees the diff, the commit message and the code at that commit, never later commits.
- Only commits at least 180 days older than the data commit are scored (maturation window).
- The holdout (about 20% of cases, chosen by hash) is never listed case by case in a quick result.
- Tool output is cached by a hash of the tool's code and settings, so a changed prompt or rule reruns
  and an unchanged baseline costs nothing.

### Tools in the demo

| Key | Stands for |
| --- | --- |
| `ruff-linter` | a commercial static-analysis product |
| `bandit-security` | a commercial security-review product |
| `risk-rules-v1`, `risk-rules-v2` | an engineer's own configuration, before and after a change |
| `flag-everything` | reference point: alarms on every PR |
| `llm-reviewer` | a general-purpose LLM with a review prompt |

The risk rules were written before looking at any results.

### Limits

- Severity 1-5 is a proxy from the fix message wording, not an incident platform rating.
- A clean case is one no later commit names; it may still hold an unreported bug.
- Verified catch checks only that the alarm points at a file the fix later changed.
