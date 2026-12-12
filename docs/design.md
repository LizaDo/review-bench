# Code Review Tools Evaluation System

*Design document · November 2026*

## Goal and users

The system runs a code review tool over historical PRs and shows how many real problems it would have caught in advance and how many unnecessary comments it produced. Objects under evaluation: commercial products, LLMs with a prompt, and engineers' own prompts and configurations.

| Role | Question to the system | Cost of a wrong answer | What the result must give |
| --- | --- | --- | --- |
| Developer | Is my new prompt or agent better than the previous one? | Time lost on a dead-end idea | Fast, cheap, shows which cases changed |
| Manager or team lead | Which tool should the team adopt? | Money and team time spent on a wrong choice | Reliable, with uncertainty and honest limitations |

## Assumptions

The assumptions were agreed with the requester. If any of them is wrong, the labels and metrics change.

1. **Dataset.** The repository state at the selected commit plus all PRs merged before it within a given period.
2. **Unit of evaluation is one PR.** The tool gets the diff and the repository code as of the PR, never later.
3. **Tool context.** The tool sees the diff and the Jira ticket description. Slack and incidents are hidden and used only for scoring.
4. **Labels.** For an incident we know only the linked PR and its severity 1–5. A PR without an incident is treated as clean. Data in the artifacts is correct.
5. **Output format.** Each tool has its own format. The system converts it to a common one through an adapter.
6. **Comparison.** One run accepts 1 to N tools. For a developer, the second participant is the previous version of their prompt (baseline).
7. **Cost.** It should be minimised, but there is no hard limit.

## Evaluation flow

The requester sets the tools, the commit and the mode. The system builds the dataset, runs the tools, compares their output with the hidden labels and returns a message for the role.

```mermaid
flowchart LR
    R[Requester: tools, commit, mode] --> B[Dataset builder]
    B --> C[(Review cases)]
    B --> L[(Hidden labels)]
    C --> S[Sampler] --> RU[Runner + adapters] --> F[Findings, common format]
    F --> SC[Scorer]
    L -. separate path, never seen by tools .-> SC
    SC --> RP[Reporter] --> O[Quick result / Decision report]
```

Labels travel on a separate path straight to the Scorer. The tool never sees them, so the comparison is fair.

## C4 model

Three C4 levels: the system in its environment, the containers inside it, and the components of the Dataset builder.

**Level 1: System context.** Two kinds of users order runs. The system reads four external data sources and calls the tools under test.

```mermaid
flowchart TB
    Dev([Developer]) --> SYS
    Mgr([Manager / team lead]) --> SYS
    SYS[Code Review Tools Evaluation System]
    SYS --> Git[(Git history)]
    SYS --> Jira[(Jira)]
    SYS --> Slack[(Slack)]
    SYS --> Inc[(Incident platform)]
    SYS --> T[Tools under test: products, LLM + prompt, engineers' configs]
```

**Level 2: Containers.** The Dataset store holds both review cases and hidden labels. The Runner reads only review cases; the labels go to the Scorer alone.

```mermaid
flowchart LR
    API[Evaluation API + Reporter] --> DB[Dataset builder]
    DB --> DS[(Dataset store: review cases + hidden labels)]
    API --> RU[Runner + adapters + Sampler]
    RU -- review cases only --> DS
    RU --> OC[(Output cache)]
    RU --> T[Tools under test]
    SC[Scorer] -- hidden labels --> DS
    SC --> OC
    API --> SC
```

The Sampler from the flow above lives inside the Runner, and the Reporter inside the Evaluation API.

**Level 3: Components of the Dataset builder.** The builder is the most critical container, so it gets its own diagram. One group builds what a tool may see; the other builds the hidden labels. They meet only in the maturation filter, which applies the same cut to both.

