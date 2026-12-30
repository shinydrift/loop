# Protect state after lease loss

[Roadmap](README.md) · Phase 1. Make execution guarantees explicit

## Problem

Queue completion checks a lease token. Graph checkpoints use a conversation identifier. A paused worker resuming after takeover could still write progress. This is a risk inferred from the implementation.

## Proposed change

Require the current execution generation when committing checkpoints, claiming approved actions or saving handovers. Validate ownership in the same transaction as each protected mutation. Treat calls already in flight separately through [reconciliation](unknown-outcomes.md).

## Acceptance scenario

Suspend worker A beyond lease expiry. Let B advance, then resume A. Verify the next turn sees B’s checkpoint, exactly one action was claimed and A cannot advance the thread.

[Source in Loop](../../src/loop_server/worker.py)
