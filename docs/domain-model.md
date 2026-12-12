# Domain model (DDD)

This note applies Domain-Driven Design to the evaluation system described in [design.md](design.md). Its main point: the system's key rule, that tools never see the future, is expressed as a boundary between contexts, not as a convention.

## Ubiquitous language

| Term | Meaning |
| --- | --- |
| Review case | What a tool may see: the diff, the repository at the base commit, the ticket text written before the merge |
| Hidden label | What only evaluation sees: incident severity 0–5 and the evidence behind it (revert, follow-up fix, incident) |
| Finding | One tool comment converted to the common format: file, line, severity, text |
| Alarm | A tool raised at least one finding at or above the severity threshold on a case |
| Run | One ordered evaluation: mode, tools, baseline, dataset |
| Baseline | The tool version a change is compared against (for example, the previous prompt) |
| Holdout | Cases kept aside; their results are shown only as a summary |
| Maturation window | Recent changes are left out because they have not had time to fail yet |
| Lift | Weighted detection minus the false alarm rate: how much better than guessing |

## Core domain

The core domain is honest evaluation and ground truth labelling. Running tools is a supporting subdomain; reading Jira, Slack and git is generic.

## Bounded contexts

1. **Ground Truth.** Reads git, Jira, Slack and the incident platform and builds hidden labels. Here a PR is the history of what the change caused.
2. **Case Preparation.** Builds review cases: what a tool is allowed to see. Here a PR is the diff and the ticket at merge time, with no future.
3. **Tool Execution.** Runs cases through tools and converts their answers into Findings. Here a tool is an adapter, a price and a cache.
4. **Evaluation (core).** Matches findings with labels and computes metrics and confidence intervals.
5. **Run Management.** Accepts an order, validates it, shows the plan and cost, keeps history.
6. **Reporting.** Turns results into a quick result for an engineer or a decision report for a manager.

The same PR is three different objects in three contexts: a Review case, a Hidden label, and, for Evaluation, a case id. Ground Truth and Tool Execution share no model, so the Hidden label type does not exist where tools run.

## Context map

```mermaid
flowchart LR
    EXT[(Git, Jira, Slack, incidents)] -- ACL --> GT[Ground Truth]
    EXT -- ACL --> CP[Case Preparation]
    TOOLS[Tools under test] -- ACL: adapters --> TE[Tool Execution]
    CP --> TE
    GT -- Customer–Supplier --> EV[Evaluation · core]
    TE -- Customer–Supplier --> EV
    RM[Run Management] --> CP
    RM --> TE
    EV -- Published Language --> RE[Reporting]
```

- **Anticorruption layers** keep external models out: a ticket "with fields X, Y, Z" becomes "severity 4, source: incident". Changing the incident platform changes only the ACL. Tool adapters are the same pattern.
- **Customer–Supplier:** Evaluation dictates the shape of labels and findings it needs.
- **Published Language:** a run result has a stable format (metrics, intervals, changed cases). In the demo, the report and the app read the same JSON data.

## Aggregates and invariants

**Run** (Run Management) holds the mode, tools, baseline, dataset spec and confirmations. Invariants:

- the baseline is one of the run's tools;
- a tool that sends code to an external service requires explicit confirmation;
- holdout results are shown only as a summary, in both modes;
- the mode is set per run, not per user role.

**Dataset** (Case Preparation) is an immutable snapshot: the repository at a commit plus the PRs before it, minus the maturation window. A dataset is never changed, only rebuilt as a new version, so all tools are compared on the same material.

**Tool Version** (Tool Execution): a new prompt is a new version, never an edit. The output cache relies on this.

**Case Label** (Ground Truth): severity plus links to evidence.

**Value objects:** `Severity(1–5)` (knows that ≥ 3 is an alarm), `CommitRef`, `DatasetSpec(end commit, depth)`, `Finding`, `MetricValue` with `ConfidenceInterval`, `Lift`, `CostEstimate`.

**Domain services:** matching findings with labels, bootstrap intervals, run cost estimate.

**Domain events:** `DatasetBuilt` → `RunRequested` → `RunPlanned` → `RunConfirmed` → `ToolOutputsCollected` → `RunScored` → `ReportPublished`. Reporting reacts to `RunScored` instead of calling the scorer directly.

## What this reveals in the current design

- **The Sampler lives inside the Runner.** Selecting cases and separating the holdout is a fairness rule, not an execution detail. It belongs in Evaluation or run preparation; otherwise the Runner knows which cases are in the holdout.
- **The Reporter lives inside the Evaluation API.** A separate Reporting context with a published format lets reports change without touching the API.
- **Labels are visible in the demo app's data.** In DDD terms this breaks the Ground Truth boundary. The fix is to keep labels server-side and send only aggregates.