```mermaid
flowchart TB
    subgraph Visible[What a tool may see]
        G[Git snapshot at base commit] --> D[Diff extractor]
        TR[Ticket reader: Jira text before merge] 
    end
    subgraph Hidden[Hidden labels]
        IL[Incident linker] --> SV[Severity labeler]
        SL[Slack thread collector] --> SV
    end
    D --> M{Maturation filter}
    TR --> M
    SV --> M
    M --> RC[(Review cases)]
    M --> HL[(Hidden labels)]
```

The Ticket reader keeps only Jira text written before the merge, so a later comment about the bug cannot leak into the case.

## System components

Six components. The most critical one is the Dataset builder: everything else depends on the quality of the labels.

| Component | What it does | Input | Output |
| --- | --- | --- | --- |
| Evaluation request | Accepts an evaluation order | Role, tools 1..N, commit, period, mode (fast / full) | Run job |
| Dataset builder | Builds review cases and labels. Caches the dataset per commit + period | Git, Jira, Slack, incidents | Review cases and hidden labels |
| Sampler | Selects cases for the mode. Keeps a hidden holdout | All cases, mode | Case set for the run |
| Runner + adapters | Gives every tool the same input, converts output to the common format, records cost and time | Cases, tools | Findings in the common format |
| Scorer | Compares findings with hidden labels, computes metrics and uncertainty | Findings, labels | Metrics per tool |
| Reporter | Builds the message for the role | Metrics | Quick result or Decision report |

**Review case** (what the tool sees): PR id, base commit, diff, repository code at base commit, Jira ticket description.

**Hidden label** (what only the Scorer sees): incident severity 0–5, where 0 means a clean PR, plus the incident description and the Slack discussion.

**Finding** (common output format): PR id, file, line (if any), category, severity in the tool's opinion, comment text.

## Metrics and how we compute them

Labels exist only at PR level, so scoring is at PR level too: did the tool raise an alarm on this PR. A tool raises an alarm if it gives at least one comment with severity at or above a threshold.

| Metric | What it shows | How it is computed |
| --- | --- | --- |
| Weighted detection | What share of the damage the tool would have caught in advance | Sum of severities of caught problem PRs divided by the sum of severities of all problem PRs |
| Detection by severity | Whether it catches what is dangerous | Share of caught PRs separately for severity 4–5 and 1–3 |
| False alarm rate | How often it alarms for nothing | Share of clean PRs where it raised an alarm |
| Noise | How much time goes to unnecessary comments | Average number of comments per clean PR |
| Verified catch | Whether it hit the real cause, not by chance | An LLM judge compares the comment with the hidden incident description and Slack |
| Cost and time | How much it costs and how long it takes | Cost and time per 1000 PRs |

```math
\text{Weighted detection} = \frac{\sum_{\text{caught PRs}} \text{severity}}{\sum_{\text{all problem PRs}} \text{severity}}
```

**Uncertainty.** For each metric we compute a bootstrap confidence interval: resample the cases many times and look at the spread. LLMs are non-deterministic, so in full mode each tool is run 3 times.

**LLM judge.** An alarm on a bad PR can be a coincidence: the tool may point to the wrong problem. The judge checks whether the comment relates to the real cause of the incident. The judge itself must be validated against manual labels on 50–100 cases.

## Modes and output messages

The mode is chosen per run, not per person: the same engineer may need either on the same day. The modes use the same dataset and differ in sample size and in the form of the answer.

|  | Fast (developer) | Full (manager, team lead) |
| --- | --- | --- |
| Sample | Stratified: all PRs with severity 4–5, part of 1–3 and the same number of clean ones. Fixed seed so runs are comparable | All PRs of the period plus the hidden holdout |
| Runs per tool | 1 | 3 |
| LLM judge | Only on alarms on problem PRs | On all alarms |
| Compared with | Baseline: the previous prompt version | All requested tools with each other |
| Answer | Quick result | Decision report |

**Quick result** for the developer contains:

