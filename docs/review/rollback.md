# Monitor and reverse regressions

[Roadmap](README.md) · Phase 4. Measure improvements

## Problem

Version comparison and restoration already exist. Changes in case mix, tool behavior and model selection can obscure whether an instruction helped.

## Proposed change

Choose a primary outcome, guardrail and review window before rollout. Link observations to the effective configuration. Compare comparable workloads, show sample sizes and identify missing evidence. Let an authorized owner restore a prior revision while retaining audit history.

## Acceptance scenario

Introduce a regression into a test agent. Identify the affected version, restore the earlier one and verify new runs use it. Confirm current permissions remain enforced. Restoring instructions cannot undo completed external actions.

[Source in Loop](../../src/loop_server/goals.py)
