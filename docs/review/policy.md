# Policy enforcement

Give every entry point a shared way to explain why a tool was allowed, denied or held for review.

## Current behavior

The tool guard enforces available capabilities and distinguishes calls that always require approval from calls that depend on outside text. Agent construction, connection settings and conversation state also affect the decision.

## Recommendation

Pass the acting principal, agent version, capability, resource, source of context and destination to a common decision function. Record a reason and policy version. Recheck current permissions before execution, even when approval was granted earlier. Loom remains responsible for business authorization.

## How to assess it

Build a decision table covering direct requests, delegated work, schedules, external email and revoked access. Verify that the same inputs produce the same decision across Slack, HTTP and the web app.

[Source in Loop](../../src/loop_server/guard.py) · [Review index](README.md)
