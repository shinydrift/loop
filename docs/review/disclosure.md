# Disclosure in shared conversations

Evaluate the destination of an answer separately from the requester’s right to read the source.

## Current behavior

Loop separates private tool state when a different participant continues a thread. A reply already posted in a shared channel remains visible. A manager’s access to a restricted report therefore needs an explicit delivery rule.

## Recommendation

Classify results by allowed audience. Carry the restriction through delegation, summaries and file generation. When the destination cannot be verified, offer the requester a private answer and show only a neutral acknowledgement publicly.

## How to assess it

Use a fictional private report in a shared thread. Check the initial answer, streamed output, follow-up by a colleague, conversation history and notifications. Confirm that restricted values never appear on a wider surface.

[Source in Loop](../../src/loop_server/conversations.py) · [Review index](README.md)
