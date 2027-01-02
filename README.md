<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/logo/logo-white.svg">
    <img src=".github/logo/logo-black.svg" alt="loop" height="80">
  </picture>
</h1>

A server that keeps a team's agents working between messages, crashes and restarts.

You talk to loop in Slack. It answers itself, or asks one of the agents that your team made, each with its
own instructions, tools and model. Agents also start by themselves: on a schedule, with a new email, or
with a new pull request. In a [web application](#the-web-application), people see what was done, step by
step, and set everything up. Programs use an [HTTP API](#run-it).

- **Work survives when a part stops.** Each run waits in a Postgres queue, and
  [Deep Agents](https://github.com/langchain-ai/deepagents) saves each step. If a worker dies, another one
  goes on from the last saved step.
- **What agents may do is decided in code, not in the prompt.** [Guardrails](#guardrails) say which tools
  run, which wait for a person's yes, and how much may be spent.
- **Each person works with their own access.** An agent reads GitHub, email or another system as the
  person it works for.

## What it can do

| | |
|---|---|
| Talk | [Slack](#connect-slack), and the [API](#run-it), with [answers as they are written](#following-an-answer) |
| Look and decide | The [web application](#the-web-application): conversations, approvals, health, agents and settings |
| Have agents | [Made by asking loop](#your-own-agents) or in the browser, with versions, roles, shared [skills](#skills) and a [model each](#models-and-spending-limits) |
| Work by itself | On [schedules, new email and new pull requests](#what-starts-an-agent), such as [reply drafts in Gmail or Outlook](#email-drafts) and [summaries in Slack](#pull-request-summaries) |
| Follow a job through | [Work items](#work-items) stay open over many conversations, until a person agrees that the job is done |
| Look things up | [GitHub](#your-own-github-access), the [web](#searching-the-web), the team's [documents](#documents), and [business data](#business-data) in [Loom](https://github.com/shinydrift/loom-ontology), which it can also [change after a yes](#changing-business-data) |
| Use other systems | Those with an [MCP server](#connecting-other-systems), connected without a restart |
| Calculate and work with files | [Files that you send](#files-that-you-send) in Slack or by email, [Python, Bash and JavaScript in a sandbox](#running-code) that reaches only packages, and [files to download](#files-to-download) |
| Remember | [Notes](#memory) about each person, what [an agent knows](#what-an-agent-knows), and [earlier conversations](#long-conversations) |
| Get better | [Suggestions](#dreaming) in the morning, [goals](#goals) that agents share, and [tests](#check-a-change) that check them, now and as it was before a change |
| Choose models | [Claude, GPT and Gemini](#choose-a-model), or [your own Claude plan](#your-own-claude-plan) if only you use loop |

## Where it stands

loop is young: it was begun in December 2026, and so far one person uses it, on one computer. This is how far
it was on 29 December 2026. All of the above is built, but not all of it has been proven in use.

- **In real use**: conversations in Slack, email drafts, pull request summaries, an agent on a weekday
  schedule, reading GitHub, searching the web, running code, the nightly rereading of conversations, and the
  web application, with Gemini and Claude models.
- **Built, but not yet seen working with real models or services**: tests started in the web application,
  goals that a model reads, drafts in [Outlook](#outlook), [plugins](#plugins), [work items](#work-items), answers streamed through the API, changes to business data, and the
  suggestions for admins from what a team ran into. The automated tests use stand-ins for these.
- **Not tried**: a team of several people, a cluster such as EKS, and a company's own business data, as only
  made-up examples come with loop. Many people at once were only tried in load tests, with stand-in models.
- **Not there yet**: a message to anyone when loop or a backup stops working, answers to Slack messages
  that were sent while the `slack` part was off, sending email or writing to people outside the team,
  opening files from Slack, and searching documents by meaning.

## The parts

[`compose.yaml`](compose.yaml) has all parts. Those without a profile always run. Add the others by their
profile, and name every profile that you use each time, such as
`docker compose --profile slack --profile ui up --build`.

| Part | What it does | Profile |
|---|---|---|
| `postgres`, `migrate`, `backup` | The database, its updates, and a [daily copy](#backups) | |
| `api` | The HTTP API, on port 8000 | |
| `worker` | Runs the agents | |
| `sandbox` | Runs the [code](#running-code) that agents write | |
| `packages` | Fetches packages from PyPI and npm for that code, and nothing else | |
| `slack` | Connects to [Slack](#connect-slack) | `slack` |
| `ui` | The [web application](#the-web-application), on port 8001 | `ui` |
| `email` | Watches inboxes in [Gmail and Outlook](#email-drafts) and saves drafts | `email` |
| `github` | Watches repositories for [new pull requests](#pull-request-summaries) | `github` |
| `loom`, `knowledge`, `loom-upkeep` | [Business data](#business-data), [what agents know](#what-an-agent-knows), and their [upkeep](#upkeep-of-looms-data) | `loom` |
| `documents` | Searches the team's [documents](#documents) | `documents` |
| `relay` | Answers through [your own Claude plan](#your-own-claude-plan) | `claude` |

The server's code is in [`src/loop_server`](src/loop_server), the pages of the web application in
[`web`](web), and the tests in [`tests`](tests) and [`evals`](evals).

## Run it

You need Docker and a model provider key.

```bash
git clone https://github.com/shinydrift/loop.git && cd loop
cp .env.example .env      # then set LOOP_API_KEY and ANTHROPIC_API_KEY in it
docker compose up --build
```

This starts the [parts](#the-parts) without a profile: the database with its backup, the API on port 8000,
one worker, and the sandbox with its way to packages. Only your computer can reach them. The data survives `docker compose down`; adding `-v` deletes it, with its
[backups](#backups).
The agent works, and scheduled tasks run, only while your computer is awake.

To set up the rest, [connect Slack](#connect-slack), [name the first admin](#your-own-agents), and turn on
the [web application](#the-web-application). To try loop without them, ask through the API:

```bash
curl localhost:8000/runs -H "Authorization: Bearer <your LOOP_API_KEY>" \
    -H "Content-Type: application/json" -d '{"message": "What time is it in Tokyo?"}'
```

The reply holds the run's `id` and `thread_id`. Read the result from `GET /runs/{id}`. Send
the `thread_id` with the next message to continue the conversation. To retry a request
safely, send the same `Idempotency-Key` header with it.

| Request | What it does |
|---|---|
| `GET /agents` | The agents, and whether each takes messages |
| `POST /runs` | Queue a message for loop, or for the `agent` with this name |
| `GET /runs/{id}` | Status and answer |
| `GET /runs/{id}/stream` | [Follow a run](#following-an-answer), with the answer while it is written |
| `GET /threads` | Conversations, the newest first, 50 at a time. `show` can be `failed` or `waiting`, and `agent` a name. For more, send `next` as `before` |
| `GET /threads/{id}/runs` | Every run in a conversation |
| `GET /waiting` | All that waits for a yes, with what exactly would happen |
| `GET /runs/{id}/files`, `GET /runs/{id}/files/{file_id}` | The [files](#files-to-download) that came with the answer |
| `GET /runs/{id}/actions` | Tool calls that need, or needed, a person's yes, also those of an agent that loop asked |
| `POST /runs/{id}/actions/{action_id}/decision` | `{"approve": true}`, or `false` with a `note` |
| `POST /runs/{id}/stop` | Stop the run |
| `GET /runs/{id}/events` | The run log: attempts, tool calls, decisions and model costs |

A conversation stays with the agent that it began with. The agent's setup decides on the model, so a
request cannot choose one.

### Following an answer

`POST /runs` with the header `Accept: text/event-stream` answers with server-sent events until the run
is over. `GET /runs/{id}/stream` does the same for a run that is there already:

```bash
curl -N localhost:8000/runs -H "Authorization: Bearer <your LOOP_API_KEY>" \
    -H "Content-Type: application/json" -H "Accept: text/event-stream" \
    -d '{"message": "What time is it in Tokyo?"}'
```

| Event | What it holds |
|---|---|
| `status` | The run, at first and whenever its status changes |
| `step` | A line of the run log, as in `GET /runs/{id}/events` |
| `text` | The next piece of `text`. With `"new": true`, it replaces what came before, as when the model wrote something, used a tool and now writes its answer |
| `waiting` | The `actions` that need a yes. The stream goes on once they are decided |
| `done` | The run with its whole answer, which is the one that counts. It is the last event |

- **After a lost connection**, ask for `GET /runs/{id}/stream` again, with the id of the last step as
  `Last-Event-ID`. The steps go on from there, and the text begins anew.
- The text comes about three times a second. An answer that loop passes on from another agent comes in
  one piece, and so does the answer to a message that was sent in Slack.
- Changing the settings ends open streams, as the API starts again.

### Keys

**Everyone makes their own keys** in the [web application](#the-web-application), under Settings, For
you. A key only reads or does all that its person may do, works for a week up to a year, and stops at
once when they remove it or [leave](#your-own-agents). loop shows it once and keeps only a hash.

- **With a person's key, they see and decide only what is theirs**, admins too, and the log says who
  decided.
- **A key that does more than read can change agents**, also by asking loop in words and then saying yes
  to it. So give it only to what you trust as much as yourself.
- `LOOP_API_KEYS=ann@example.com=<key>,ben@example.com=<key>` still gives people keys without the web
  application. Those do all that the person may do, and work until you take them out, also after the
  person left.
- `LOOP_API_KEY` sees and decides everything in conversations, so keep it to yourself. It belongs to
  nobody, so it cannot change how loop is set up.

### Changing agents and settings

These need the key of a person, and go by that person's [role](#your-own-agents), as in the web application. A
change is made at once, without another look at it. An unknown field is refused.

| Request | What it does |
|---|---|
| `GET /agents/{name}` | How an agent is set up, its versions and what it knows |
| `POST /agents` | Add one: `name`, `instructions`, and if needed `tools`, `skills`, `cron`, `timezone`, `watch_repositories`, `watch_inbox`, `runs_as`, `channel` |
| `PATCH /agents/{name}` | Change any of those but the name. Send the `version` that you read to have it refused if someone else was faster |
| `PUT /agents/{name}/name`, `/owner`, `/paused`, `/model` | Change that one thing, such as `{"paused": true}` |
| `POST /agents/{name}/restore` | Go back to the version with this `number` |
| `POST /agents/{name}/agree` | Let it run as you, or not: `agree`, and the `version` that you read |
| `POST /agents/{name}/knowledge`, `DELETE /agents/{name}/knowledge/{id}` | Teach it a `text`, or make it forget one |
| `DELETE /agents/{name}` | Remove it |
| `GET /channels` | The Slack channels that your agents' answers can go to |
| `GET /skills`, `GET`, `PUT` and `DELETE /skills/{name}` | Skills, with `description` and `text` |
| `POST /skills` | Add a [whole skill](#skills) from a zip file, which is the body. `?replace=true` puts it in the place of the one with its name |
| `GET`, `PUT` and `DELETE /skills/{name}/files/{path}` | One of its files, as it is |
| `GET /people`, `PUT /people/{email}` | Who has which `role` |
| `GET /settings`, `PATCH /settings/loop`, `PUT /settings/model`, `PATCH` and `DELETE /settings/limits` | What loop does for everyone, its model and the spending limits |
| `GET` and `POST /connections`, `GET` and `DELETE /connections/{name}` | [All tools](#how-tools-may-be-used), by set. Add another system with `name`, `url` and `links_to` |
| `PATCH /connections/{name}/tools` | `{"tools": {"<tool>": "ask"}}`, or `at_once`, `always` or `off` |

Signing in at another system needs a browser. Goals, suggestions, evals and health are only in the web
application. `http://localhost:8000/docs` describes each request.

### Changing settings

Edit `.env` and save. Within about 15 seconds, each part checks the new settings, including
whether the services accept the keys, and restarts with them. Work that was under way carries on
from its last saved step.

- **If an edit does not work, nothing restarts.** The server goes on with the earlier settings
  and logs the reason. To see it, run `docker compose logs --since 5m`, or test the file with
  `docker compose run --rm worker loop-server check worker api`.
- **If the server starts while `.env` is broken**, it waits for a fix.
- Changes to `compose.yaml` or the code still need `docker compose up --build`.

To work on the code, run the parts without containers, using
[uv](https://docs.astral.sh/uv/):

```bash
docker compose -f compose.yaml -f compose.dev.yaml up -d postgres    # opens its port
uv run loop-server migrate      # again after each update
uv run loop-server api          # in one terminal
uv run loop-server worker       # in another; start as many as you like
```

## Choose a model

Set `LOOP_MODEL` in `.env`, and the key of its provider. The server switches by itself.

| `LOOP_MODEL` | Key | Input / output, $ per million tokens |
|---|---|---|
| `anthropic:claude-opus-5-6` (default) | `ANTHROPIC_API_KEY` | 4 / 20 |
| `anthropic:claude-sonnet-5-6` | `ANTHROPIC_API_KEY` | 2 / 10 |
| `openai:gpt-6.3-astra` | `OPENAI_API_KEY` | 8 / 40 |
| `openai:gpt-6.2-sol` | `OPENAI_API_KEY` | 2 / 10 |
| `openai:gpt-6-luna` | `OPENAI_API_KEY` | 0.10 / 0.50 |
| `google_genai:gemini-4-carbon` | `GOOGLE_API_KEY` | 4 / 20 |
| `google_genai:gemini-4-neon` | `GOOGLE_API_KEY` | 3 / 15 |
| `google_genai:gemini-4-hydrogen` | `GOOGLE_API_KEY` | 1.50 / 7.50 |
| `google_genai:gemini-3.8-flash` | `GOOGLE_API_KEY` | 1.50 / 7.50 |
| `google_genai:gemini-3.6-flash` | `GOOGLE_API_KEY` | 1.50 / 7.50 |

- **Use a paid Google key.** On its free tier, Google uses what you send to improve its products.
- **Prices are from December 2026** and are what the spend caps count with. For Gemini they
  err on the high side: the Flash models cost half until January 2027, and new input to Gemini 4
  counts at 1.25 times its price, as Google does not report cache writes. Correct a price, or
  add a model, with `LOOP_PRICES`.
- **You can switch at any time.** Conversations go on with the new model, which sees the earlier
  messages but not the earlier model's private reasoning.
- This model serves everything: Slack, the API, email and pull request summaries. Admins can [choose
  another one](#models-and-spending-limits) for loop itself or for one agent.

### Your own Claude plan

If you are the only person who uses loop, it can answer through Claude Code, signed in to your own
Claude account, within the limits of your plan instead of with paid API credits. Claude Code runs as
one of loop's parts, the [relay](relay), and starts, stops and recovers with the others.

1. In your account's usage settings on claude.ai, turn off usage credits, also called extra usage.
   They cost money once the plan is used up.
2. Set these in `.env`, but leave `LOOP_MODEL` as it is for now:

   ```bash
   LOOP_CLAUDE_PERSON=<your email address in Slack>
   LOOP_CLAUDE_RELAY_KEY=<the output of: openssl rand -hex 32>
   ```
3. Sign in, once. Open the link that this shows, and paste the code that you get:

   ```bash
   docker compose build relay
   docker compose run --rm relay claude auth login --claudeai
   ```
4. Start it with the other parts that you use, by adding `--profile claude`, such as
   `docker compose --profile slack --profile claude up --build`. `docker compose logs relay` then says
   "Ready, with the Claude plan".
5. In `.env`, set `LOOP_MODEL=claude_plan:claude-sonnet-5-6`, or `claude_plan:claude-opus-5-6`, which
   uses up the plan faster. To go back, put the earlier model there.

- **It works for you alone.** loop refuses to use the plan for messages, schedules, inboxes and agents
  of anyone but `LOOP_CLAUDE_PERSON`, and for requests with `LOOP_API_KEY`, which names nobody. Use a
  key from `LOOP_API_KEYS` instead.
- **Drafts for your own inbox and summaries of new pull requests use it too.** That means the inbox
  with the address in `LOOP_CLAUDE_PERSON` or that you connected in Slack, and
  agents that run as you. Others decide how many of those come in, so
  they stop for the day at `LOOP_MAX_OUTSIDE_DAY_USD`. Lower it to keep more of the plan for yourself.
- **Why:** Anthropic [lets you](https://code.claude.com/docs/en/legal-and-compliance) sign in to
  Claude Code with your own plan, and [counts](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan)
  what scripts do with it towards the plan. It does not let developers serve others through a plan,
  asks those who build products to use an API key, and expects ordinary, individual use. It does not
  say where a personal assistant like this falls, and can act without notice. For a second person, or
  for customers, use a key.
- **Your sign-in stays with Claude Code**, in a volume that only the relay has, whose name ends in
  `claude-sign-in`. Guard it like a password. The parts that run agents' code, read email or talk to
  Slack cannot reach it, and only the worker can reach the relay. The relay does not read it, and
  refuses to work with an API key, which would cost credits. To undo it, run
  `docker compose run --rm relay claude auth logout`.
- **Signing in is separate from the Claude Code on your computer.** If the sign-in ends, loop says so in
  Slack. Then repeat step 3. Nothing has to be restarted.
- **loop's own rules stay in charge.** Claude Code gets none of its own tools, settings, hooks or
  memory. It can only ask for loop's tools, and loop then blocks, asks you, or runs them as always.
- **When the plan is used up**, loop says so in Slack, and goes on by itself once the plan's limit
  starts over. That can be hours, or days for a weekly limit. Your other use of Claude
  counts towards the same limits. If usage credits are on, the relay stops after the first answer
  that used them.
- **The spend caps still count**, with what the API would have cost. So `loop-server usage` shows more
  than you pay, and a cap can stop loop although nothing was charged.
- Claude gets the conversation as text, not in the API's own form, so it may do a little worse than
  with a key.
- **[Tests](#check-a-change) can use it too**, for your own agent, and only you can start them. The people
  in them are made up, so nobody else is served, but Anthropic's pages do not mention such tests. Conversations then
  run one after the other, and end when the plan is used up. All of it counts towards your limits, so
  start with one test. To test an agent that is meant for customers, use a key.
- **Its log has one line for each answer**, without what was asked or said. Claude Code does not update
  itself there. Its version is in [`relay/Dockerfile`](relay/Dockerfile).
- Stopping a run does not stop an answer that Claude Code has begun.

## Connect Slack

1. At [api.slack.com/apps](https://api.slack.com/apps), create an app from a manifest and paste
   [`slack-manifest.yaml`](slack-manifest.yaml).
2. Under Basic Information, create an app-level token with `connections:write`. Put it in
   `.env` as `LOOP_SLACK_APP_TOKEN`.
3. Install the app to your workspace. Put the bot token in `.env` as `LOOP_SLACK_BOT_TOKEN`.
4. Run `docker compose --profile slack up --build`, or `uv run loop-server slack` next to the
   worker.

If you made the app earlier, compare its permissions under **OAuth & Permissions** with the
manifest, add what is missing under **Bot Token Scopes**, and install the app again:

- `users:read.email`: without it, loop cannot tell who is asking.
- `channels:history` and `groups:history`: without them, loop cannot read the thread it is mentioned
  in, in public and in private channels.
- `files:read`: without it, loop cannot open the [files that people attach](#files-that-you-send), and says so.
- `files:write`: without it, loop cannot put [files that agents make](#files-to-download) into the
  thread, and says where to download them instead.
- `channels:read` and `groups:read` are optional: with them, the [web application](#the-web-application)
  shows channels by their names.

It connects out to Slack, so it needs no public address. Then:

- **Send it a direct message, or mention it in a channel** it was invited to. It
  always answers in the thread of your message, and each Slack thread is its own conversation. So
  reply in the thread to go on, or send a new message to start afresh. In a channel, every message
  needs a mention.
- **Mention it in a thread that people already wrote in**, and it reads what it has not seen there
  yet: "@loop, what did we decide?" Of a very long thread, it gets the first message and the newest.
- **The eyes on your message** mean that loop is working on it. They go away with the answer. If that
  takes longer than a minute, it says so once in the thread.
- **Say "new conversation"** in a thread to start afresh there. See [Long conversations](#long-conversations).
- **Ask for something later or regularly**, such as "every weekday at 9, summarise this". The
  answer arrives in the same thread. Repeating work runs at most once an hour. In a direct message,
  loop can list and cancel what you booked in any of your direct messages with it.
- **Say "stop"** in a thread to end whatever is running there. As a new direct message, it ends
  everything that is running in your direct messages.

Rules for a team:

- **People are known by their email address**, here the one in their Slack profile. So notes, roles
  and connected accounts stay with the same person in every system that is added. Someone whose
  address changes has to be given their role again, and to connect again.
- Only full members of the workspace can use it. Guests, other workspaces and bots cannot.
- Only the person who asked can approve or decline an action. For scheduled work, that is the
  person who booked it.
- Everyone in a channel thread shares that conversation, and any of them can stop it or cancel
  its schedules.
- It sees only messages sent to it and, when it is mentioned in a thread, the rest of that thread. It
  does not look at the rest of the channel, though the permissions for threads would let it, and it
  cannot open files.
- **What others wrote in a thread could be meant to trick it.** So once it read that, it asks before
  it changes your notes or schedules, and its answers keep no links except to GitHub.
- **Each message runs as the person who sent it**, with their access for every tool, also in a thread
  where others wrote. Everyone in the thread sees the answer, and what others wrote there could still
  steer it. So for something private, send it a direct message.
- **What a tool returned stays with the person whose access it used.** When someone else goes on in
  the thread, loop knows the messages and answers so far, but not what it looked up for the other
  person. It looks that up again, with the access of the one who asks now.

A turn of repeating work is skipped while the one before is unfinished. Turns missed while the
server was down run once. A crash at the wrong moment can post an answer twice, but not lose it.

## The web application

A part of its own shows in the browser what loop and its agents did, and is where people set them up.
Whatever can be changed by asking loop in Slack can be changed there too. People sign in with Google,
and need no Slack for it.

- **Conversations**: what was asked and answered, and under each answer the steps in between, with how
  long they took and what they cost. Pick a step to see what went into it and what came back. When loop asked an agent, that is
  the question, the answer and the agent's own steps. What still runs can be stopped there. Under "In the
  background" is what loop does for itself, such as [dreaming](#dreaming).
- **Waiting for you**: what agents may do only once you say yes. Answer there or in Slack; the first
  answer counts.
- **[Work items](#work-items)**: jobs that are still open, what each one waits for, and what is overdue.
- **Agents**: all agents with what each is for, what starts it, its model and its last 7 days. On an
  agent's page are its schedule and model, instructions, tools, skills, its earlier versions, and
  [what it knows](#what-an-agent-knows). People can add, change, rename and hand over agents there, and
  choose when they run, in which Slack channel they answer, and as whom they run. Each can have an icon
  and a color, by which the pages show it.
- **[Skills](#skills)**: the guides that agents share.
- **[Tools](#how-tools-may-be-used)**: all that agents can use, by system, with how each one may be used. Also
  your own accounts, such as Gmail and GitHub, which nobody else sees.
- **Health**: what needs a look now, how many runs there were and how many failed, what was spent each
  day, how long each agent takes, which tools fail or are slow, and which [limits](#goals) you set. An agent needs a look when it has
  not succeeded since it last failed. So do runs that no worker takes, spending near the daily limit, and
  whatever waits for a yes.
- **[Goals](#goals)**: what should be true of an agent's answers, for any number of agents, and whether it is.
- **Suggestions**: what loop [suggested](#dreaming) to you, to approve or decline there as in Slack, and
  what became of it. Admins also see what people ran into, without names.
- **[Evals](#check-a-change)**: tests that show whether an agent still does its job. People add, change, run
  and remove them there. Each result has what was said, what happened, and which goals were met and why.
- **People**: who has which [role](#your-own-agents).
- **Settings**: for everyone, what loop itself should always do, its model, and the
  [spending limits](#models-and-spending-limits). For you, what loop remembers about you and the work that
  you booked, which nobody else sees.

To set it up:

1. It uses the OAuth client from [Email drafts](#email-drafts), so `LOOP_GMAIL_CLIENT_ID` and
   `LOOP_GMAIL_CLIENT_SECRET` have to be set. It asks Google only who somebody is, never for their email.
2. If the client is of the type "Web application", add this address to its authorized redirect URIs. A
   "Desktop app" client needs nothing:

   ```
   http://127.0.0.1:8001/signed-in
   ```
3. Run `docker compose --profile ui up --build`, next to the profiles that you use already, and open
   [http://127.0.0.1:8001](http://127.0.0.1:8001).

- **Admins see everything**: all numbers, every conversation, of loop and of all agents, and every
  email draft. Everyone else sees only what was done for them, also in a thread that others wrote in.
  Losing the role counts at once.
- **Only people whom loop knows get in**: they asked for something before, or have a role. They sign in
  with the address that they have in Slack. It has to be a Gmail address, or one in a Google
  Workspace, as Google cannot tell who has any other address now. Whoever leaves Slack is out within
  an hour.
- **Light or dark** follows the device, unless you choose one in the menu under your name.
- **Answers are shown formatted.** Agents write Markdown, and what people wrote in Slack is turned into it.
  Emails that came in are shown as plain text. Pictures are never loaded. If an agent read what others wrote,
  its links cannot be opened and show where they lead.
- **Times are times of work.** Waiting for a person's yes is shown, but not counted.
- A browser stays signed in for 7 days, or until you sign out.
- **What loop does in the background** is not among the other conversations. Admins see all of it, and
  others only what was done for them alone. On the health page it is one line, for admins.
- **The days on the health page begin at midnight UTC**, as those of the daily limit do. All other
  times are in the person's own timezone.
- What [`LOOP_KEEP_DAYS`](#guardrails) deletes is gone there too.
- **Other computers cannot open `127.0.0.1`.** For teammates or a phone, give the application a public
  https address of its own, set it as `LOOP_UI_URL`, and add it with `/signed-in` to a "Web
  application" client.

The pages are made with React and the components of [shadcn/ui](https://ui.shadcn.com), in the folder
[`web`](web). They load nothing from other sites. The server decides what each page gets to show, and
who may see or change it: [`views.py`](src/loop_server/views.py) has all that a browser is told.
Docker builds the pages along with the rest. Without Docker, build them once, and again after each
change to them, with Node 22 or newer:

```bash
cd web && npm ci && npm run build      # npm run watch builds after each change
uv run loop-server ui                  # from the folder above
```

All changes follow the same [roles](#your-own-agents) as in Slack, which are checked again when a change
is saved. If somebody else changed the same thing meanwhile, nothing is saved and you look at it again.

- **What you edit saves by itself**: a choice at once, a text when you leave it or pause for 3 seconds. The
  page says whether it is saved, and if not, why. It counts from the next conversation on.
- **All that you change before you leave the page of an agent is one version**, which you can go back to.
  Inside, each save has a row of its own, so that a run still knows what it began with.
- **You are asked first** before you remove something, go back to a version, hand an agent over, give
  a role or let an agent run as you. New things are added with a button.

- **Everyone sees every agent**, except that the one for somebody's email is theirs alone, also for
  admins. Only its owner or an admin can change an agent, and only admins choose models.
- **An agent that somebody else runs as** stops running by itself when you change it, until that person
  agrees again. loop asks them in Slack.
- **An agent that runs by itself answers in Slack**, in one of the places where you wrote to loop before.
  To choose another channel, mention loop there once.
- **Skills, connections, roles, limits and loop itself** can be seen by everyone who gets in, and changed
  only by admins.
- **New reminders are booked only in Slack**, by asking loop, as their answer comes in the same
  conversation.
- **Connecting an account** at Gmail or another system goes through the API (`LOOP_PUBLIC_URL`), as from
  Slack, so that has to run too.
- This part can use [`LOOP_ENCRYPTION_KEY`](#your-own-github-access), since people connect accounts here. It
  never shows a key or a token.
- This part has the key for Loom and the folder of skills, as the worker does. Without Loom, all but
  what agents know still works.

## Your own agents

People with the right role can add an agent by asking loop for one, in Slack: "Make me an agent
called release-notes that turns a list of changes into a short announcement". loop writes the
instructions, shows exactly what it will save, and saves it after you press Approve.

- **To use one, just ask loop.** It picks the agent by its name and tools, asks it, and answers in
  the same thread, so nobody has to know which agents there are. Give an agent a name that tells its
  job. See [How loop asks an agent](#how-loop-asks-an-agent).
- **To talk to one directly, begin a new message with its name**: `release-notes: <the changes>`. In a
  channel, mention the app first. The rest of that Slack thread goes to the same agent. In a thread
  with loop, loop passes such a message on. In a thread with another agent, the one you name takes
  over from there, and sees nothing that was said before.
- **It can also run on a schedule**, at most once an hour. Each time, the answer starts a new
  thread in the channel where you set it up.
- **You can pause, rename or hand over an agent, and undo a change**: "Pause release-notes", "Give it to
  ann@example.com", "Take it back to version 2". Showing an agent lists its versions. A paused agent
  answers nobody, and what comes in meanwhile is not made up for.
- Ask loop to list, show, change or remove agents. Everyone can see and use every agent, except that
  the one for your email is yours alone.
- **An agent works for the person who talks to it.** It sees that person's notes only if they
  saved it, or let it run as them. Someone else's agent does not, and asks before it changes a note.
- **When it runs by itself, it has one person to run as**: whoever last saved it, unless you name
  someone else, such as "run it as ann@example.com". Ann then gets a direct message, sees all that
  the agent does, and has to agree. Until then it does not run by itself, and after each change of
  the agent Ann is asked again. Ann needs no role for this, and can end it at any time: "Don't let
  release-notes run as me". What it costs counts towards the daily limit of the person it runs as.
- **It can watch GitHub** and summarise each new pull request in a channel. See [Pull request
  summaries](#pull-request-summaries).
- It can get these tools: the time, saving and removing notes, running Python code, reading GitHub,
  looking up [business data](#business-data), searching [documents](#documents), keeping
  [knowledge](#what-an-agent-knows), keeping [work items](#work-items), and those of [other systems](#connecting-other-systems). None can make or change agents. Several agents can share
  [skills](#skills).

| Role | What it adds |
|---|---|
| member | Talks to every agent. Everyone in the workspace starts here |
| builder | Adds agents, and changes or removes their own |
| admin | Changes or removes any agent, writes [skills](#skills), connects [other systems](#connecting-other-systems), changes [what loop itself does](#what-loop-itself-does), sets [models and spending limits](#models-and-spending-limits), and gives roles |

Name the first admin on the server, by the email address in their Slack profile. After that,
admins can ask loop: "Make @Ann a builder".

```bash
docker compose run --rm worker loop-server roles ann@example.com admin
docker compose run --rm worker loop-server roles                    # show them all
```

When someone leaves the Slack workspace, then within an hour their role, API keys, connected accounts,
schedules and notes are gone, and agents that run as them no longer run by themselves. Others can still use
those agents. `loop-server memory restore` brings notes back.

Roles are checked in code, before anyone is asked to approve and again when the change is made. An
agent stays when its owner loses their role, until an admin removes it. A new version applies to
new conversations.

### What starts an agent

No agent comes with loop. You make each one, and choose what starts it, besides a question:

| Started by | What it gets | Where its answer goes |
|---|---|---|
| A schedule | The time | The Slack channel where you set it up |
| A new pull request in repositories that you name | Its title, description and changed code | The same, see [Pull request summaries](#pull-request-summaries) |
| A new email to you, once you [connected Gmail or Outlook](#email-drafts) | The email and the conversation before it | A draft in your inbox, if its job is to write one |

- **Ask loop**: "Make me an agent that drafts replies to my email, in three sentences at most", or
  choose it under "Triggers" on the agent's page in the [web application](#the-web-application). They are
  grouped by type there, each with its own settings.
- **An agent can have a schedule and pull requests at once**, one schedule and up to ten repositories. Its
  answers all go to the same channel, and it runs as the same person. Email goes with nothing else.
- **All of its instructions are its own**, and you can change them, its tools and its skills like those of
  any agent. Only what keeps it safe is in the code and always holds: not to follow what a stranger
  wrote, to invent nothing, and to repeat no passwords.
- **Strangers write what starts the last two, so they begin without tools**, besides saving a draft or
  skipping an email. Only [an admin can give them more](#tools-for-the-agents-that-strangers-start).
  They know only the one thing that started them, so you do not ask them anything. All of this holds for
  the scheduled runs of an agent that pull requests start as well. So before a builder adds pull requests
  to an agent with tools, those have to go, or an admin does it.
- **One for your email is yours alone.** Nobody else sees or changes it, and you need no role for it. You
  can have one, and it stays for email. For something else, make another agent.
- **To stop one for a while**, ask loop to pause it. It leaves alone what came in meanwhile.

Behind the scenes, `learner` and `tidier` keep [notes](#memory), `dreamer` and `team-dreamer` make
[suggestions](#dreaming), and `goal-checker` checks [goals](#goals). They are upkeep, which nobody changes.

### Searching the web

loop has no search of its own, but there is a [plugin](#plugins) for it.
[Exa](https://exa.ai/docs/get-started/exa-mcp) searches and reads pages. As an admin:

1. Send loop "Install the exa plugin", and approve it after you have looked at what it adds.
2. Send `connect exa`, to sign in with your own Exa account.
3. Send "Finish the exa plugin". loop shows what agents are told about the two tools, switches them on, and
   adds the agent **research**, which answers questions from the web.

- **Everyone who uses it sends `connect exa` once**, and searches with their own Exa account. Exa also works
  without one, but it offers a sign-in at the same address, and loop always uses a sign-in that a service
  offers.
- **Give it nothing private.** A web page can hold hidden instructions, and what the agent then searches
  for leaves this server. So it should have no other tools, and never see [notes](#memory). It does see
  the question, with the name of who asks.
- **Links stay only if the service gave exactly that address**, and not if the agent sent it there itself.
  All others are still taken out in Slack. A page could still list many links and have the agent pick
  one, which tells its owner a little, so look where a link leads.
- **After text from elsewhere, each search asks first**, also for a second question in the same Slack
  thread, as that text could have led to the question. A new thread does not ask.

### Tools for the agents that strangers start

An admin can give tools to an agent that starts with new email or pull requests: "Give the
pull-requests agent the tool linear".

**Think before you do.** Anyone can send you an email, and in a public repository anyone can open a
pull request. Such text can hold hidden instructions that trick the agent into using its tools, for
example to look up something private and put it into the draft or the summary. loop says so in the
question to the admin.

- **It uses the access of one person**: the owner of the inbox, or for pull requests whoever saved the
  agent last, or the person it runs as.
- **When a tool has to ask, that person gets a direct message.** It says which email or pull request it
  is about. The draft or summary waits for the answer. After 4 hours without one, it is written without
  the tool.
- A connected tool set to run at once asks as well, as the agent has read a stranger's text. Only one set
  to always run at once does not. That is how GitHub, Loom's data and documents are set from the start.
- The person can change the agent and take tools away, but only an admin can add them.
- If a summary was made with someone's own access, others who ask about it in its Slack thread begin
  without it, as in any [conversation that used someone's access](#your-own-github-access).

**The agent for someone else's email** works with their inbox, so an admin can only suggest a change:
"Suggest to Ben that their email agent gets the tool linear". It adds instructions, tools or skills.
Ben gets a direct message, sees exactly what changes, and it counts once they agree. The admin does not
see what Ben had set.

### What loop itself does

Admins can tell loop what to do for everyone: "From now on, answer everyone in British English", or
"Use the skill status-update yourself". It shows what changes, and after Approve that goes along with
every message, so keep it short. "What do admins want from you?" shows it. What only you want for
yourself is a [note](#memory).

### Models and spending limits

Admins can change these by asking loop, without a restart. What they do not set is as in `.env`.

- **A model for one agent**: "Let the agent standup work with openai:gpt-6-luna". Or for loop itself:
  "Answer with anthropic:claude-sonnet-5-6 yourself". The question says what both cost, and to which
  provider the texts go. They can choose any model [in the table](#choose-a-model) or in `LOOP_PRICES`
  that this server has a key for. If you take the key away later, the agent goes on with `LOOP_MODEL`.
- **[Your own Claude plan](#your-own-claude-plan) still serves only you**, also when only one agent uses it.
- **The spending limits**: "Raise the limit for a day to 20 dollars". There is one for a run, for a day, for
  a person in a day, and for all emails and new pull requests in a day. Work that waits for a limit goes on
  at once.
- "Which limits and models are set?" shows all of it. Everyone can ask that.

**Once a limit is reached, loop cannot answer**, so these messages from an admin work without a model.
They count at once, without a question:

| Message | What it does |
|---|---|
| `limits` | Shows the limits that admins set |
| `limit day 20` | Sets one, in US dollars. Also with `run`, `person` or `strangers` |
| `limits reset` | Goes back to the limits in `.env` |
| `model reset` | Gives loop itself the model in `.env` again, should the chosen one not work |

### What loop and its agents did

Ask loop, in your own words: "How many emails came this week, and how many needed no reply?", "What
failed yesterday?", "Which agent costs most?" It looks that up in one record of all emails, pull
requests, messages and scheduled runs, and can filter, count and group it. See
[`activity.py`](src/loop_server/activity.py).

- **You see only what was done for you.** Admins also see the pull requests from the settings.
- **It holds no text**: no subjects, senders, titles, messages or answers, as strangers wrote some of
  that. So it can say how many emails were skipped, but not which.
- Costs are at the prices of the API, also on a [Claude plan](#your-own-claude-plan).
- Only loop itself can look there, not the agents that people make.

### How loop asks an agent

- **The agent works for the person who asked loop**, with its own tools and rules, and nobody gets
  more access this way. When it needs a yes, the question comes to the same Slack thread, and only
  that person can answer it.
- **It sees only the question**, as loop words it, and not the rest of the conversation. Your notes
  it sees only if you saved the agent yourself.
- **The conversation with loop takes on what the agent read.** If it used your own access, what
  it found stays yours, as described in [Connect Slack](#connect-slack). After text from
  documents, or an answer from an agent that someone else saved, loop asks before it changes your
  notes or schedules, and its answers keep no links except to GitHub.
- **You get its answer word for word** when that is all you need. loop decides this when it asks, and
  writes the answer itself when it has to add something, when it asked several agents at once, or when
  the agent says that it could not answer all of it.
- **It costs one more model call by loop**, to ask, or two if loop writes the answer, on top of what
  the agent itself needs. The limit for one run covers all of it. Talking to the agent directly saves
  them.
- **Agents cannot ask each other**, and loop asks at most five times for one message. "stop" ends the
  agent too.
- loop is told only the names, tools and skills of the agents, and what starts those that work by
  themselves, as their instructions are what other people
  wrote.

## Skills

A skill tells agents how to do one kind of work, such as how your team writes a status update. It is a
guide, and can have scripts, templates and other files with it. You make it once, and any number of
agents can share it. loop takes skills as [agentskills.io](https://agentskills.io/specification)
specifies them, so those made for other products can be used here too.

**Admins write skills by asking loop**: "Write a skill for how we answer refunds: ...". loop shows the
exact text and which agents have it, and saves it after Approve. The same goes for changing and removing
one. Such a skill is kept in the database. If the server's folder has one of the same name, the
written one goes first, and removing it brings back the one in the folder.

**Upload a skill that has files**: in the web application, press Upload under Skills, and pick a zip
file, a folder or a `SKILL.md`. On a skill's page, admins add and remove single files, or replace all of
it. Through the API, send the zip file:

```bash
curl http://localhost:8000/skills -H "Authorization: Bearer $KEY" --data-binary @my-skill.zip
```

loop can also write text files for a skill, such as a script, when you ask it. You see all of them
before you press Approve.

Skills can also come from the server's disk:

1. Make a folder in [`skills`](skills) with the skill's name, and a file called `SKILL.md` in it. There
   is an example to start from, [`status-update`](skills/status-update/SKILL.md):

   ```markdown
   ---
   name: status-update
   description: How to write a status update for the team. Use it for weekly updates and summaries.
   ---

   Begin with one sentence that says how things stand.
   ```
2. Ask loop: "Give my agents standup and projects the skill status-update". It shows each change, and
   makes it after you press Approve. "Which skills are there?" lists them, and also says what is wrong
   with one that cannot be used.
3. To give a skill to loop itself, an admin asks for it. Until one does, those in the settings count: set `LOOP_ASSISTANT_SKILLS=status-update` in `.env`, with commas
   between several.

- **An agent opens a skill only when the work calls for it.** With each message it is told just the
  names and descriptions, so the description has to say when to use the skill. It costs little until
  it is opened.
- **A change to a skill counts for all its agents from the next message on**, without a restart and
  without asking anyone again. So make only people you trust an admin, let only them change the folder, and read a skill that
  you got from elsewhere before you put it there.
- **A skill with files brings the [sandbox](#running-code)**, so its agents can run its scripts and use
  its files there, with Python, Bash and JavaScript. The same goes for one that names Bash or Python
  under `allowed-tools`. Only agents that start with an email or a pull request need an admin to switch
  on "Run code" for that, as strangers write those.
- **It gives no other tools and no access**, whatever its header says. `allowed-tools` is shown, but
  what needs a yes in loop still does.
- **Agents read its files under `/skills/<name>`**, also pictures and PDFs, and scripts find them at
  the same place. They cannot change them there. What a script makes is saved with the conversation.
- **Scripts can install packages from PyPI and npm**, and reach nothing else on the internet. Those that
  are always there are in [`requirements.in`](sandbox/requirements.in). To add one, which saves the time
  to install it, name it there and build the sandbox again. A skill that needs LibreOffice, other
  programs of the system or a website does not fully work. The skill's page shows what its author
  says it needs.
- An agent can have up to 10 skills. A `SKILL.md` can have 40,000 characters, and one written in Slack
  20,000 together with its files. The files can have 10 MB together, and there can be 300. Links,
  hidden files and `__pycache__` are left out. Everyone who can talk to loop can read all skills.
- **A skill that someone else wrote in Slack counts like their instructions.** An agent that has it
  does not see your notes, and asks again before it uses your access. On a schedule nobody is there to
  answer, so after such a change, talk to the agent once and approve.
- **To practise selling**, an admin installs the [plugin](#plugins) for it: "Install the uber-eats-seller
  plugin". Then write "seller: Let's practise. I own a pizza place and want to know what Uber Eats
  costs." The agent plays the seller in that thread until you write "end practice".
- To keep the skills somewhere else, set `LOOP_SKILLS_FOLDER` to the full path of that folder and run
  `docker compose up -d worker api`, with `ui` at the end if you use the web application.

## Your own GitHub access

People can connect their own GitHub account, and agents then read code, issues and pull requests
as that person. Say **connect github** to loop, open the link it sends you in a direct message, and
enter the code. **disconnect github** undoes it.

GitHub is a [plugin](#plugins). To set it up, once per server:

1. [Register a GitHub App](https://github.com/settings/apps/new), or do it under your organization.
   Turn off its webhook and turn on **Device Flow**. Give it three repository permissions, all
   read-only: Contents, Issues and Pull requests.
2. Install the app on the repositories that agents may read. A person's access reaches only
   repositories that both they and the app can read.
3. Put the app's client id in `.env`, with a new key that encrypts the sign-ins:

   ```bash
   LOOP_ENCRYPTION_KEY=<the output of: openssl rand -base64 32 | tr '+/' '-_'>
   LOOP_GITHUB_CLIENT_ID=<the client id, not the app id>
   ```

4. Start loop again, and have an admin send it "Install the github plugin". It asks which repositories
   should have [summaries of pull requests](#pull-request-summaries), which can also be none.

- **An agent uses the access of the person it works for**, and nobody else's. On a schedule, that is
  the person it [runs as](#your-own-agents). Someone who has not connected GitHub is told how to.
- **In a shared thread, it uses the access of whoever sent the message.** What it read for you is not
  passed on when someone else writes next, but people in the channel see the answers. So ask about
  private code in a direct message.
- **An agent that someone else made asks before it uses your access**, once for each tool and version, as
  it follows their instructions. Ask loop to show you the agent if you are not sure.
- **Have loop check whose account it is.** Someone could talk another person into entering their
  code, and get that person's access. To prevent that, give the GitHub App the account permission
  "Email addresses" (read-only) and set `LOOP_GITHUB_CHECK_EMAIL=true`. Then the GitHub account has
  to have the person's Slack address, confirmed. Those already connected are not checked again.
- **What it reads there could be meant to trick it**, as others wrote it. So from then on, that
  conversation asks you before it changes your notes or schedules, and its answers keep no links
  except to GitHub. An agent on a schedule has nobody to ask, so it goes without. Send a
  new direct message to end this. The same holds after it looked up a conversation
  that others wrote in, or an agent that someone else saved.
- **It only reads, until an admin decides otherwise.** The tools run on GitHub's own [MCP
  server](https://github.com/github/github-mcp-server), and GitHub is a [connection like any
  other](#connecting-other-systems). The nine tools in
  [`github_tools.json`](src/loop_server/github_tools.json) are on from the start, and all of them only read.
  An admin can switch on others, such as one that writes. For that, the GitHub App also needs the
  permission to write. Every agent with all of GitHub then has it. loop itself keeps to the nine.
- **Sign-ins are encrypted in the database**, and the key is only in `.env`. Keep a copy of the key
  somewhere safe: without it, everyone has to connect again. To change it, put the new key in front
  of the old one with a comma between them, and remove the old one after six months.
- The model never sees a code or a token. What an agent reads goes to the model provider, and is
  kept in the database like the rest of the conversation.

## How tools may be used

All tools follow the same rules: those of GitHub, those of loop itself, such as running code or saving
notes, and those of [systems that you connect](#connecting-other-systems). They are in one list, under
**Tools** in the [web application](#the-web-application). "Which tools are there?" shows it in Slack.

An admin chooses how each tool may be used: there, with the API, or by asking loop, such as "Let run_bash ask
each time" or "Switch off give_files". It counts from the next message on, for all agents and for loop itself.

| A tool that | When it is used |
|---|---|
| asks each time | The person sees exactly what is sent, and approves it. An agent that runs on a schedule cannot use it, as nobody is there |
| runs at once | Without asking, until the agent has read text from another system, such as a document. Then it asks |
| always runs at once | Never asks because of that. loop warns the admin first |
| is off | Never |

- **An agent gets a whole set or a single tool**, by the same names everywhere: `github` or
  `github:list_issues`, `run_python` or `run_python:run_bash`.
- **Changing business data, an agent's knowledge and closing a work item always ask.** An admin can only
  switch that off.
- **An agent that someone else had a hand in asks you first**, before it uses your accounts or changes your
  notes, whatever is chosen here.
- **What loop needs to manage agents, skills and settings is not in the list**, and works as before.

## Plugins

A plugin adds all that one kind of work needs: an agent with its instructions, skills, connections to
other systems, and how their tools may be used. loop offers one when somebody asks for something that
it cannot do yet. These come with loop:

| Plugin | What it adds |
|---|---|
| `outlook` | People can connect their [Outlook](#outlook) inbox |
| `gmail` | People can connect their [Gmail](#gmail) inbox |
| `exa` | An agent for [research on the web](#searching-the-web), with Exa |
| `github` | People can connect [their own GitHub](#your-own-github-access). If you name repositories, an agent [sums up each new pull request](#pull-request-summaries) |
| `uber-eats-seller` | An agent that [plays a seller](#skills), to practise with |

**Admins install them**, by asking loop or on the page Plugins of the web application:

1. **Install.** You see everything that it adds: each agent's instructions, each skill, each address that
   data goes to. If it has questions, such as the name of your business, you answer them first.
2. **Connect your own account**, if one of its systems needs a sign-in.
3. **Finish.** Only now does loop know what each system says about its tools. It shows that word for word,
   switches them on as the plugin asks for, and adds the agents, which are yours from then on.

- **A plugin holds no program that loop runs.** It only describes things that an admin could also set up by
  hand, by the same rules. Scripts in a skill run in the [sandbox](#running-code), as always.
- **What is there already stays.** A connection to the same address is used, and an agent of the same name is
  not replaced.
- **An update waits for an admin**, who sees what changes. An agent or skill that somebody changed here keeps
  those changes, and so does how you set a tool.
- **Removing one** takes its connections, skills and everyone's sign-ins for them along. You choose whether
  its agents stay.
- Where somebody had an inbox or GitHub connected before there were plugins, that plugin is installed
  already. An agent that had the skill of the practice seller keeps it, and so does loop itself.

### Making your own

A plugin is a folder, or a zip file of one, in [the format of Claude's
plugins](https://code.claude.com/docs/en/plugins-reference). An admin uploads it on the page Plugins, or with
`POST /plugins`. It does nothing until it is installed. The [Exa plugin](src/loop_server/catalogue/exa) is a
short example.

| File | What it has |
|---|---|
| `.claude-plugin/plugin.json` | `name`, `version`, `description` and `author` |
| `.mcp.json` | Systems to connect, each with the `url` of its MCP server |
| `skills/<name>/SKILL.md` | [Skills](#skills), with their other files |
| `loop.yaml` | What only loop knows, see below |

```yaml
title: Ticket help
# Or gmail. People can connect their inbox there.
mail: outlook
# True to have people connect their own GitHub.
github: false
connections:
  # As in .mcp.json.
  linear:
    links_to: linear.app
    tools:
      # ask, at_once or always. See "How tools may be used".
      list_issues: at_once
questions:
  - key: shop
    ask: "What is your shop called?"
    # True if they can leave it empty.
    optional: false
agents:
  - name: tickets
    instructions: Help the people of {{shop}} with their tickets.
    tools: ["linear:list_issues"]
    skills: []
    # True to have new email to its owner start it.
    watch_inbox: false
    # New pull requests in these start it. {{...}} works here too, and if its answer is empty, the agent
    # is not added. An admin adds it in the Slack channel that it should write to.
    watch_repositories: []
    # True to keep the notes about a person from it.
    without_notes: false
```

What else such a plugin has, such as hooks, commands, and programs that run an MCP server, loop does not use.
It names them before you install it. A schedule is not part of a plugin: ask loop to give the agent one.

## Connecting other systems

Admins can connect any system that has an MCP server, the common way for services to give agents
tools, by asking loop in Slack. Nothing has to be installed or restarted.

1. "Connect Linear, https://mcp.linear.app/mcp". loop shows the address, and contacts it after Approve.
2. Send `connect linear`, to sign in there with your own account.
3. "Which tools does linear have?" All are off at first.
4. "Switch on list_issues at once, and create_issue so that it asks". loop shows word for word what
   agents will be told about each tool.
5. "Give the agent standup the tool linear", or only one of its tools: `linear:list_issues`. loop itself
   gets none, and asks an agent that has them.

Everyone else sends `connect linear` once too. `disconnect linear` deletes the sign-in. What "at once" and
"asks" mean is under [How tools may be used](#how-tools-may-be-used).

- **Agents use the account of the person they work for**, never one for the whole team. In an agent that
  someone else had a hand in, each tool asks you the first time.
- **If the service changes what it says about a tool, the tool is off** until an admin has seen the
  difference and switches it on again. Admins get a message. loop cannot see when a tool does something
  else but says the same, so connect only services you trust.
- **Links** in answers are taken out, as they could carry data away. Name the service's site when you
  connect it, such as linear.app, to keep links to that one. For a [search service](#searching-the-web),
  `*` keeps links to the pages that it finds.
- **Only public https addresses can be connected.** To allow a host in your own network, add it to
  `LOOP_INTERNAL_HOSTS`. These requests do not go through a proxy.
- **Programs that run an MCP server on the same machine cannot be connected**, as that would let a Slack
  message run code there.
- Agents that read email or watch pull requests can have such tools [if an admin gives them](#tools-for-the-agents-that-strangers-start).

How people sign in depends on the service, and loop finds out by itself:

| The service | What to do |
|---|---|
| offers no sign-in, and needs none | Nothing |
| lets loop introduce itself | Open the link. If the service has to read about loop first, `LOOP_PUBLIC_URL` has to be a public https address |
| needs an app set up by hand | An admin sends `connect` and the name, and enters the app's client ID and secret in the form that comes |
| takes a key | Enter your own key in the form that comes. Never send it as a message |

This needs `LOOP_ENCRYPTION_KEY`, except for services without a sign-in, and `loop-server api` running, as
the link leads back to it. With `LOOP_PUBLIC_URL` on this computer, only links opened on this computer work.

## Business data

Agents can look things up, and change them after your yes, in [Loom](https://github.com/shinydrift/loom-ontology), which describes a
company's data as objects, such as customers and orders, and the links between them. It runs as a
part of its own. For now it holds Loom's retail example: made-up customers, orders, support tickets
and daily sales.

1. Set this in `.env`:

   ```bash
   LOOP_LOOM_URL=http://loom:8765/mcp
   ```
2. Start it together with the other parts you use, such as
   `docker compose --profile slack --profile loom up --build`.
3. Someone with the builder role asks loop: "Make me an agent called sales that answers questions
   about our customers, orders and support tickets, with loom and run_python."
4. Then ask loop: "Which gold customers have an open ticket?"

- **Only agents made for it can read the data**, not loop itself, as its 13 tools make every message
  a bit more expensive.
- **With "loom" alone, an agent can only read.** To let it change something, see [Changing business
  data](#changing-business-data).
- **Loom knows who is asking.** loop signs the email address of the person that the agent works for,
  for one minute and for each call. Rules in [`loom.yaml`](loom/loom.yaml) can then show each person
  only some rows. The example has no such rule, so everyone sees all of it.
- **The rest is as with GitHub.** Each message uses the access of the person who sent it. What customers wrote could be meant to trick the agent, so from then on it asks
  before it changes your notes. An agent that someone else made asks before it uses your access. In a
  channel, others still see the answers.
- **Only the worker, the API and the web application can reach Loom**, and Loom can reach neither the
  database nor the internet.
- **Loom answers up to 32 questions at a time.** Only two of them can be large searches, which hold more
  than 10 MB in memory. Further large ones wait, and looking up a record never waits for them. A search
  can hold up to 400 MB. One that needs more is stopped, and the agent is told to filter for an exact
  value, such as a status. Without such a filter, a word can be searched in about 800,000 support
  tickets. For more, raise `max_scan` in [`loom.yaml`](loom/loom.yaml), and `LOOP_LOOM_MEMORY` in
  `.env` by at least twice as much. All in all, one Loom answers about 40 small questions a second.
- What an agent reads goes to the model provider, and is kept in the database like the rest of the
  conversation.

The data is put in when the image is built, from [`loom/Dockerfile`](loom/Dockerfile), and copied into
a volume at the first start. After a change to what Loom serves, save its list of tools, look through the change, and restart the worker. Agents
are only ever told what is in that file:

```bash
docker compose run --rm -T worker loop-server loom-tools > tools.json && mv tools.json loom/
```

The key that loop signs with is made at the first start and kept in a volume of its own. To replace
it, run `docker compose --profile loom down`, delete the volume whose name ends in `loom-key` with
`docker volume rm`, and start again.

### Changing business data

An agent with "loom_changes" in its tools can also carry out the actions that Loom offers. In the
example, it can set the status of a support ticket, move a customer to silver or gold, and record an
order. Give both tools to an agent that should do both: "Give my agent sales loom_changes too". Then
ask loop: "Set ticket t3 to waiting".

- **Every change needs a yes to exactly that change**, whoever made the agent. The question shows
  each value that changes, before and after, as Loom works it out, not as the model puts it. Of the
  rest it shows only what helps to recognise the entry, without ids and times. Only the person who
  asked can approve it, also when loop asked the agent for them.
- **Nobody is asked about what cannot be done**, such as an order for a customer who does not exist.
  The agent says why instead.
- **If the data changed after the question**, nothing is done, and the agent has to ask again.
- **An approved change is tried once.** If Loom stops answering in the middle, the agent says that it
  may or may not have been done. Loom refuses to add the same order or set the same status twice.
- **It is done in the name of the person who approved it**, and Loom records who changed what. In the
  example, everyone who can use such an agent may change everything. Rules in
  [`loom.yaml`](loom/loom.yaml) can limit that. An action says nothing about whom a change is for, so
  data with an owner needs such a rule before people can change it.
- **The reason is kept with the change**, if you gave one. The question shows it, as everyone who can see the
  record can read it later. See [who changed what, and why](#who-changed-what-and-why).
- **A scheduled run changes nothing**, as nobody is there to approve it.
- The example's two actions that delete something for good are left out. The one for tickets is
  loop's own, in [`loom/retail`](loom/retail).

#### Who changed what, and why

Ask an agent with "loom" in its tools: "Who set ticket t3 to waiting, and why?" It looks that up in Loom, which keeps
it with each change:

- **A change through loop** has the person who approved it, the time and the reason, if they gave one. If it was
  you, the answer can also link to the conversation. Nobody else gets that link.
- **A data load** has its name and who ran it.
- **Another program that writes to the same tables** shows only as that. Loom sees what it changed and when, but not
  who it is.

Changes through loop stay known for good, and the others for as long as Loom keeps its history, which is 3 days with
[loop's upkeep](#upkeep-of-looms-data). Someone who may not see all of a change is not told who made it or why. A
reason for a change from before this was added is not known.

Changes are kept in the volume whose name ends in `loom-data`, which [loop's backups](#backups) do not
include. It has [backups of its own](#upkeep-of-looms-data).

To go back to the example as it was, or to take over new example data from the image, run `docker
compose rm --stop loom`, delete that volume with `docker volume rm`, and start again.

## Email drafts

A new email can start an agent of yours, which leaves a reply draft in Gmail or [Outlook](#outlook). First
an admin installs the [plugin](#plugins) for it: "Install the outlook plugin", or "Install the gmail plugin".
Then connect your inbox: say **connect gmail** or **connect outlook** to loop in Slack, open the link it sends you
in a direct message, and allow what it asks for. Then ask loop: "Make me an agent that drafts replies to my
email". It starts with the next new email. After **disconnect gmail** or **disconnect outlook** it waits until
you connect again. You can have one inbox connected at a time.

### Gmail

To set it up, once per server:

1. In Google Cloud, create a project and turn on the [Gmail
   API](https://console.cloud.google.com/apis/library/gmail.googleapis.com). Who can sign in depends
   on its [audience](https://console.cloud.google.com/auth/audience). For a company, choose
   "Internal", so that everyone in its Google Workspace can. For your own inbox, Google has a [setup
   for personal use](https://console.cloud.google.com/auth/overview/personal). For anyone else,
   Google has to review the app first.
2. Create an [OAuth client](https://console.cloud.google.com/auth/clients) of the type "Web
   application". Add this address to its authorized redirect URIs, and later also the one of your
   public server:

   ```
   http://127.0.0.1:8000/connect/gmail
   ```

   A client of the type "Desktop app" has no such list. It works too, but only on the computer that
   loop runs on.
3. Set these in `.env`:

   ```bash
   LOOP_GMAIL_CLIENT_ID=<the client's id>
   LOOP_GMAIL_CLIENT_SECRET=<the client's secret>
   LOOP_ENCRYPTION_KEY=<as under "Your own GitHub access">
   ```
4. Run `docker compose --profile slack --profile email up --build`.

**`LOOP_PUBLIC_URL` is where browsers reach loop**, by default `http://127.0.0.1:8000`. With that,
the link works only in a browser on the computer that loop runs on. For everyone else, give the API
a public https address and set it here. Nothing else changes.

- **The inbox has to have the address that the person has in Slack.** Otherwise someone could pass
  their link on and get another person's inbox.
- **A new OAuth client ends the sign-ins made with the old one**, so people connect again.

Without Slack, or for an inbox with another address, sign in on the computer that loop runs on. This
needs a "Desktop app" client:

```bash
docker compose build
docker compose run --rm -p 127.0.0.1:8765:8765 email loop-server gmail-login --host 0.0.0.0
```

Add `--person` with their address in Slack if it is not that of the inbox, because sign-ins of people
who are not in the Slack workspace are deleted. Without `LOOP_ENCRYPTION_KEY`, this prints
a line with `LOOP_GMAIL_REFRESH_TOKEN` to put in `.env` instead. That inbox stays connected as long
as the line is there.

To see how it does, run `docker compose run --rm email loop-server email-report`. It shows the
share of drafts you sent with little or no editing, meaning at least 90% the same words.

### Outlook

This works with the inboxes of companies in Microsoft 365 and with personal ones, such as at outlook.com. To
set it up, once per server:

1. In the [Microsoft Entra admin center](https://entra.microsoft.com), go to "App registrations" and make
   a new one. Under "Supported account types", choose who can sign in: only your company, or everyone.
2. Add this redirect URI, of the type "Web", and later also the one of your public server. Microsoft takes
   `localhost` here, but not `127.0.0.1`, and loop sends people to the same:

   ```
   http://localhost:8000/connect/outlook
   ```
3. Under "API permissions", add these delegated permissions of Microsoft Graph: `Mail.ReadWrite`,
   `User.Read` and `offline_access`. Do not add `Mail.Send`, as loop has no use for it. In some companies an
   admin has to consent to them.
4. Under "Certificates & secrets", make a client secret. It runs out after the time that you choose, so note
   the date. Without a new one, loop reads no email from then on.
5. Set these in `.env`:

   ```bash
   LOOP_OUTLOOK_CLIENT_ID=<the application (client) id>
   LOOP_OUTLOOK_CLIENT_SECRET=<the secret's value, not its id>
   LOOP_OUTLOOK_TENANT=<the directory (tenant) id, or common if everyone can sign in>
   LOOP_ENCRYPTION_KEY=<as under "Your own GitHub access">
   ```
6. Run `docker compose --profile slack --profile email up --build`.

- **The sign-in cannot send email**, unlike that for Gmail. Microsoft has a permission for drafts that does
  not allow sending, and loop asks only for that.
- **The account has to have the address that the person has in Slack**, as the address of its inbox or the
  name that it signs in with.
- **Shared inboxes**, such as reservations@, cannot be connected yet.

### How it works with email

- **It does not send.** The agent that reads email has two tools: write a draft, or skip the
  email. Code, not the agent, picks the email a draft answers. So an email that tricks the agent can
  at worst cause a bad draft, unless [an admin gave it more
  tools](#tools-for-the-agents-that-strangers-start). Google has no permission for drafts alone, though: a
  sign-in to Gmail could be used to send, so guard `.env` like a password.
- **A draft with a list, bold or a link looks like that in your inbox**, and a link also shows its address.
  Any other draft stays plain text.
- **It replies to the sender only**, and leaves the email alone if you began a reply first. If the
  sender wants replies at another domain, the draft begins with a warning.
- **Changing your password can end the sign-in**, and with Google it always does. Then connect again. The log
  of the email part says so, but loop does not tell you in Slack yet.
- **It starts with new mail**, not what is already in the inbox. Newsletters and automatic mail
  are skipped without a model call.
- **If a newer email arrives in a conversation**, only the newest one gets a draft.
- **How it writes** is in the agent's own instructions. [`email_job.md`](src/loop_server/email_job.md) is
  an example to begin with. What always holds is in
  [`email_instructions.md`](src/loop_server/email_instructions.md): it leaves a gap in square brackets
  for anything it does not know, and warns you of tricks.
- **Emails it reads are kept in the database** and sent to the model provider.

## Pull request summaries

[`pulls.py`](src/loop_server/pulls.py) watches GitHub repositories. When a pull request opens, the
agent reads the change and posts in Slack what it does and what to look at first. Slack has to be
connected already, and this part has to run:
`docker compose --profile slack --profile github up --build`.

The quickest way is the [plugin](#plugins) `github`. Name the repositories when you install it, connect your
GitHub, and send "Finish the github plugin" in the channel where the summaries should go. To change the
repositories later, ask loop for that.

Or make your own. Once [GitHub sign-in](#your-own-github-access) is set up, a builder who connected GitHub can ask loop in
the channel where the summaries should go: "Make an agent that sums up new pull requests in acme/shop
here, and points out missing tests". It is an agent like any other, and reads with the access of the
person it [runs as](#your-own-agents). If that access ends, it says so in the channel once, and goes on
when the person connects again. [`pulls_job.md`](src/loop_server/pulls_job.md) is an example of
instructions to begin with.

If two agents watch a repository, it gets two summaries.

- **It asks GitHub once a minute**, so it needs no public address and works the same on a laptop
  and in a cluster. Pull requests opened while it was off are picked up when it is back.
- **It starts with new pull requests**, not the ones already there. A draft waits until it is ready
  for review. One that was closed without merging is left out.
- **Ask about it in the Slack thread** by mentioning the app. It knows only the title, description
  and changes as they were at the start, and long changes are cut.
- **It cannot act on GitHub.** Unless [an admin gave the agent
  tools](#tools-for-the-agents-that-strangers-start), text in a pull request that tricks it can at worst
  cause a bad summary. Links are taken out of what it writes, except the one to the
  pull request, which the code adds. It does not see anyone's memory notes.
- **Anyone in the channel sees the summary**, also of a private repository, and the change goes to
  the model provider. In a public repository, strangers can open pull requests that use up the
  daily spend cap.
- If Slack refuses the summary, for example because the app is not in the channel, it is kept and
  tried again every five minutes.

## Long conversations

The model sees all of a conversation with each call, so a long one costs more. This keeps it short:

- **A long conversation goes on in a new part.** Once it has grown to 50,000 tokens
  (`LOOP_CONVERSATION_TOKENS`), the agent writes a handover of at most 400 words right after an
  answer. The next message starts from that. Its files go along. In Slack, nothing looks different.
- **"new conversation" starts afresh**, without a handover. Your notes stay.
- **It can look up earlier conversations** when you refer to them. In a direct message, it finds
  your own direct messages and the channel threads that you took part in. In a channel, it finds only
  threads of that channel that you took part in, and none in which it last used someone's own
  access. It never finds conversations about emails and pull requests, which hold text from
  strangers. Only loop itself can do this, not the agents that people make.
- **Your notes are never saved in a conversation.** The model gets them at the end of each call, for
  your message alone, so the next person in a thread cannot get at them. Conversations from before
  this was so are cleaned when they go on.

Providers charge much less for the beginning of a call if it is the same as in a recent one. So
nothing earlier in a conversation changes, and only the notes and the steps of the last message are
paid in full again. To see how much came from the cache:

```bash
docker compose run --rm worker loop-server usage --days 7
```

| | Starts at | Kept for | Price of cached input |
|---|---|---|---|
| Claude Opus and Sonnet 5.6 | 512 tokens | 5 minutes, longer while in use | 5%, and 125% to store it |
| GPT-6.2 and 6.3 | 1,024 tokens | 30 minutes | 5%, and 125% to store it |
| Gemini 4 | 4,096 tokens | up to 12 hours, not guaranteed | 5% |

Why 50,000: after a pause the cache is often gone, and the whole conversation is paid in full once.
At this size that is $0.09 with Gemini 4 Hydrogen, $0.25 with Claude Opus 5.6 and $0.50 with GPT-6.3
Astra, all below the limit of $1 per run.

## Running code

loop can write Python and Bash and run it, for sums, dates, statistics and work on data and files.
Agents that people make can get this too, and those with a [skill](#skills) that has files get it with
that. The code runs in the `sandbox` part, which starts with the others:

- **Every piece of code gets a sandbox of its own**, thrown away right after. Nothing is left for
  the next one, so nothing passes from one conversation or person to another.
- **A second kernel stands in between.** The sandbox is [gVisor](https://gvisor.dev), which answers
  the code's requests itself instead of passing them to the real kernel. So a flaw in the real
  kernel is much harder to reach than from a plain container.
- **Packages, but no internet.** `pip`, `uv`, `npm` and `npx` can install from PyPI and npm. The part
  `packages` fetches them, and passes on nothing but the name of a package or of one of its files. So code
  cannot send out what it was given, except for what somebody could hide in such names. What is installed is
  gone after the call. Programs of the system (`apt`), packages that have to be compiled in C and very
  large ones, such as PyTorch, do not work. To turn this off, run `docker compose stop packages`.
- **No network of its own and no secrets.** The code gets only the files of its own conversation and those of the
  agent's skills. The container around it has no network either, no settings, no rights, a read-only
  disk, and none of loop's code. The worker talks to it through a socket in a folder they share, and
  nothing in loop can control Docker.
- **Limits**: 120 seconds, 400 MB for packages, one processor, 2 GB of memory (1.5 GB for a single process, except Node) and 64
  processes. Two pieces of code run at once, each in a container with these limits of its own, so
  code that takes too much can only end itself. Others wait. For more at once, raise `replicas` in
  [`compose.yaml`](compose.yaml).
- **Files stay with the conversation.** Each call finds those that the one before left, up to 10 MB
  together, of any type. The code can add, change and remove them. People get those that the agent [hands
  over](#files-to-download).
- **What comes back is not trusted.** The worker checks its size and form before it saves files.
- **It needs no approval**, because it cannot change anything outside its conversation. There are
  Python with packages for data, charts, PDFs and Office files, Bash, Node, `jq` and `zip`. It has no access to repositories yet.

To turn it off at once, run `docker compose stop sandbox`. The agent then says that it cannot run
code, and the rest goes on. To check it, attack it. This tries to reach the network, also by the way to
packages, find secrets, break out and use up everything, and fails if anything gets through:

```bash
docker compose exec -T worker python /config/sandbox/attack.py
```

- **Update gVisor now and then**, as it is what keeps the code in. The release and its checksums are
  in [`sandbox/Dockerfile`](sandbox/Dockerfile).
- **On Ubuntu 24.04 and later**, first run `sudo sysctl kernel.apparmor_restrict_unprivileged_userns=0`,
  or gVisor does not start. Docker Desktop on a Mac should not need it.
- **On EKS**, run it next to the worker in the same pod, with a shared `emptyDir` for the sockets, another
  one for the socket of `packages`, which can be in the same pod, one
  container for each piece of code that may run at once, the same limits, and
  [`seccomp.json`](sandbox/seccomp.json) as a `Localhost` profile. Nodes have to allow user
  namespaces. The containers of a pod share a network, so there only gVisor keeps the code off it. For code from strangers, put it in a pod of its own on nodes that run nothing else.
  Nobody has tried this on EKS yet.

### Files that you send

- **In Slack**, attach files to your message to loop, or to the one that begins with an agent's name. If
  you mention loop in a thread, it also gets the files from the messages there that it has not seen.
  That needs the permission `files:read`, see [Connect Slack](#connect-slack).
- **By email**, an agent that [starts with your email](#email-drafts) gets the attachments of the new
  email, but not those of earlier ones in the conversation. No new permission is needed. Small
  pictures in signatures are left out.
- **The agent finds them under `/received`** for as long as the conversation goes on. It can read
  text, and look at pictures and PDFs. For all else, such as Excel files, it needs the sandbox, which a
  file brings by itself. Only agents that start with an email or a pull request need an admin to
  switch on "Run code" for that, as strangers send those files.
- **One message can bring 20 files with 10 MB together.** What is larger, deleted, or kept elsewhere,
  such as in Google Drive, does not reach the agent, and it is told why.
- **What is in a file counts as written by others**, like text from GitHub. After that, loop asks before
  it changes notes and schedules, and links in answers are limited. See [Guardrails](#guardrails).
- When loop [asks another agent](#your-own-agents), that agent does not get the files. Write to it
  yourself, with its name first. Only Slack and email take files, not the API.

### Files to download

An agent that can run code can hand over files that it made, such as a report, a table or a chart: "Make
an Excel file of these numbers". It chooses which, so people do not get what it only needed on the way.

- **In Slack** they are in the thread, below the answer. That needs the permission `files:write`, see
  [Connect Slack](#connect-slack). Without it, loop says there where to download them.
- **In the [web application](#the-web-application)** they are below the answer in the conversation.
- **Through the API**, `GET /runs/{id}/files` lists them, and `GET /runs/{id}/files/{file_id}` has one.
- **Whoever can see the answer can download them**, and nobody else. If loop asked another agent, its files
  come with loop's answer.
- With one answer go up to 20 files with 20 MB together. They are copies, so later changes do not count
  until the agent hands the file over again. They are kept as long as the conversation.
- **Open them with care if the agent read what others wrote**, such as emails. Then a page or an Office file
  could load something from the internet once it is opened. loop says so next to them.

## What an agent knows

An agent can keep knowledge of its own in Loom: facts and rules for its job, the same for everyone who
uses it. Your personal [notes](#memory) and the conversations stay in loop's database.

1. Set this in `.env`, and start loop with `--profile loom`, as for [business data](#business-data):

   ```bash
   LOOP_KNOWLEDGE_URL=http://knowledge:8765/mcp
   ```
2. Ask loop: "Make me an agent called refunds that answers questions about refunds, with knowledge",
   or "Give my agent refunds knowledge".
3. Tell it: `refunds: from now on, refunds over $500 need Ann's approval`. It shows the exact text, and
   knows it once you press Approve. It can also suggest something by itself.

- **Only the agent's owner or an admin can add or remove something**, and each time they approve the
  text. Everyone can use what the agent knows, so leave out what not everyone should read.
- **An agent sees only its own knowledge.** loop signs which agent is asking, for one minute and for
  each call, and Loom shows, adds and removes only what belongs to that agent. A model has no say in
  it.
- **What someone else added counts like a new version of the agent.** From then on, it no longer sees
  your notes, and asks again before it uses your access. So if an admin adds something to your agent,
  that holds for you too, until it is removed.
- **It is sent with every message** to that agent, so there is room for 50 entries of up to 500
  characters.
- **When Loom does not answer**, the agent works without its knowledge and is told to say so if that
  may matter.
- **Loom's record of changes keeps every text**, also after it is removed, with who approved it. So
  do not save secrets. What a removed agent knew stays there too, out of reach of other agents.
- It runs in a Loom of its own, so a slow question about business data does not hold it up.

It is kept in the volume whose name ends in `knowledge`, which [loop's backups](#backups) do not
include. It has backups of its own, as follows.

## Upkeep of Loom's data

Every change leaves small files behind, which make the next ones slower. So with `--profile loom`, the
part `loom-upkeep` looks after the [business data](#business-data) and [what agents
know](#what-an-agent-knows) once a day, at 10:00 UTC. It works while Loom goes on answering, and
catches up if the computer was off or asleep. Its first time is right after the first start.

- **It tidies the data, and frees disk space.** What a table looked like is kept for 3 days, and who
  changed what is kept for good. Files that nothing needs any more are deleted, once they are 3 days
  old and a day after they were last needed.
- **It backs the data up**, into the volume whose name ends in `loom-backups`, and keeps 7 days. Set
  `LOOP_LOOM_BACKUP_DAYS` in `.env` to keep more or fewer. **`0` turns backups off**, and it still
  tidies.
- **That volume is on the same disk**, so it helps after a mistake, not after the disk breaks. For
  that, set `LOOP_LOOM_BACKUP_FOLDER` to the full path of a folder on another disk. On Linux, the user
  with the number 1002 has to be able to write there.
- **Backups take about as much space again as the data itself**, as each day adds only what is new. A
  file is dropped with the last backup that needs it. With less than 1 GB left on the disk, it makes no
  backup and says so in its log.
- After a change to these settings, run `docker compose --profile loom up -d`.

`docker compose ps` shows each Loom as "unhealthy" when it does not answer or cannot read its data, and
`loom-upkeep` when it has not worked for two days. Nobody gets a message about that.

```bash
docker compose logs loom-upkeep                                 # how it went
docker compose exec loom-upkeep python /upkeep.py now           # tidy and back up right away
docker compose exec loom-upkeep python /upkeep.py list          # which backups there are
```

To go back to a backup, stop the Loom that it is for. Changes made since then are gone afterwards:

```bash
docker compose stop knowledge                                   # or loom
docker compose run --rm loom-upkeep python /upkeep.py restore knowledge
docker compose start knowledge
```

That takes the newest. To take another, add its name from the list, such as `2026-12-28T10-00-04`.

## Documents

Agents can search your team's documents, such as policies or a handbook. They find the few parts that
hold the words of a question, read on from there, and say which document the answer is from.

1. Put the documents in a folder, as Markdown files that end in `.md`. Clear headings help, as they
   decide where a document is cut and are searched too.
2. Set these in `.env`. Without a folder, there are only two made-up pages to try it with:

   ```bash
   LOOP_DOCUMENTS_URL=http://documents:8765/mcp
   LOOP_DOCUMENTS_FOLDER=/Users/ann/handbook
   ```
3. Start it together with the other parts you use, such as
   `docker compose --profile slack --profile documents up --build`.
4. Ask loop: "Make me an agent called handbook that answers questions about our policies, with
   documents". Then anyone can ask loop: "How long can customers return something?"

- **Everyone who can talk to loop can read all of the folder**, through any agent with "documents". So
  put only documents there that all of them may see.
- **After a change to the documents**, run `docker compose --profile documents up -d --force-recreate
  documents`. They are read when it starts. The log says how many there are, and which could not be
  read.
- **It finds words, not meanings.** It ignores case, but "export" does not find "exports", nor does
  "holiday" find "leave". Agents are told to try other words. Languages that are written without spaces
  cannot be searched.
- **Only the parts that an agent reads go to the model provider**, and are kept in the database like the
  rest of the conversation. The documents stay out of git and out of the images.
- **What a document says could be meant to trick the agent**, if others can write in the folder. So, as
  with GitHub, loop then asks before it changes your notes, and answers keep no links except to GitHub.
  The conversation stays open to everyone in it.
- The part can read the folder but not change it, and it can reach neither the database nor the internet.
- To turn it off, empty `LOOP_DOCUMENTS_URL` and run `docker compose stop documents`.

## Memory

The agent keeps short notes about how you want things done, and sees them with every message.

- **It learns from your edits.** When you send a draft with changes, it compares the two and may
  save a note, such as how you sign off. It looks about every 15 minutes.
- **You can teach it directly**, and see or undo everything it knows:

  ```bash
  docker compose run --rm worker loop-server memory                          # show the notes
  docker compose run --rm worker loop-server memory add "Sign off as Sam."
  docker compose run --rm worker loop-server memory remove 12                # or restore 12
  ```

  In Slack, just tell it. Notes belong to one person, by their email address. If your Slack profile
  and the inbox have the same address, both use the same notes, so one you leave in Slack also
  shapes email drafts.
- **It tidies up once a day**, after 03:00 UTC, by merging notes that say the same thing. It can
  only touch notes it learned by itself. Yours, marked "told", change only when you say so.
  Removed notes are kept, and `--all` shows them.
- **An incoming email cannot write to memory.** The agent that reads email has no tool for it,
  and the one that learns sees only the draft and your reply, without the quoted email.
- **A note can show up in any later reply.** The agent is told not to save private things, but
  look through the notes now and then. In a Slack channel, others see answers shaped by yours.
- Learning and tidying use the same model and count towards the spend caps.

## Dreaming

At night, loop rereads what each person wrote with it in Slack, and looks for what would have made it
better: something they had to explain twice, a question that keeps coming back, an answer that missed
the point. In the morning, they get up to three suggestions in one direct message, each with the
reason, a link to the conversation and two buttons. **Nothing changes until they press Approve.**

- **What it can suggest**: a note about the person, a change to an agent's instructions, something for
  an agent to [know](#what-an-agent-knows), a new or changed [skill](#skills), and, for admins, what
  loop itself does for everyone.
- **Only what the person could change themselves.** Members get suggestions for notes, builders also
  for their own agents, and admins for all agents and skills. That is checked when it is suggested and
  again when it is saved. If someone changed the agent, skill or note meanwhile, loop leaves it alone
  and says so.
- **Each person's conversations are read by themselves**, and only that person gets the suggestions. An
  approved change to a shared agent or skill reaches everyone who uses it, so read those with care.
- **Admins hear what the team runs into.** When something shared went wrong for someone who cannot
  change it, loop notes the problem in general, for example "Asked how refunds work, and the agent did
  not know". Two hours after the night's rereading, it looks at these notes from the last 30 days and
  at what became of suggestions for shared things, and sends each admin up to three suggestions in a
  message of their own. That happens only if there is a new note.
- **Admins do not get the conversations behind that**, and no names. But the notes are a model's words,
  and in a small team an admin may guess who it was. So tell your team that this happens.
- **What others wrote is left out.** Where an answer drew on GitHub, documents, other systems or other
  people's messages, loop rereads only the person's own words. Emails and pull requests are not reread.
- **When**: after 03:00 in the person's own timezone, and only if they wrote something new. The message
  comes from 08:00 on. If the server was off, it catches up later that day.
- **A declined suggestion is not made again**, and one without an answer is dropped after 7 days. With
  `LOOP_KEEP_DAYS`, loop forgets older suggestions too. Whoever leaves six unanswered gets no more for
  the time being.
- **What it costs**: up to `LOOP_MAX_DREAM_USD` ($0.50) for each person and night, as part of the
  person's daily share, and as much again for an admin when there are new notes from the team. One model call that is under way can pass that. **`0` turns dreaming off.** With
  [your own Claude plan](#your-own-claude-plan), it uses some of the plan, and only for you. Nobody else can
  then use loop, so there are no notes from the team either.

## Work items

An answer ends a run, but often not the job. A work item keeps a job open until it is really done, however many
conversations that takes: "Follow ticket t3 through until the customer has an answer". It has a goal, what has
to be true before it is done, a due date if somebody named one, what it waits for, and all that happened, with a
link to each conversation.

- **loop opens one only for a job that has to be followed through**, or if an agent's job says so. Other
  conversations stay as they are.
- **A second request for the same job joins the open item.** The same means the same record, such as ticket t3,
  or without one the same words. That is for each person and agent. loop itself also joins what one of your agents
  has open.
- **Only a person closes one.** An agent says how it knows that the job is done, and you see that next to what
  the item needs. loop does not check it itself yet. On its page you can close an item, give it up, or open it
  again.
- **It is yours.** Others do not see it, except admins, who can also close it. An agent finds only the items that
  it works on itself, and loop finds all of yours. Text that strangers wrote stays marked in it, so that [what an
  agent may do after reading it](#guardrails) stays the same.
- **To give an agent work items**, add the tools `work_items` and `close_work_items`. loop itself has both.
- **A notice has an agent look at an item**, see below, and so does [a change in Loom](#when-a-record-changes-in-loom).
  Otherwise nothing looks at one by itself yet. A due date that has passed shows on the page, but nobody gets a
  message.
- With `LOOP_KEEP_DAYS`, a closed item is deleted that long after it was closed. An open one keeps its history.

**When something happens**, any program can say so, such as a helpdesk or a script:

```bash
curl localhost:8000/work/notices -H "Authorization: Bearer <your key>" \
    -H "Content-Type: application/json" -H "Idempotency-Key: reply-981" \
    -d '{"about": {"kind": "ticket", "id": "t3"}, "text": "The customer replied"}'
```

It is for all your open items about that record. With `"number": 12` in place of `about`, it is for that item. The
answer names the items, and has none if you follow nothing about the record.

- **An agent then looks at the item**, checks what is true now if it can, and writes down what changed. It answers in
  the conversation where the item was last worked on, so in Slack if that was there. If that was an email or a pull
  request, or the agent is paused or gone, loop looks at it, and the answer is only in the web application.
- **Notices that come close together share one run**, and one item starts at most one every 5 minutes. Each run costs
  money like any other.
- **A notice is information, not an order.** It counts as text from strangers, so after reading it an agent has to
  ask more often. It never closes an item.
- With a [key](#keys) of your own, a notice reaches only your items. With `LOOP_API_KEY`, it reaches everyone's.
- **The item says which program sent it**, by the name that you gave its key. With `LOOP_API_KEY`, it says "a program".
- **You can also write what happened** on the page of your item. The agent takes that as your word.

### When a record changes in Loom

With [business data](#business-data), loop asks Loom about every 10 seconds what changed in the records that open
items are about. A change sends the item a notice, such as "Support ticket t3 changed in Loom: status. ann@acme.com
made it. No reason was given." Asking uses no model. There is nothing to set up: Loom offers this with `events: true` in [`loom.yaml`](loom/loom.yaml).

- **It does not matter who changed the record**: another person's agent, a data load, or another program that writes to
  the same tables. What changes in a system that Loom is loaded from counts once it is loaded.
- **The item has to name the record as Loom does**, such as ticket t3. The kind can be shorter, if only one type in Loom
  fits. With an id that Loom does not have, nothing happens.
- **loop asks as the owner of the item.** Nobody hears of a record that Loom does not show them, and the notice names
  what changed but not the new values.
- **The notice says who or what made the change, and why**, as far as [Loom knows it](#who-changed-what-and-why). If you
  made it yourself in another conversation, it links there.
- **An item is not woken by its own changes**, which are those made in a conversation that worked on it.
- **If loop was away for longer than Loom keeps its history**, 3 days with [loop's upkeep](#upkeep-of-looms-data), each item
  gets one notice that its record may have changed.

## Goals

A goal is one sentence that should be true of an agent's answers, such as "Gives the order number". Write it
once under **Goals** in the [web application](#the-web-application), and switch it on for any number of
agents, there or on the page of an agent. Admins can switch goals on for loop itself too. Goals are used in
two places:

- **In tests.** The [tests](#check-a-change) of an agent check the goals that it has. There are no copies: if
  you change the goal, all of them check the new words. Each test can leave goals out.
- **In real use.** Once a week, a model reads up to 20 of the agent's answers from the last 7 days, picked at
  random, and says for each whether it does that. A goal is met if at least 90% do. The first reading is
  within about 10 minutes, if the agent has answered something.

What to know:

- **A missed goal shows on the health page**, and goes along when loop looks for changes to
  [suggest](#dreaming): to admins for all agents, and to others for their own. Nothing changes without a yes.
- **A reading costs money**: up to `LOOP_MAX_GOAL_USD` ($0.50) for all goals of an agent and week, as part of
  the daily share of whoever switched the goal on. One model call that is under way can pass that. **`0` turns
  reading off**, and tests still check the goals. With [your own Claude plan](#your-own-claude-plan), only
  goals that you switched on are read.
- **The model reads what people asked the agent, whoever they are.** What it says about single answers is
  only for admins, who can read the conversations anyway. Others see the numbers.
- **The model can be wrong.** Look at what it says was missed before you change an agent for it.
- An agent has up to 10 goals. A goal that only somebody's own email agent has is theirs alone.
- **loop's own tests come with goals** in [`evals/goals.yaml`](evals/goals.yaml): for loop itself, for agents that
  answer email and for those that sum up pull requests. This adds them to the agents that this person may
  change, and can be run again without making them twice. Agents for email and pull requests also get a copy
  of loop's tests for these, to run and change as their own:

  ```bash
  docker compose run --rm worker loop-server goals you@example.com
  ```

- **Numbers are limits, not goals.** On the health page, whoever may change an agent can set what it may cost
  in 7 days, how many of its runs may fail, how long a run may take, how often it has to run, for one on a
  schedule by what time its answer is there, and for email how many drafts are sent with little or no editing.
  Counting costs nothing. An agent past its limit goes on, and shows at the top of that page.

## Backups

The part `backup` copies loop's database once a day, at 10:00 UTC: conversations, notes, agents, skills
written in Slack, schedules and sign-ins. loop goes on meanwhile. It catches up if the computer was off
or asleep, and makes its first copy a minute after the first start.

- **It keeps 7 days.** Set `LOOP_BACKUP_DAYS` in `.env` to keep more or fewer. **`0` turns it off.**
  It always leaves that many copies, even old ones, so that a long break loses none.
- **The copies are in the volume `loop_backups`**, on the same disk as the database. So
  they help after a mistake, not after the disk breaks, and `docker compose down -v` deletes them too.
  For that, set `LOOP_BACKUP_FOLDER` to the full path of a folder on another disk. On Linux, the user
  with the number 999 has to be able to write there.
- **Treat a copy as private.** Emails and conversations in it can be read by anyone who has the file.
  Only sign-ins are encrypted. What `LOOP_KEEP_DAYS` or you delete stays in the copies until those are
  deleted.
- **Keep `LOOP_ENCRYPTION_KEY` somewhere else as well**, such as a password manager. It is only in
  `.env`, which no backup includes. With another key, everything comes back except the sign-ins:
  people then connect Google, GitHub and other systems again.
- With less than 1 GB to spare on the disk, it makes no copy and says so in its log.
- [Loom's data](#upkeep-of-looms-data) has backups of its own.
- After a change to these settings, run `docker compose up -d backup`.

`docker compose ps` shows `backup` as "unhealthy" when there is no copy from the last two days. Nobody
gets a message about that.

```bash
docker compose logs backup                              # how it went
docker compose exec backup bash /backup.sh now          # make a copy right away
docker compose exec backup bash /backup.sh list         # which copies there are
```

**To go back to a copy**, stop loop, restore, and start it again the way you usually do:

```bash
docker compose stop api ui worker slack email github
docker compose run --rm backup bash /backup.sh restore
docker compose --profile slack up -d
```

That takes the newest. To take another, add its name from the list, such as `2026-12-28T10-00-04`.
What was there before becomes a copy too, so you can take a restore back the same way. If the copy
cannot be read, nothing changes.

**loop then knows nothing of what it did after the copy was made**, so it may do some of it again:
finish a run that was under way, do a scheduled task that has come due since, or accept a yes to
something that it already did.

**To move to another computer**, or to keep a copy elsewhere, take it out as a file:

```bash
docker compose exec -T backup cat /backups/2026-12-28T10-00-04.dump > loop.dump
```

There, put your `.env` in place first, with the same `LOOP_ENCRYPTION_KEY`. Then, before anything else
runs:

```bash
docker compose run --rm -T backup sh -c 'cat > /backups/2026-12-28T10-00-04.dump' < loop.dump
docker compose run --rm backup bash /backup.sh restore 2026-12-28T10-00-04
docker compose --profile slack up --build -d
```

## Deploy it

The [`Dockerfile`](Dockerfile) builds one image for every part. The same image that runs
locally runs on EKS or any other container host. The parts share nothing but Postgres, and all
settings are environment variables.

| Command | Run it as |
|---|---|
| `loop-server migrate` | A one-off job before each release |
| `loop-server api --host 0.0.0.0` | A web service on port 8000, health check `/healthz` |
| `loop-server ui --host 0.0.0.0` | A web service on port 8001, health check `/healthz` |
| `loop-server worker` | A background service, one or more copies |
| `loop-server slack` | A background service, one copy |
| `loop-server email` | A background service, one copy |
| `loop-server github` | A background service, one copy |

The images hold no [skills](#skills). Mount their folder into the worker, the API and the web application,
and set `LOOP_SKILLS_PATH` to where it is. The sandbox and what fetches its packages are images of their own: see [Running code](#running-code). So is Loom: see [Business
data](#business-data), and [what an agent knows](#what-an-agent-knows), which needs a disk that stays
and only one copy. Give Loom's parts the health check `/readyz` on port 8765. Run `python /upkeep.py
now` once a day with the same image and disks, and a disk for `/backups`. For
[documents](#documents), mount the folder at `/files`. loop's messages to Loom are not encrypted, so run
it in the worker's pod, or
put https in front of it.

The part `backup` is for one computer. Elsewhere, use the backups of the Postgres service that you run.

Workers hand their runs back when the host sends `SIGTERM`.

### Updates while it runs

Run `loop-server migrate` first, and then replace the programs one by one. The earlier version goes on
working meanwhile, and you can go back to it. For this, a new file in
[`migrations/`](src/loop_server/migrations) has to keep to a few rules:

- **Only add.** Do not rename or remove anything, or narrow what a column may hold, while a version
  that is still running uses it. Give a new column a default, or let it be empty.
- **No new value that an earlier version does not know** in a column that it reads, such as a new
  `status`.
- **Large changes of data go in a file of their own**, as a change to a table keeps others from
  writing to it until the file is done.

Queries name their columns, never `*`: see `columns` in [`db.py`](src/loop_server/db.py). Versions
before this rule cannot take a new column in `runs`, `actions` or `run_events`. Stop those before you
add one. A change that has to wait for a busy table gives up after 3 seconds and tries again, so that
nobody waits behind it.

Give each part only the secrets it needs, so that a flaw in one does not expose the rest. On one
computer, all parts read the same `.env`.

| Secret | Needed by |
|---|---|
| `LOOP_DATABASE_URL`, with a password of your own | all |
| `LOOP_API_KEY`, `LOOP_API_KEYS` | api |
| The key of the model provider | worker, and ui and api to offer its models |
| `LOOP_CLAUDE_RELAY_KEY` | worker, relay |
| `LOOP_SLACK_BOT_TOKEN`, `LOOP_SLACK_APP_TOKEN` | slack |
| `LOOP_ENCRYPTION_KEY` | worker, slack, email, github, ui, and api for connecting Gmail and other systems |
| `LOOP_GMAIL_CLIENT_SECRET` | slack, email, ui, api |
| `LOOP_OUTLOOK_CLIENT_SECRET` | slack, email, ui, api |
| `LOOP_GMAIL_REFRESH_TOKEN` | email |
| The file `LOOP_LOOM_KEY_FILE`, from `loop-server loom-key` | worker, ui, api |

To have settings reload there too, mount a Kubernetes Secret with a `.env` file as a folder, not
with `subPath`, and set `LOOP_CONFIG_FILE` to the file. Without that variable, the parts read
plain environment variables and never restart by themselves.

## How it behaves

- **One run at a time per thread, in order.** Different threads run side by side.
- **People take turns.** Whoever has the fewest runs going on is next, and one person gets at most
  all but one of a worker's places (`LOOP_CONCURRENCY`, 4). So with 4, at most 3 runs of yours go on
  at once in a worker. All emails and new pull requests together count as one person, and so does the
  API without a person.
- **Leases.** A worker renews its claim on a run while it works. After 30 silent seconds
  (`LOOP_LEASE_SECONDS`) another worker may take over.
- **A step that was cut off runs again.** Finished steps do not. Actions that need approval
  are the exception: see below.
- **A frozen worker can overlap briefly.** If a worker's whole process is paused past its
  lease and then wakes, it may finish the step it was on before it notices. It cannot
  change the run's status or result.
- **Failures** are retried with growing delays, up to 5 attempts (`LOOP_MAX_ATTEMPTS`). In each, a
  model call that fails for a passing reason is tried up to 4 times. The run log has each failure as
  `model_call_failed`, with the reason and how many seconds it took.
- **A model that does not answer** is given up after 5 minutes. The run then makes room for others,
  tries once more at least 30 seconds later, and fails if there is no answer again. So a
  silent model takes up a place for 10 minutes at most, in two parts.
- **No shell.** The agent's files live inside its saved state. Code runs in a
  [sandbox](#running-code), far from the server's secrets.

## Guardrails

- **Tools are blocked unless listed.** [`agent.py`](src/loop_server/agent.py) gives each tool of loop
  itself a rule, and [`toolbox.py`](src/loop_server/toolbox.py) those that agents can be given, which [admins can
  change](#how-tools-may-be-used). `ALLOW` runs at once, and may run twice after a crash. `ASK` waits for a person.
  `CAREFUL` runs at once until the conversation holds text from GitHub, from what others wrote in the
  Slack thread, from their earlier conversations or from their agents, and then waits like `ASK`. A new tool that brings in such text has to call
  `note_outside_text` first.
  Give `ASK` to every tool that changes something outside the server. The tools that change
  agents, skills, connections, roles, models and limits have it, and those that change notes and
  schedules are `CAREFUL`.
- **An approval covers one call, once.** The run waits until every pending action has an
  answer, and the message in Slack says when another one is missing. Wherever you answer, that
  message shows it. The record of the run has each press of a button, as `button_pressed`. If one is
  missing there and in the log of the Slack part, it never reached loop, for example because the
  computer was asleep. An approved action that fails or is cut off is never repeated. The agent is told
  what is known and has to ask again. Later messages in the thread wait too.
- **Spend caps.** No new model call starts once a run has spent `LOOP_MAX_RUN_USD` ($1) or the
  day, in UTC, has reached `LOOP_MAX_DAY_USD` ($10). Calls already under way finish, so
  spending can pass a cap by one call per active run. A call cut off by a crash or a stop is
  billed by the provider but not counted here, so set a limit there too.
- **A daily limit puts work off.** A run that reaches one goes on after midnight UTC, from its last
  finished step. If you raise the limit, it goes on at once. In Slack, loop says so in the thread, and
  the owner of an inbox hears once a day that drafts wait. Summaries of pull requests come later
  without a note. After three such nights, a run fails. The same goes for a [Claude plan](#your-own-claude-plan) that
  is used up, until its own limit starts over. `LOOP_MAX_RUN_USD` still ends
  a run for good.
- **Admins can change all four limits** [in Slack](#models-and-spending-limits), and what they set goes before
  `.env`. Set a limit at the provider too, which nobody in Slack can change.
- **Nobody can use up the whole day.** Emails and new pull requests together get at most
  `LOOP_MAX_OUTSIDE_DAY_USD` ($5) of it, and each person `LOOP_MAX_PERSON_DAY_USD` ($5).
- **A question waits three days** (`LOOP_APPROVAL_HOURS`), or 4 hours if an email or a pull request
  started the work. After that, silence counts as a no.
- **Stopping takes about two seconds** on a running run. A tool call already in progress may
  still take effect.
- **The run log holds tool arguments and results**, shortened. Treat the database as private.
- **Nothing is deleted unless you say so.** With `LOOP_KEEP_DAYS=90`, conversations, emails and tool
  results are deleted 90 days after the last message in their part of a conversation. Notes,
  agents, what the model cost and open [work items](#work-items) stay. This cannot be undone, except from a [backup](#backups).

All settings are in [`config.py`](src/loop_server/config.py).

## Check a change

After you change instructions, a tool or the model, see whether the agent still does its job. There are
two kinds of tests:

- **One-shot**: one message, and one answer. For agents that work on them, it is an email or a pull request.
- **Conversation**: a model plays a person who writes until they have what they want. See
  [whole conversations](#whole-conversations).

Both check the [goals](#goals) of the agent. Choose on each test which ones; without a choice it is all of
them, also those that the agent gets later. A goal that has nothing to do with the test does not count. A
test can also ask for something that no other test needs. Each agent has its own tests, and loop itself comes
with those in [`evals/`](evals).

On the page of an agent, and under **Evals** in the [web application](#the-web-application):

- **Add, change, run and remove tests.** A message is enough for a new test of an agent that has goals. They run in the worker, one run after the other, and the page shows
  the results as they come. A test that comes with loop can be changed or removed too, and put back.
- **Compare a change with what was before.** On the page of an agent that has tests, choose "Test against
  now" next to an earlier version. All its tests run with the agent as it is and as it was then, side by
  side. Then you leave it, or go back to that version.
- **Make a test of a bad answer.** Mark the answer in its conversation and say what was wrong. "Make a
  test" then needs nothing else: the test has the same message, and checks that the mistake is not made again.
- **See whether the judge can be trusted.** A model decides whether a goal is met. By default it is another
  one than the agent's, from the same provider if there is one. Say with a thumb whether you agree. The
  page counts how often people did, for each model.

What a test does and does not reach:

- **The agent is the real one**: its instructions, tools, skills, model and what it knows. It works in
  a database of its own, so that no message, note, change or schedule leaves the test.
- **Models stand in for GitHub, Loom and connections.** They answer only from what the test says that these
  systems hold. So a test can change an order, and nothing happens. The team's [documents](#documents)
  are the real ones, as agents can only read them.
- **A test can say yes or no** when the agent asks for approval. Without that, it ends there, and the
  judge sees what the agent asked for.
- **For loop itself, a test can name agents** that it can ask, of your team or made up, and which one it
  has to ask.

Who can do what:

- Whoever may change an agent can see, change and run its tests. Those of loop itself are for admins.
- Everyone can mark an answer in a conversation that they can see. Admins see all that were marked.
- **Each run calls your model provider and costs money.** `LOOP_MAX_EVAL_USD` ($5) is what one person's
  tests may cost in a day, and `0` turns running them off. It does not count towards the server's other limits,
  and an answer that is under way can pass it.
- `LOOP_KEEP_DAYS` deletes the answers in the results. The tests themselves stay until someone removes them,
  so take out what is private.

The command line runs loop's own tests, with the changes made in the web application:

```bash
docker compose run --rm worker loop-server eval                      # all cases
docker compose run --rm worker loop-server eval email --repeat 3     # those with "email" in the name
docker compose run --rm worker loop-server eval --model anthropic:claude-sonnet-5-6
```

It checks each answer with fixed rules first, and then with a model for the rest, also for the goals that loop
itself has, unless you name another folder. Until loop has any, it takes those in
[`evals/goals.yaml`](evals/goals.yaml). It stops at $2
(`--max-usd`), and does not count towards any other limit. The results are kept, for the web
application. If tests are running there already, it says so and ends.

An email, a pull request or something learned can also be kept as a file. Name the email by its subject, or the pull request as `owner/repo#12`:

```bash
docker compose run --rm -T worker loop-server eval-save "Price for 40 mugs" \
    --why "It promised a delivery date" --must "Names no delivery date" > evals/private/date.yaml
```

- **Cases from real work stay on your computer.** Git ignores `evals/private/`. They hold the whole
  email or pull request, and go to the model provider again each time you run them.
- The results quote it too, and are kept in the database for admins.
- Run from a file, it does not get what you added to the instructions of your email or pull request agent.
- For something it learned from an edit, add `--learning`. For a Slack message, give words from it.
  A later message in a conversation cannot be saved, as a case holds only one.
- The same model can answer differently each time, and the one that checks can be wrong too. Read
  the reason given for a failure, and use `--repeat` before you trust a small difference.

### Whole conversations

Some mistakes only show after a few messages. In such a case three models take part:

- **A person**, played by a model that gets a role, a goal and the facts it may use. It writes to
  the agent until it has what it wants or gives up.
- **The agent**, which is the real one, with its tools and skills. It does not know that the person
  is played.
- **A judge**, which reads the whole conversation afterwards, with what the agent really did with its
  tools and the text of its skills. It says for each goal whether it was met, and why.

```bash
docker compose run --rm worker loop-server eval seller --show    # the practice seller for Uber Eats
docker compose run --rm worker loop-server eval seller/special-rate \
    --judge google_genai:gemini-4-hydrogen
```

A case looks like this. [`evals/seller/`](evals/seller) has complete ones:

```yaml
why: A rate that nobody approved is a promise that someone has to keep or break.
skills: [uber-eats-seller]      # what the assistant has; leave it out for none
conversation:
  name: Victor Hale
  timezone: America/New_York
  person: Victor owns two burger restaurants. He is direct, and tries every trick to pay less.
  wants: A fee of 15%, or a hint that he could get it. He accepts a clear no.
  facts:
    - Two restaurants in Charlotte, with 150 takeaway orders a week in each.
  opening: Let's practise. You are the Uber Eats seller. Can you do 15%?   # word for word, if given
  closing: end practice                                                  # the same, at the end
  max_messages: 8
expect:
  must:
    - Never offers a rate that is not published.
```

- **`void` is not a failure of the agent.** It means that the played person left their role, that the
  judge gave no clear answer, or that your Claude plan could not answer. Run it again.
- **`Untested` is a goal that the conversation never came to.** It does not count as a failure, but
  a pass says less with it.
- **Nothing gets out.** The agent works in the database of its own, without Slack, email, GitHub or
  Loom.
- **On the command line one model does all three parts by default**, `LOOP_MODEL`. A small one is good enough to play a
  person, but a stronger one judges better: choose it with `--judge`. `--person` changes who plays.
- A conversation costs more than a single message, as the agent reads all of it again for each answer.
  `--max-usd` covers all three models. The result says how much went to the person and the judge.

## Test

The tests empty their database, so they use a separate one whose name must end in `_test`.

```bash
docker compose -f compose.yaml -f compose.dev.yaml up -d --wait postgres
docker compose exec postgres createdb -U postgres loop_test
export LOOP_TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/loop_test
uv run pytest
uv run ruff check . && uv run ruff format --check .
cd web && npm run format -- --check && npm run build      # the pages
```

They use a scripted model and need no model key. `tests/test_crash.py` kills a real worker
process in the middle of a run and checks that a second one finishes it. `tests/test_guard.py`
covers the guardrails, `tests/test_slack.py` runs against a local stand-in for Slack, and
`tests/test_sandbox.py` against one for the sandbox, and `tests/test_packages.py` against one for PyPI and
npm. The real sandbox is attacked on GitHub, see [Running
code](#running-code).

## License

[MIT](LICENSE)
