# Loop and Loom

Keep Loop responsible for coordination and Loom responsible for business meaning, validation and data access. Their shared contract deserves the same testing as either application.

## Current behavior

Loop exposes a reviewed tool catalog, signs the acting identity and asks Loom to preview changes. Loom derives tools from object, link and action definitions. The bundled retail example permits broad access and uses synthetic data.

## Recommendation

Version the tool schema and action semantics together. Carry the business object reference, acting principal, operation ID and expected state across the boundary. Keep row and write policies in Loom. Decide who can receive the answer in Loop.

## How to assess it

Run the same ticket workflow with two principals whose rights differ. Verify reads, preview, write, audit attribution and Slack delivery. Repeat after changing the action definition between preview and execution.

[Source in Loop](../../loom/loom.yaml) · [Review index](README.md)
