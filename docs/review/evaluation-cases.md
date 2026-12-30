# Capture failures as evaluation cases

[Roadmap](README.md) · Phase 4. Measure improvements

## Problem

People can already turn a bad answer into a test. Repeated failures and missed goals can supply candidates for review.

## Proposed change

Group similar observations and propose a minimal case with input, expected behavior and failure reason. Preserve access restrictions, remove unnecessary personal data and require review before adding a shared case. Prefer fixed assertions for observable actions.

## Acceptance scenario

Feed three similar failures and one unrelated incident into the process. Review two distinct candidates. Rejecting one must leave the active suite unchanged. Confirm private content is absent from shared fixtures.

[Source in Loop](../../src/loop_server/bad_answers.py)
