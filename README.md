# loop

A server that keeps an agent working between messages, crashes and restarts.

An HTTP API puts runs in a Postgres queue, and workers carry them out with
[Deep Agents](https://github.com/langchain-ai/deepagents), saving each step. If a worker
dies, another one continues the run from the last saved step. Guardrails outside the prompt
decide which tools run, which wait for a person, and how much a run may spend.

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

| Request | What it does |
|---|---|
| `POST /runs` | Queue a message for the agent |
| `GET /runs/{id}` | Status and answer |
| `GET /threads/{id}/runs` | Every run in a conversation |
| `GET /runs/{id}/actions` | Tool calls that need, or needed, a person's yes |
| `POST /runs/{id}/actions/{action_id}/decision` | `{"approve": true}`, or `false` with a `note` |
| `POST /runs/{id}/stop` | Stop the run |
| `GET /runs/{id}/events` | The run log: attempts, tool calls, decisions and model costs |

After an update, run `loop-server migrate` again before you restart the API and workers.

## How it behaves

- **One run at a time per thread, in order.** Different threads run side by side.
- **Leases.** A worker renews its claim on a run while it works. After 30 silent seconds
  (`LOOP_LEASE_SECONDS`) another worker may take over.
- **A step that was cut off runs again.** Finished steps do not. Actions that need approval
  are the exception: see below.
- **A frozen worker can overlap briefly.** If a worker's whole process is paused past its
  lease and then wakes, it may finish the step it was on before it notices. It cannot
  change the run's status or result.
- **Failures** are retried with growing delays, up to 5 attempts (`LOOP_MAX_ATTEMPTS`).
- **No shell.** The agent's files live inside its saved state.

## Guardrails

- **Tools are blocked unless listed.** [`agent.py`](src/loop_server/agent.py) gives each tool
  a rule. `ALLOW` runs at once, and may run twice after a crash. `ASK` waits for a person.
  Give `ASK` to every tool that changes something outside the server. No such tool ships yet.
- **An approval covers one call, once.** The run waits until every pending action has an
  answer. An approved action that fails or is cut off is never repeated. The agent is told
  what is known and has to ask again. Later messages in the thread wait too.
- **Spend caps.** No new model call starts once a run has spent `LOOP_MAX_RUN_USD` ($1) or the
  day, in UTC, has reached `LOOP_MAX_DAY_USD` ($10). Calls already under way finish, so
  spending can pass a cap by one call per active run. A call cut off by a crash or a stop is
  billed by the provider but not counted here, so set a limit there too.
- **Stopping takes about two seconds** on a running run. A tool call already in progress may
  still take effect.
- **The run log holds tool arguments and results**, shortened. Treat the database as private.
- **One API key does everything**, including approving. Give it only to people who may approve.

All settings are in [`config.py`](src/loop_server/config.py).

## Test

The tests empty their database, so they use a separate one whose name must end in `_test`.

```bash
docker exec loop-postgres createdb -U postgres loop_test
export LOOP_TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/loop_test
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

They use a scripted model and need no model key. `tests/test_crash.py` kills a real worker
process in the middle of a run and checks that a second one finishes it. `tests/test_guard.py`
covers the guardrails.
