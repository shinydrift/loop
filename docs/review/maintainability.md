# Code organization and maintainability

Retain one application with independently deployable processes. Separate responsibilities inside it as workflows grow.

## Current behavior

The worker starts scheduled work, selects models, constructs context and records results. Slack, HTTP and the web application all need consistent rules for actions. Duplicating those rules across entry points makes behavior harder to explain.

## Recommendation

Extract a single application operation first, such as deciding an approval. Keep transport parsing in each channel, identity and authorization in a shared service, and the atomic state change in the repository. Migrate related operations only after this pattern proves useful.

## How to assess it

Submit equivalent decisions from each channel. Verify matching authorization, audit data and wake-up behavior, including two simultaneous decisions. Keep existing public APIs stable during the extraction.

[Source in Loop](../../src/loop_server/db.py) · [Review index](README.md)
