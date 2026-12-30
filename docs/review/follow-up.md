# Waiting, follow-up and escalation

[Roadmap](README.md) · Phase 2. Track work across runs

## Problem

A run can wait for approval. A business case may also wait for a customer, warehouse or another team for days.

## Proposed change

Persist the expected event, correlation key, next review time and escalation owner. Wake the case on a matching event or deadline. Process duplicate signals idempotently. Recheck the case state before scheduling work and stop reminders after closure.

## Acceptance scenario

Deliver a reply at the same moment as a deadline. Only one follow-up should be queued. Test a missed deadline during downtime, a late duplicate and a case whose original owner has left.

[Source in Loop](../../src/loop_server/schedules.py)