- the delta to baseline for each metric, marked "significant" or "within noise";
- the list of cases where the result changed: started catching, stopped catching, new false alarm.

Holdout results are shown only as a summary, in both modes, because the same person can run either. Otherwise a prompt could be tuned to the test.

**Decision report** for the manager contains:

1. A one-sentence recommendation at the top.
2. A card per tool: detection, critical incidents, noise, cost, all metrics with uncertainty.
3. A limitations block: data volume, number of critical incidents, risk of hidden bugs in "clean" PRs.
4. The method in small print: period, commit, holdout use, number of runs.

## Run setup

One form serves both situations. The person picks the mode for the task at hand, adds tools of any kind, and sets the dataset by an end point and a depth.

*(The run setup form is described in the table below.)*

| Field | Options | Default | Check before the run |
| --- | --- | --- | --- |
| Mode | Fast check · Full comparison | Fast check | — |
| Tools | 1..N, each of a type below | — | At least two tools, or one tool and its previous version |
| Baseline | One of the tools (fast mode) | Previous version of the first tool | Required in fast mode |
| Dataset end point | Commit id or date | Latest commit on main | The commit exists on main |
| Dataset depth | Period before the end point | 12 months | — |

| Tool type | Fields | Notes |
| --- | --- | --- |
| Prompt + model | Prompt text, model, temperature, max tokens | A prompt without a model is not a tool. The version is a hash of all fields |
| Product via API | Name, API endpoint, API key, plan or version | The key lives in a secret store and never appears in reports |
| Product via GitHub app | Name, installation on a sandbox repository | Runs by replaying past PRs into the sandbox. The slowest and most expensive type |

**Before the run** the form shows:

- how many cases the dataset holds: problem, severe and clean;
- how many PRs the maturation window left out;
- a warning when there are fewer than 30 problem cases, since intervals will be wide;
- a cost and time estimate for each tool;
- which tools will receive source code, with a confirmation step.

**Rules behind the form:**

1. **Holdout stays hidden in both modes.** Only its summary is shown. The system logs how often each tool ran on the holdout, and the report warns after repeated runs.
2. **Same context for every tool by default:** the diff, the code at the base commit and the ticket text. A tool that sees more is marked in the report.
3. **Results belong to one dataset.** A dataset id combines the end point, depth, maturation window and builder version. The report refuses to compare tools run on different datasets.
4. **Run history.** Every run is saved with its settings. A person can open an earlier run or rerun it with one change; thanks to the cache, only the changed tool runs again.

Open questions: after how many holdout runs should the report warn, and who approves sending code to an external product?

## How we minimise cost

The main saving is never computing anything twice. Most of the cost is running the tools, so there is a cache at every step.

1. **Dataset cache.** The dataset for a commit + period pair is built once and reused by all tools and all requesters.
2. **Output cache.** A tool's output is stored under the key "tool version hash + case id". Re-running the same tool costs nothing. A new prompt version runs again, and the baseline comes from the cache.
3. **Fast mode by default for developers.** The stratified sample is many times smaller than the full dataset but keeps all severe incidents.
4. **Early stop.** If on the first part of the fast sample the tool is clearly worse than baseline, the run can stop.
5. **Cheap judge.** The LLM judge runs only where there is an alarm, not on every PR.
6. **Cost estimate before the run.** The system shows a forecast (number of cases × cost per case) and the requester confirms the run.

## Risks and open questions

The main risk is not in the tools but in the data: the metrics are exactly as honest as the labels.

| Risk | Why it is dangerous | What we do |
| --- | --- | --- |
| Recent PRs have not had time to fail | PRs from the last weeks before the commit look clean, though an incident may still come | Maturation window: only PRs older than N days before the commit enter the sample |
| Hidden bugs in "clean" PRs | False alarms on them may be correct findings | Show them separately in the report as "disputed". Spot-check manually |
| Leakage from the future | The tool sees the fix or the discussion and "guesses" | Strict snapshot at base commit. Slack and incidents never go to the Runner |
| The model saw the code in training | Relevant for public repositories | Low risk for a private repo. For a public one, use PRs after the model's training date |
| Prompt overfitting to the test | The developer optimises for known cases | Holdout with summary-only results |
| Few severe incidents | Wide uncertainty on the most important cases | Show the interval honestly. Combine several periods |
| Code leaves for an external service | Commercial tools receive our code | Check security rules before connecting a tool |

