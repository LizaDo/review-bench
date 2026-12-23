# Code Review Tools Evaluation System v3

Dec 23, 2026

Version 3 evaluates one new reviewer per run, stores the result, and compares it with results already in the database. A web page and a command line drive the same scenario.

## What changes in v3

The run and the comparison become separate steps. A run produces a stored result for each configuration; a comparison reads stored results and produces a stored report.

| Area | v1 | v2 | v3 |
| --- | --- | --- | --- |
| What one run tests | 1 to N tools together | A matrix of reviewers, models, effort levels and datasets | One new reviewer, with any chosen model and effort combinations |
| When rivals are chosen | Before the run | Before the run, inside one evaluation | The baseline before the run; others after it, from the database |
| What can be compared | Tools of one run | Configurations of one evaluation | Any stored results on the same dataset and in the same mode |
| Roles | Developer and manager | Engineer and manager | One role: the requester |
| Kind of answer | Follows the role | Follows the purpose | Follows the mode |
| Interface | Command line and a static page | Command line | Web page and command line over the same code |
| Labels in the browser | Yes, in the page data | No web page | Never: the server sends totals only |

[Version 1](design.md) and version 2 stay unchanged for reference. Diagrams of version 3 are in their own files, linked under Architecture.

## Decisions

The requester accepted these six on 23 December 2026. Number 6 was changed from the proposal: the web page is built now, not later.

1. **Comparison.** Only results with the same dataset and mode are compared. If the wanted one does not exist, the system offers to run it.
2. **Baseline.** It is chosen before the run. Others may be added after, and the report shows which is which.
3. **Before launch.** The system shows the price and waits for approval. Sending code to an outside service needs a separate consent.
4. **Run rules.** Commit, period (12 months by default), mode (fast or full). Model and effort apply to prompts only.
5. **Report.** There is one role, and the kind of report follows the mode. Uncertainty, holdout, maturation window and limitations stay.
6. **Interface.** A web page and a command line. Labels never reach the browser.

### Defaults chosen in the design

These were not discussed with the requester. Each can be changed without redesign.

- **Repeats follow the mode.** A prompt or a product runs once in fast mode and three times in full mode. Two results in the same mode therefore always have the same number of repeats.
- **One stored result per configuration, dataset and mode.** Asking for it again reuses it at no cost.
- **Simulated results are kept apart.** A real run never offers a simulated result for comparison.
- **“No baseline” must be stated.** It is allowed, because the first run in an empty database has nothing to compare with. The report then gives no verdict.
- **The web page runs on a local server.** Where to host it for a team is still open.

## Evaluation flow

The requester acts four times: sets the rules, approves the price, picks the rivals and reads the report. The system does the rest.

```mermaid
flowchart TD
    A["Requester gives a reviewer and rules,<br/>chooses the baseline"] --> B["System builds the dataset"]
    B --> P["System prices the run"]
    B -. own path .-> L[(Hidden labels)]
    P --> C["Requester approves the price,<br/>consents to sending code"]
    C --> R["System runs the reviewer:<br/>same cases, one format of findings"]
    R --> S["System scores the findings"]
    L -. never seen by the tool .-> S
    S --> D[(Results database)]
    D --> O["System offers stored results:<br/>same dataset, same mode"]
    O --> K["Requester picks what to compare"]
    K --> T["System compares, shows and stores the report"]
    T --> D
```

1. **The requester gives a new reviewer and the run rules.** A reviewer is a prompt, a rule set or a product with an API. For a prompt, the requester takes all available model and effort combinations or ticks specific ones. The baseline is chosen here.
2. **The system builds the dataset** from changes merged before the commit, within the period. It writes two parts to separate stores: review cases, and hidden labels that say which changes later caused incidents and how severe they were. A dataset that already exists is reused.
3. **The system prices the run** and shows cases, calls, tokens, money and time, with cheaper variants. Nothing runs yet.
4. **The requester approves** the price and, where code leaves the company, consents to that separately.
5. **The system runs the reviewer.** It takes the cases for the mode, gives every configuration the same input and converts each answer to one format of findings.
6. **The system scores the findings.** Labels reach the scorer by a separate path. The tool never sees them.
7. **The system stores the result** of each configuration: case results, cost, metrics and intervals.
8. **The system offers configurations to compare.** The baseline is already ticked. Configurations scored elsewhere, but not on this dataset and mode, are listed apart, with an offer to run them.
9. **The system compares, shows the report and stores it.** A stored report never changes.

