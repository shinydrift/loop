# Scope and deferred decisions

Spend engineering effort on the first complete operational workflow and the guarantees it depends on.

## Current behavior

The [deployment notes](../../README.md#where-it-stands) distinguish personal use, stand-in tests and unproven team scenarios. Those differences matter when choosing what to build next.

## Recommendation

Defer a new queue, service split, visual workflow editor, recursive delegation and broad connector expansion. Keep Loop and Loom independently versioned. Require human review for changes to shared instructions and governance.

## How to assess it

Revisit a queue replacement after measuring sustained contention or missed deadlines. Revisit service boundaries when ownership, isolation or independent scaling demands it. Add a connector when a pilot case is demonstrably blocked without it.

[Source in Loop](../../compose.yaml) · [Review index](README.md)
