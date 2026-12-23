# Sequence: one check in Review Bench v3

First a run produces stored results, then a comparison turns stored results into a report. The web page and the command line follow the same steps.

## From an order to a stored result

```mermaid
sequenceDiagram
  autonumber
  actor R as Requester
  participant UI as Page or command line
  participant PL as Planning
  participant EX as Execution
  participant T as Reviewer under test
  participant EV as Evaluation
  participant DB as Results database
  participant GT as Hidden labels

  R->>UI: reviewer, commit, period, mode,<br/>model + effort, baseline
  UI->>PL: plan
  opt dataset not built yet
    PL->>DB: review cases
    PL->>GT: labels: severity, evidence
  end
  PL->>DB: look for stored results to reuse
  Note over PL: a baseline with no result here<br/>joins the run
  PL-->>R: price, cheaper variants, who receives the code
  R->>UI: approve the price,<br/>consent to sending code
  UI->>PL: approve
  alt over budget or no consent
    PL-->>R: refused, with the reason
  else accepted
    PL->>EX: approved trials
  end
  loop every trial, every case of the mode
    EX->>T: same input, no labels
    T-->>EX: answer in its own format
    EX->>DB: findings in one format,<br/>tokens, cost, time
  end
  Note over EX: stops when the budget is spent
  EX->>EV: run finished
  GT-->>EV: labels, by a separate path
  EV->>DB: result per configuration:<br/>metrics with intervals
  EV-->>R: result stored
```

## From stored results to a report

```mermaid
sequenceDiagram
  autonumber
  actor R as Requester
  participant UI as Page or command line
  participant EV as Evaluation
  participant RP as Reporting
  participant DB as Results database
  participant GT as Hidden labels

  UI->>EV: what can this run be compared with?
  EV->>DB: results with the same dataset and mode
  EV-->>R: list, with the baseline already ticked
  opt the wanted configuration has no such result
    R->>UI: run the missing one
    Note over R,UI: a new priced plan,<br/>back to the first diagram
  end
  R->>UI: chosen configurations
  UI->>EV: compare
  GT-->>EV: labels, for paired intervals
  EV->>DB: change, interval, verdict,<br/>added late or not
  EV->>RP: totals only
  RP->>DB: report stored, never changed later
  alt fast mode
    RP-->>R: quick result
  else full mode
    RP-->>R: decision report
  end
```

## Notes

- **Price before anything runs.** A run starts only after approval, and planning itself costs nothing.
- **Two consents.** Approving the price does not allow code to leave the company. That needs its own confirmation.
- **Labels.** They are read in two places, scoring and comparison, and both are inside Evaluation. The report receives totals.
- **Comparison is separate from the run.** One stored result can appear in many comparisons, long after its run.