## Run rules, price and consent

A run is refused until its price is approved. The rules are the same on the web page and on the command line.

| Rule | Options | Default |
| --- | --- | --- |
| Reviewer | Prompt, rule set or product with an API | None: required |
| Commit | Commit id or date on the main branch | Latest commit |
| Period | Months before the commit | 12 |
| Mode | Fast or full | Fast |
| Model and effort | All accepted combinations, or chosen ones; prompts only | None: required for a prompt |
| Baseline | A stored configuration, a configuration of this run, or “none” | None: required |
| Budget | US dollars | No limit |

### What the modes mean

|  | Fast | Full |
| --- | --- | --- |
| Cases | All severe incidents, up to 40 milder ones, as many clean changes; no holdout | All cases of the period, holdout included |
| Repeats of a prompt or product | 1 | 3 |
| Report | Quick result | Decision report |

Rule sets and scanners always give the same answer, so they run once in both modes.

### Price

The price is an estimate from list prices and token assumptions:

- **Tokens** = cases × repeats × (input + output for the effort level). Reasoning is billed as output, so effort drives the cost.
- **Money** = tokens × the catalogue price on the day of the plan. Each trial keeps the price row it was charged at.
- **Time** = cases × repeats × seconds per call ÷ parallel calls.

“All combinations” can be expensive: in the version 2 example, the full matrix cost about $8,000 and a staged plan about $200. So the plan always shows cheaper variants: fast mode, and the lowest effort only. A plan over budget cannot be approved. During the run, money is checked before every call, with calls in flight counted at their estimate, and the run stops at the budget.

### Consent

Prompts and outside products receive source code. The plan names each destination, and approval fails without a separate consent. Rule sets and scanners run locally and need none.

## Comparison and report

Two results are comparable when they have the same dataset, the same mode and complete case results. The system checks this itself, and no option overrides it.

- **Same dataset** means the same repository, commit, period, maturation window and dataset builder version. The dataset id is a hash of these.
- **Complete** means every case of the mode was reviewed in every repeat. A configuration that stopped early gets no metrics and is not compared. Its finished cases are kept, so an interrupted run resumes without paying for them again.
- **Missing** results are offered as a new priced run. They are never estimated or borrowed from another dataset.

### Baseline and late additions

Picking a rival after seeing the result makes it easy to pick a convenient one. So the baseline is fixed in the plan, and the headline verdict is always against it. Rivals added later are marked “added after the run” in the report and in the database.

### Metrics

Labels exist per change, so scoring is per change: did the reviewer raise an alarm (a finding of severity 3 or higher) on it.

| Metric | What it shows |
| --- | --- |
| Lift over guessing (primary) | Weighted detection minus the false alarm rate |
| Weighted detection | Share of total incident severity caught |
| Caught, severity 4–5 and 1–3 | Detection of dangerous and milder problems |
| False alarm rate | Share of clean changes with an alarm |
| Comments per clean change | Noise |
| Verified catch | The finding points at a file that the later fix touched |
| Cost, tokens and time | Per 1,000 changes, per change, and dollars per severe incident caught |

Each metric has a 95% bootstrap interval. Comparisons are paired: both configurations are resampled on the same cases. The verdict is better, worse or within noise.

### Two kinds of report

|  | Quick result (fast) | Decision report (full) |
| --- | --- | --- |
| Opens with | Change against the baseline | One-sentence conclusion |
| Shows | Deltas with verdicts, and how many cases changed | All metrics with intervals, costs, and lift on the holdout |
| Always includes | What was compared, what was added late, method, limitations | The same |

Changed cases are shown as counts (started catching, stopped catching, new false alarms). A list of case ids would reveal the labels.

## Hidden labels

Labels have one reader, the Evaluation module. Neither a tool nor a browser can get them.

