# Loop review

**Keep the runtime and the separation between Loop and Loom.** The first engineering priority is to make an approved change conditional on the state the person saw. The next product investment is a durable record of each case from assignment through verified completion.

## Review notes

- [Product concept](concept.md)
- [Engineering approach](approach.md)
- [Runtime architecture](architecture.md)
- [Loop and Loom](loop-and-loom.md)
- [Product strategy and pilot](product-strategy.md)
- [Code organization and maintainability](maintainability.md)
- [Policy enforcement](policy.md)
- [Disclosure in shared conversations](disclosure.md)
- [Scope and deferred decisions](scope.md)

## Roadmap

### 1. Make execution guarantees explicit

- [Bind approval to the business change](conditional-writes.md)
- [Protect state after lease loss](worker-leases.md)
- [Reconcile interrupted actions](unknown-outcomes.md)
- [Record the effective run configuration](execution-manifests.md)
- [Test recovery across system boundaries](failure-tests.md)
- [Policy enforcement](policy.md)
- [Disclosure in shared conversations](disclosure.md)

### 2. Track work across runs

- [Persistent work items](work-items.md)
- [Waiting, follow-up and escalation](follow-up.md)
- [Verify completion and measure outcomes](verified-outcomes.md)

### 3. Show unresolved work

- [Extend the web application for open work](operations.md)

### 4. Measure improvements

- [Connect suggestions to measured improvement](learning.md)
- [Capture failures as evaluation cases](evaluation-cases.md)
- [Evaluate proposed changes before approval](version-comparison.md)
- [Monitor and reverse regressions](rollback.md)

Start with conditional writes, lease ownership and uncertain outcomes before expanding consequential automation. Use one customer operations pilot to drive the remaining phases. Each linked proposal includes a way to check the result.

## Review scope

The original review covered Loop `4df7e92`. These notes account for changes through [Loop 8cb243b](https://github.com/shinydrift/loop/tree/8cb243b) and reference [Loom fa39c5d](https://github.com/shinydrift/loom-ontology/tree/fa39c5d). The [Loom image](../../loom/Dockerfile) pins `c853ebe`, whose Git tree matches that Loom revision.

The web application, goals, bad-answer tests and version comparisons landed after the original review. Their proposals describe extensions to the existing features. See [deployment experience](../../README.md#where-it-stands) for the project's own account of what has been tried.

This is a source and design review. The scenarios are proposed checks. No live benchmarks or full test suite were run for these notes.
