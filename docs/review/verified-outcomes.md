# Verify completion and measure outcomes

[Roadmap](README.md) · Phase 2. Track work across runs

## Problem

A ticket marked resolved may still lack a customer response. A successful run proves only that execution finished.

## Proposed change

Define evidence for each completion criterion. Read the authoritative object again or obtain an explicit human confirmation for facts unavailable to Loop. Store the evidence reference, observation time and verifier. Track reopened cases and exceptions separately.

## Acceptance scenario

Complete a run with a persuasive summary and no supporting evidence. Keep the case open. Supply verified evidence and close it once. Confirm reporting distinguishes verified closures from failed and abandoned cases.

[Source in Loop](../../src/loop_server/activity.py)