| Boundary | How it is kept |
| --- | --- |
| Tool and labels | Labels are in a separate database file. The worker opens only the results database and receives case ids and case content. |
| Tool and holdout | The worker is not told which cases are in the holdout. |
| Browser and labels | The server builds every answer from an explicit list of allowed fields: totals, metrics, intervals, prices. Case ids, case severity, evidence and per-case results are not on it. |
| Requester and holdout | Only one number is shown, lift on the holdout, and only in full mode. The system counts how often each reviewer was scored on it and warns after three times. |

The automated tests plant marked labels, call every address of the web server and check that no mark, case id or per-case field comes back.

The limit of a local setup: a person who runs the server on their own computer can open the label file there. The separation becomes a real access control only when the server and its files are on another machine.

## Domain model

### Language

Each word has one meaning in the documents, the code and the database.

| Term | Meaning | Context |
| --- | --- | --- |
| Change | One merged pull request or commit | Ground Truth |
| Label | Hidden truth about a change: severity 0–5 (0 is clean) and its evidence | Ground Truth |
| Dataset | A frozen set of review cases for one commit and period | Case Preparation |
| Review case | What a reviewer may see: diff, code, description | Case Preparation |
| Reviewer | What is evaluated: a prompt, a rule set or a product | Catalogue |
| Reviewer version | One exact reviewer, identified by a hash of its content | Catalogue |
| Model, effort | What runs a prompt, and its reasoning level | Catalogue |
| Configuration | Reviewer version + model + effort | Planning |
| Mode | Fast or full: sets the cases, the repeats and the kind of report | Planning |
| Run | One order: a new reviewer, run rules, a baseline, a price and an approval | Planning |
| Trial | One configuration, one repeat, over the cases of the mode | Execution |
| Finding | One comment of a reviewer in the common format | Execution |
| Result | Stored metrics of one configuration on one dataset in one mode | Evaluation |
| Comparison | A set of comparable results and their verdicts against the baseline | Evaluation |
| Report | A frozen snapshot of a comparison | Reporting |

### Seven bounded contexts

The earlier documents counted five, six and seven contexts. Version 3 uses seven, as the version 2 code does.

| Version 3 | Version 1 (six) | Version 2 document (five) |
| --- | --- | --- |
| Ground Truth | Ground Truth | Ground truth |
| Case Preparation | Case Preparation | Ground truth |
| Catalogue | Part of Tool Execution | Catalogue |
| Planning | Run Management | Planning |
| Execution | Tool Execution | Execution |
| Evaluation (core) | Evaluation | Scoring |
| Reporting | Reporting | Scoring |

Two splits matter. Ground Truth and Case Preparation stay apart because the hidden-label boundary runs between them. Evaluation and Reporting stay apart because only the first may read labels. The web page and the command line are interfaces, not contexts.

### Aggregates and their rules

| Aggregate | Rules it protects |
| --- | --- |
| Dataset | Never changes after it is built; changes younger than 180 days before the commit are left out |
| Reviewer version | Never edited: a changed prompt is a new version |
| Run | One new reviewer; a baseline or a stated “none”; every effort is accepted by its model; no start without approval and consent |
| Trial | Runs only when approved; stops at the budget |
| Result | One per configuration, dataset and mode; built only from complete trials |
| Comparison | One dataset, one mode; real and simulated results never mix in a real run; late additions are marked |
| Report | Never changes after it is stored |

Events, in order: `DatasetBuilt`, `RunPlanned`, `RunApproved`, `TrialCompleted`, `ResultStored`, `ComparisonMade`, `ReportStored`.

## Architecture

The web page and the command line call the same application service, so both follow the same rules and see the same stored results. The full diagrams are in two files: [C4 model](diagrams/c4-v3.md) and [sequence of one check](diagrams/sequence-v3.md).