Open questions for the requester:

- What maturation window is reasonable for our product?
- What comment severity threshold counts as an "alarm" for each tool?
- Who does the manual labelling to validate the LLM judge?

## Demo results

The MVP ran on the public Django repository: no tool is reliable enough to block merges on its own, and the best one trades more caught incidents for many more false alarms. The numbers below come from that run.

Full comparison on 387 commits (end point 7711cce, 64 months): 58 later caused a severe regression, 97 a milder one, 232 were clean. 214 recent commits were left out by the maturation window.

| Tool | Lift over guessing | Caught, severity 4–5 | False alarm rate |
| --- | --- | --- | --- |
| Rules v2 (engineer's rules) | +19 pp | 72% | 42% |
| Rules v1 (engineer's rules, baseline) | +15 pp | 48% | 18% |
| Ruff (static analysis) | +10 pp | 16% | 3% |
| Mock vendor via API | +7 pp | 24% | 15% |
| Bandit (security scanner) | +2 pp | 3% | 1% |
| Flag everything (reference) | 0 pp | 100% | 100% |

What the run shows:

- Rules v2 against v1: lift changes within noise. v2 catches more and alarms more; it is a different trade-off, not an improvement.
- On a shorter dataset (24 months) v2 is no better than v1. Results from different datasets must not be mixed.
- Rule-based scanners rarely catch regressions in logic; Bandit is barely above guessing.
- The LLM reviewer and the GitHub app tool are configured but were not run: one needs an API key, the other a sandbox replay that is not built yet.

## Limitations and next iteration

The biggest gaps are in the method, not the code: labels were never validated, one alarm threshold is unfair across tools, and the holdout should be a time split. The table is ordered by priority.

| Area | Limitation | Next iteration |
| --- | --- | --- |
| Labels | Severity comes from fix wording; "clean" means no later fix names the change; only annotated regressions are found | Hand-check 50–100 cases to measure label error; add reverts and ticket links as signals |
| Alarm threshold | One threshold (severity 3) for every tool, though each tool calibrates severity differently | Sweep the threshold per tool, draw caught-vs-false-alarm curves, compare at a fixed false alarm rate (for example 10%) |
| Summary metric | Lift subtracts a weighted share from an unweighted one and ignores real costs; severity weights are linear | Agree with managers on the cost of a missed incident per severity and of an engineer-hour; report expected cost |
| Holdout | A fixed random 20% gains no realism and cannot be refreshed once seen | Time split: tune on older PRs, evaluate on the newest period, roll it forward |
| Verified catch | Matches only the file the fix touched | Implement the LLM judge and validate it against the hand-checked cases |
| Statistics | Many tools × many metrics: some "significant" results are chance | Correct for multiple comparisons; name one primary metric up front |
| Data contamination | Public Django code and fixes are likely in LLM training data | Use a private repository, or only PRs newer than the model's training date |
| Unit of review | Squashed commits stand in for PRs; tools see the commit message, not the Jira ticket or discussion | Read real PRs and ticket text, as the design says |
| Fairness of stand-ins | The engineer's rules were written by the same author as the system; the mock vendor reuses Ruff | Bring in independent tools and run the LLM reviewer with a key |
| App | The app's data file holds labels for every case, holdout included; the holdout log lives in the browser | Keep labels server-side and send only aggregates; keep the holdout log on the server |

Open questions for the requester: the maturation window length, the alarm threshold, who hand-checks labels, and the budget per evaluation.
