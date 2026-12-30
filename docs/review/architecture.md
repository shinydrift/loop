# Runtime architecture

Keep the PostgreSQL queue, separate worker processes and synchronous graph checkpoints. They fit the current scale and let a waiting run release its worker slot.

## Current behavior

A thread orders messages. A run holds the request, attempt and lease. The graph stores intermediate progress. An action records a proposed side effect and the human decision. These records have different lifetimes and can disagree after an interruption.

## Recommendation

Document which record governs each transition. The queue determines who may work, the checkpoint determines where to resume, and the action record determines whether a call may start. The external system determines whether a write committed.

## How to assess it

Extend the existing [process crash test](../../tests/test_crash.py) to interrupt a run before approval, during a write and after the external commit. Inspect both the next answer and the next message in the thread.

[Source in Loop](../../src/loop_server/worker.py) · [Review index](README.md)

## Execution path

```mermaid
flowchart TD
    Channels[Slack, HTTP, email, pull requests and schedules] --> Queue[PostgreSQL queue]
    Queue --> Worker[Worker with lease]
    Worker --> Graph[Agent graph]
    Graph <--> State[Conversation checkpoints]
    Graph --> Guard[Tool guard]
    Guard --> Decision[Approval record]
    Decision --> Queue
    Guard --> Tools[Loom, sandbox and connected systems]
    Worker --> Result[Run result and events]
    Result --> Delivery[Channel delivery]
```

See [worker leases](worker-leases.md) and [interrupted actions](unknown-outcomes.md) for the two recovery boundaries.
