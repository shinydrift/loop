# Evaluate proposed changes before approval

[Roadmap](README.md) · Phase 4. Measure improvements

## Problem

The web application can compare a saved version with the current agent. A reviewer deciding on a pending suggestion needs similar evidence before accepting it.

## Proposed change

Run the proposed revision and baseline on the same approved cases with matched tools and model settings. Isolate external writes. Report improved, unchanged and regressed cases, costs and uncertain judgments. Keep high-impact failures visible even if the average improves.

## Acceptance scenario

Use a candidate that improves wording but makes an unauthorized business promise. The review should display the regression and leave the live revision unchanged while the proposal is pending.

[Source in Loop](../../README.md#check-a-change)
