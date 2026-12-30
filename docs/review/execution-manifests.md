# Record the effective run configuration

[Roadmap](README.md) · Phase 1. Make execution guarantees explicit

## Problem

A versioned agent can still run with different models, skills, tools or runtime settings across attempts. That makes unexpected results difficult to explain.

## Proposed change

Record the resolved agent version, model, skill revisions, tool schema digest, knowledge reference, policy revision and build ID. Save differences on resume. Keep secrets and raw private context out of the manifest. Recheck current access and budgets on every attempt.

## Acceptance scenario

Pause a run, change the chosen model and revoke a capability. Resume and verify that the trace explains the model choice and the revoked tool stays blocked.

[Source in Loop](../../src/loop_server/worker.py)
