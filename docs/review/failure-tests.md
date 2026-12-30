# Test recovery across system boundaries

[Roadmap](README.md) · Phase 1. Make execution guarantees explicit

## Problem

The [worker crash test](../../tests/test_crash.py) covers process death. The [edit tests](../../tests/test_edits.py) exercise changes before a recheck and interrupted calls. Combine these scenarios across the actual service boundary.

## Proposed change

Use disposable PostgreSQL and Loom instances with synthetic tickets. Add deterministic pause points around lease expiry, checkpoint publication, approval, write commit and delivery. Record action IDs, worker generations and resulting object versions.

## Acceptance scenario

For every interruption assert the final business state, action record, checkpoint and user-visible status. Include a stale approval, a lost response and two workers overlapping. A passing run status alone is insufficient.

[Source in Loop](../../tests/test_crash.py)
