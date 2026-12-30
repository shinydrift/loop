# Engineering approach

Keep deterministic decisions in application code. Give the model room to interpret requests, investigate evidence and propose actions.

## Current behavior

Email drafting illustrates the division. Application code identifies the conversation and checks whether a newer email supersedes the draft. The model supplies the language. The person controls sending.

## Recommendation

For each new capability, document who can invoke it, what data it reads, where the result goes, how to approve a change and what happens after an interruption. Enforce those rules at execution time across channels.

## How to assess it

Exercise a normal call, a denied call, an approval interrupted by a restart and a provider timeout. Check persisted state and external effects alongside the agent’s reply.

[Source in Loop](../../src/loop_server/email.py) · [Review index](README.md)
