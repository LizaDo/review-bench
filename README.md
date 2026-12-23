# Review Bench

**How do you fairly compare automated code-review tools?** Review Bench replays historical pull requests to each tool, as if it were seeing them for the first time, and checks two things: would it have warned about the changes that later broke, and how often does it raise alarms on changes that were fine.

It compares any kind of reviewer through one adapter interface: commercial products via API, an LLM with a prompt, or an engineer's own rules.

## Version 3: one new reviewer, stored results, a web page

`reviewbench/` is the current version. You give it one new reviewer and the run rules; it prices the run, waits for approval, runs, scores against hidden labels, stores the result, offers stored configurations to compare with, and stores the report.

```bash
pip install -r requirements.txt
git clone --no-checkout https://github.com/django/django.git /tmp/django
python -m reviewbench serve          # http://127.0.0.1:8765
```

The same steps work from the command line; see [RUNNING.md](RUNNING.md). The design is in [docs/design-v3.md](docs/design-v3.md), the diagrams in [docs/diagrams/c4-v3.md](docs/diagrams/c4-v3.md) and [docs/diagrams/sequence-v3.md](docs/diagrams/sequence-v3.md).

| Path | Contents |
| --- | --- |
| `reviewbench/` | One module per bounded context, the application service, the command line and the web page |
| `catalog/` | Models with effort levels and prices (checked 2026-12-16), and the assumptions of the cost model |
| `orders/`, `prompts/` | Example orders and the example prompt |
| `db/schema.sql` | The same tables for PostgreSQL, with separate roles for hidden labels |
| `tests/` | The scenario, execution and the label boundary |

**Never run live:** the model and product adapters. Simulated runs show the flow and the cost, not quality: their findings are random.

Everything below describes version 1 (`bench/`), which stays as it was. Its page data holds the labels, so do not show it to someone whose tool is being tested.

## Key result

A demo run on the public Django history (387 commits over 64 months; 58 later caused a severe regression, 97 a milder one, 232 were clean):

| Tool | Lift over guessing | Caught, severity 4–5 | False alarm rate |
| --- | --- | --- | --- |
| Rules v2 (engineer's rules) | +19 pp | 72% | 42% |
| Rules v1 (engineer's rules, baseline) | +15 pp | 48% | 18% |
| Ruff (static analysis) | +10 pp | 16% | 3% |
| Mock vendor via API | +7 pp | 24% | 15% |
| Bandit (security scanner) | +2 pp | 3% | 1% |
| Flag everything (reference) | 0 pp | 100% | 100% |

**No tool is reliable enough to block merges on its own.** The best one catches 72% of severe regressions but also flags 42% of clean changes. Rules v2 against v1 is a different trade-off, not an improvement: the lift difference is within noise.

## How it works

```mermaid
flowchart LR
    B[Dataset builder] --> C[(Review cases)]
    B --> L[(Hidden labels)]
    C --> R[Runner + adapters] --> F[Findings]
    F --> S[Scorer]
    L -. never seen by tools .-> S
    S --> O[Quick result / Decision report]
```

- **Ground truth from history.** Django fix commits say "Regression in `<hash>`", so the commit that caused a problem is labelled by the project itself.
- **No leakage from the future.** Review cases and hidden labels are separate files; a tool sees only the diff and the code at the base commit.
- **Maturation window.** Recent commits are left out (180 days in the demo) because they have not had time to fail yet.
- **Holdout.** Part of the cases is kept aside and shown only as a summary, so a prompt cannot be tuned to the test.
- **Uncertainty.** Every metric comes with a bootstrap confidence interval.
- **Cache per tool version.** Re-running an unchanged tool costs nothing.

## Repository

| Path | Contents |
| --- | --- |
| `docs/design.md` | Full design: users, assumptions, C4 diagrams, metrics, modes, cost, risks |
| `docs/domain-model.md` | DDD view: bounded contexts, context map, aggregates and invariants |
| `bench/` | Python MVP: dataset builder, runner with tool adapters (ruff, bandit, rules v1/v2, mock vendor API, LLM reviewer, GitHub app), scorer, report export |
| `results/` | Output of the demo runs: fast and full mode, quick result for rules v2 |
| `report/` | Decision report page and the data it reads |
| `RUNNING.md` | How to build the dataset and run the tools |

## Run it

```bash
pip install ruff bandit
git clone --no-checkout https://github.com/django/django.git /tmp/django
python -m bench build --repo /tmp/django
python -m bench run --tools risk-rules-v1,risk-rules-v2 --baseline risk-rules-v1
```

Full instructions, including the manager mode and the report export, are in [RUNNING.md](RUNNING.md).

## Limitations

These are known and matter more than any missing feature:

- **Labels are not validated.** Severity is inferred from fix wording; "clean" only means no later fix names the change. A hand check of 50–100 cases is the first next step.
- **The LLM reviewer and the GitHub app adapters were never run.** The first needs an API key; the second needs a sandbox replay that is not built yet.
- **Data contamination.** Public Django code and its fixes are likely in LLM training data. A fair LLM evaluation needs a private repository or changes newer than the model's training date.
- **One alarm threshold for all tools**, though each tool calibrates severity differently. Comparing at a fixed false alarm rate is fairer.
- **Commits stand in for PRs**; tools see the commit message, not the ticket or discussion.
- **Stand-ins are not independent.** The engineer's rules were written by the same author as the system, and the mock vendor reuses Ruff.
- **The holdout is a random 20%.** A time split (tune on older changes, test on the newest) would be more realistic.

The full list with next steps is in [docs/design.md](docs/design.md#limitations-and-next-iteration).

## License

MIT