| Part | What it does | Built with |
| --- | --- | --- |
| Web page | New check, price, progress, choice of rivals, reports | HTML and JavaScript |
| Web server | Answers the page with allowed fields only | Python, on the local machine |
| Command line | The same steps as commands | Python |
| Application service | Holds the scenario and the list of allowed fields | Python |
| Context modules | One module per bounded context | Python |
| Results database | Runs, trials, case results, results, comparisons, reports | SQLite now; PostgreSQL for a team |
| Hidden labels | Severity and evidence, in a separate file | SQLite |
| Review cases | Diff, code and description | JSON files |

### Web server safety

The server can start paid runs, so it accepts requests only from its own page. It listens on the local address, checks the host and origin of every request, and never sends provider keys. Keys are read from environment variables.

### Results database

| Table | One row is |
| --- | --- |
| `planning_run` | One order: reviewer, dataset, mode, baseline, budget, estimate, approval, consent |
| `planning_run_configuration` | One configuration of a run: new or baseline, and whether a stored result is reused |
| `execution_trial` | One configuration, one repeat, with its price row and status |
| `execution_case_result` | One reviewed case: alarm, tokens, cost, time |
| `execution_finding` | One finding in the common format |
| `evaluation_result` | One configuration on one dataset in one mode |
| `evaluation_metric` | One metric of a result, with its interval and holdout value |
| `evaluation_comparison` | One comparison: run, dataset, mode, baseline |
| `evaluation_comparison_member` | One result in a comparison, marked if added after the run |
| `evaluation_delta` | One metric’s change against the baseline, interval and verdict |
| `evaluation_holdout_access` | One scoring of a reviewer on the holdout |
| `reporting_report` | One stored report |

The catalogue and dataset tables carry over from version 2. The report keeps its own copy of every number, so a later recalculation cannot change it.

## Limitations and open questions

The largest risk is still the labels: the metrics are only as honest as they are.

- **Labels are not validated.** Severity is inferred from the wording of fixes. “Clean” means only that no later fix names the change.
- **Model adapters were never run against live services.** They follow each provider’s documented format. The first real run should cover a few cases per model.
- **Simulated runs say nothing about quality.** Their findings are random; they exercise the flow and the cost calculation.
- **Batch processing is not built.** Prices are for real-time calls. Version 2 priced batches it could not send, so version 3 leaves them out.
- **Products installed as a GitHub app cannot run yet.** They need a replay of old changes in a test repository.
- **Many comparisons produce chance findings.** At 95%, about 1 in 20 differences looks real by accident. Lift is the one primary metric, and the report states how many comparisons were made.
- **One alarm threshold serves all reviewers,** though each rates severity in its own way.
- **Public code may be in a model’s training data.** A fair model test needs a private repository or recent changes.
- **Stored results age.** A provider can change a model under the same name. The report shows the date of each result.
- **In full mode the headline metrics include the holdout.** Lift on the holdout alone is shown beside them.
- **PostgreSQL is not connected yet.** Its schema and roles are written and tested; the code works with SQLite.
- **The demo reads commits, not pull requests.** Django has no public incident records, so labels come from fixes that say “Regression in” and a commit id. Another repository needs its own label source.

### Open questions

1. Where should the web page be hosted for a team, and who may sign in?
2. Which providers and products may receive the code?
3. Is 180 days the right maturation window for the real product?
4. How many holdout scorings are too many? The design warns after three.
5. Who checks 50–100 labels by hand?

## Coverage of the scenario

Every part of the scenario of 23 December has a place in the design.

| Part of the scenario | Where it is met |
| --- | --- |
| The requester gives a new reviewer | Run rules: prompt, rule set or product |
| Sets commit, model and effort | Run rules |
| All model and effort combinations, or chosen ones | Run rules; combinations a model does not accept are left out and listed |
| Dataset from past pull requests, split into cases and hidden labels | Flow step 2; two separate stores |
| Cases chosen for the mode, same input for every tool | Flow step 5; mode table |
| One format of findings | Execution adapters |
| Findings compared with labels, metrics calculated | Flow step 6; Metrics |
| Labels take a separate path | Hidden labels |
| Results stored in the database | Flow step 7; `evaluation_result` |
| The user is offered configurations to compare | Flow step 8 |
| The system compares, shows a report and stores it | Flow step 9; `reporting_report` |
| Web page or command line | Architecture |
