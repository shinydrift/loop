# loop

A server that keeps an agent working between messages, crashes and restarts.

This is phase 1, the durable core: an HTTP API puts runs in a Postgres queue, and workers
carry them out with [Deep Agents](https://github.com/langchain-ai/deepagents), saving each
step. If a worker dies, another one continues the run from the last saved step.

## Run it

You need [uv](https://docs.astral.sh/uv/), Postgres 16 and a model provider key.

```bash
docker run -d --name loop-postgres -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=loop \
    -p 127.0.0.1:5432:5432 postgres:16
cp .env.example .env            # then set LOOP_API_KEY
export ANTHROPIC_API_KEY=...    # the model key is read from the environment, not .env

uv run loop-server migrate
uv run loop-server api          # in one terminal
uv run loop-server worker       # in another; start as many as you like
```

```bash
curl localhost:8000/runs -H "Authorization: Bearer $LOOP_API_KEY" \
    -H "Content-Type: application/json" -d '{"message": "What time is it in Tokyo?"}'
```

The reply holds the run's `id` and `thread_id`. Read the result from `GET /runs/{id}`. Send
the `thread_id` with the next message to continue the conversation. To retry a request
safely, send the same `Idempotency-Key` header with it.

## How it behaves

- **One run at a time per thread, in order.** Different threads run side by side.
- **Leases.** A worker renews its claim on a run while it works. After 30 silent seconds
  (`LOOP_LEASE_SECONDS`) another worker may take over.
- **A step that was cut off runs again.** Finished steps do not. A tool that changes
  something outside the server must therefore be safe to call twice.
- **A frozen worker can overlap briefly.** If a worker's whole process is paused past its
  lease and then wakes, it may finish the step it was on before it notices. It cannot
  change the run's status or result.
- **Failures** are retried with growing delays, up to 5 attempts (`LOOP_MAX_ATTEMPTS`).
- **No shell.** The agent's files live inside its saved state.

All settings are in [`config.py`](src/loop_server/config.py).

## Test

The tests empty their database, so they use a separate one whose name must end in `_test`.

```bash
docker exec loop-postgres createdb -U postgres loop_test
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

They use a scripted model and need no model key. `tests/test_crash.py` kills a real worker
process in the middle of a run and checks that a second one finishes it.
