# Persistent work items

[Roadmap](README.md) · Phase 2. Track work across runs

## Problem

Agent goals already measure performance across runs. A specific delayed order still needs an owner, history and next action across several runs.

## Proposed change

Add a work item with an objective, owner, agent, Loom object reference, due date, next review, state and completion evidence. Link runs to it optionally. Start with one open case per responsibility and business object. Keep ordinary chat unchanged.

## Acceptance scenario

Open one case from two duplicate events. Restart the worker, investigate in a second thread and record a follow-up. The original case should retain the history and stay open until its success criteria are met.

[Source in Loop](../../src/loop_server/goals.py)

## Example case

```yaml
id: case_123
objective: Confirm delivery of a delayed order
owner: support@example.com
agent: customer-support
subject:
  objectType: Order
  key: o123
state: waiting_external
nextReviewAt: "2027-01-04T09:00:00Z"
dueAt: "2027-01-05T17:00:00Z"
successCriteria:
  - Delivery confirmed
  - Customer informed
```

This proposed record connects [follow-up](follow-up.md) to [verified completion](verified-outcomes.md). A team-level goal can then measure the proportion of cases resolved by their deadline.
