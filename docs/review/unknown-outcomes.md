# Reconcile interrupted actions

[Roadmap](README.md) · Phase 1. Make execution guarantees explicit

## Problem

When a worker stops after sending a request, the provider may have committed it. The guard already avoids blindly repeating an executing action. The person still needs a way to establish the outcome.

## Proposed change

Persist a stable operation ID before dispatch. Use a provider receipt or an authoritative lookup to determine the result. Keep unresolved cases visible with an owner and evidence. Where no lookup exists, require explicit human reconciliation before another attempt.

## Acceptance scenario

Simulate a provider commit followed by a dropped response. Recover the receipt and attach it to the original action without a second write. Repeat without a receipt and verify that the case remains visibly unresolved.

[Source in Loop](../../src/loop_server/guard.py)
