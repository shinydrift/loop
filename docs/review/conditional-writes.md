# Bind approval to the business change

[Roadmap](README.md) · Phase 1. Make execution guarantees explicit

## Problem

Loop compares a second preview with the approved prior state, then calls Loom separately. Another writer can change a ticket from open to resolved before Loop applies waiting. [Loom documents this separation](https://github.com/shinydrift/loom-ontology/blob/fa39c5d/src/loom/mcp/registry.py#L942-L952).

## Proposed change

Have Loom return an opaque precondition covering the target, relevant state and action definition. Validate it within the write transaction. Reject a changed effect and require a fresh preview. Handle creates with an absence condition. Until then, describe the current check as best effort.

## Acceptance scenario

Pause after the final preview, commit a competing change, then resume. The approved call must leave the competing change intact and return a conflict. Repeat with a changed definition and unchanged row.

[Source in Loop](../../src/loop_server/edits.py)
