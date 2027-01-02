/** What the server hands to each page. See src/loop_server/views.py. */

export type Look = { icon: string; color: string }

export type Visitor = {
  person: string
  is_admin: boolean
  timezone: string
  key: string
  /** By the name of the agent. Without those that nobody chose one for. */
  looks: Record<string, Look>
}

export type Option = { value: string; label: string }

export type Health = {
  days: number
  ranges: Option[]
  agents: string[]
  agent: string
  alerts: {
    kind: string
    title: string
    agent: string
    text: string
    link: string
    leads_to: string
  }[]
  runs: number
  failed: number
  cost: string
  cost_today: string
  day_limit: string | null
  waiting: number
  longest_wait: string
  chart: Day[]
  limit_line: number | null
  limits: Standing[]
  /** The agents that this visitor may set limits for. */
  limited: string[]
  measures: Option[]
  by_agent: {
    name: string
    runs: number
    failed: number
    typical: string
    slow: string
    cost: string
  }[]
  tools: {
    name: string
    agent: string
    runs: number
    failed: number
    typical: string
    problem: string
    at: string
  }[]
}

export type Day = {
  day: string
  short: string
  done: number
  failed: number
  other: number
  cost: number
  spent: string
}

export type Turn = {
  id: string
  thread: string
  title: string
  agent: string
  person: string | null
  began: string
  outcome: string
  time: string
  cost: string
  at: string
}

export type Conversations = {
  turns: Turn[]
  agents: string[]
  agent: string
  show: string
  shows: Option[]
  more: string | null
  newest: string | null
  keep_days: number
}

export type Step = {
  kind: "model" | "tool" | "agent" | "wait" | "problem"
  name: string
  depth: number
  failed: boolean
  is_open: boolean
  left: number
  width: number
  time: string
  facts: { what: string; text: string }[]
}

/** What an agent handed over with its answer. */
export type GivenFile = { id: string; name: string; size: string }

export type Conversation = {
  turn: Turn
  turns: (Turn & {
    asked: string
    answer: string
    answered_at: string
    asked_is_text: boolean
    answer_is_text: boolean
    has_links: boolean
    files: GivenFile[]
    bad: string
    can_test: boolean
  })[]
  has_more: boolean
  waited: string
  is_running: boolean
  steps: Step[]
}

export type AgentRow = {
  name: string
  does: string
  owner: string
  starts: string
  model: string
  runs: number
  failed: number
  trouble: string
  can_change: boolean
  is_itself: boolean
  paused: boolean
  version: string
}

export type Agents = {
  agents: AgentRow[]
  can_add: boolean
  name: string
  instructions: string
  problem: string
}

export type Change = { what: string; now: string; then: string; lines: string[] }

export type Pick = {
  name: string
  title: string
  about: string
  rule: string
  is_on: boolean
  /** The system that a tool is listed under. Empty for skills. */
  group: string
}

export type Agent = AgentRow & {
  tab: string
  problem: string
  text: string
  triggers: string[]
  is_yours: boolean
  watches_inbox: boolean
  reads_strangers: boolean
  runs_as: string
  instructions: string
  goals: Pick[]
  /** Null for those who may not change it. */
  tests: TestSummary | null
  can_test: boolean
  reads_answers: boolean
  tools: Pick[]
  skills: Pick[]
  repositories: string
  saved_runs_as: string
  notes: string
  channel: string
  places: Option[]
  is_for_you: boolean
  waits_for_you: boolean
  days: string
  all_days: Option[]
  time: string
  timezone: string
  full_model: string
  models: string[]
  default_model: string
  own_model: string
  about_models: Record<string, string>
  /** What to know about its tools, as strangers can start it. */
  warning: string
  versions: { number: number; what: string; saved_by: string; at: string; changes: Change[] }[]
  keeps_knowledge: boolean
  uses_knowledge: boolean
  knows: { text: string; added_by: string; added_at: string }[] | null
}

export type Review = {
  path: string
  done: string
  is_removal: boolean
  can_try: boolean
  goes_on: boolean
  title: string
  button: string
  text: string
  changes: Change[]
  form: [string, string][]
}

/** How one agent does against a goal or a limit. */
export type Standing = {
  id: string
  agent: string
  title: string
  target: string
  now: string
  state: string
  note: string
  read_at: string
  misses: { reason: string; link: string }[]
}

export type Goal = {
  id: string
  text: string
  made_by: string
  may_change: boolean
  /** How many agents have it that this visitor may not change. */
  others: number
  /** One for each agent that has it. */
  standings: Standing[]
  /** Of all of them together. Empty if no agent has it. */
  state: string
}

type AboutGoals = { agents: string[]; most_usd: string | null; enough: number }

export type Goals = AboutGoals & { goals: Goal[] }

export type GoalPage = AboutGoals & Goal

export type EvalRun = {
  id: string
  at: string
  status: "waiting" | "running" | "done" | "stopped" | "failed"
  is_going: boolean
  stopping: boolean
  model: string
  judge: string
  person: string
  judges_itself: boolean
  asked_by: string
  compares: boolean
  passed: number
  cases: number
  changed_passed: number
  changed_cases: number
  void: number
  results: number
  planned: number
  problem: string
  cost: string
}

/** How the tests of an agent went the last time. */
export type TestSummary = {
  tests: number
  passed: number
  failed: string[]
  ran_at: string
  run: string
  is_going: boolean
}

export type Evals = {
  agents: (TestSummary & { name: string })[]
  bad: {
    id: string
    note: string
    by: string
    at: string
    agent: string
    link: string
    can_test: boolean
  }[]
  left: string
  is_on: boolean
}

export type AgentEvals = {
  agent: string
  is_itself: boolean
  /** How many the agent has. */
  goals: number
  tests: {
    name: string
    about: string
    is_conversation: boolean
    changed_by: string
    passed: boolean | null
    at: string
  }[]
  removed: string[]
  runs: EvalRun[]
  agreement: { judge: string; agreed: number; rated: number }[]
  cast: { model: string; judge: string; person: string }
  models: string[]
  left: string
  is_on: boolean
}

/** One test, to fill in. */
export type Eval = {
  agent: string
  name: string
  was: string
  body: string
  /** Those of the agent. */
  goals: Option[]
  /** What a test of one shot can begin with. */
  inputs: Option[]
  can_talk: boolean
  is_itself: boolean
  is_shipped: boolean
  changed_by: string
  changed_at: string
  last_run: string
  last_passed: boolean | null
  tools: string[]
  skills: string[]
  team: string[]
  problem: string
}

export type EvalResult = {
  place: number
  side: "now" | "changed"
  outcome: "passed" | "failed" | "void"
  problems: string[]
  met: number
  verdicts: {
    goal: string
    met: boolean | null
    reason: string
    /** Whether only this test asks for it, and not a goal of the agent. */
    is_own: boolean
    agrees: boolean | null
  }[]
  turns: { said: string; is_text: boolean; answer: string; steps: Step[] }[]
  /** Whether it passed the last time before this run. */
  was: boolean | null
}

export type EvalRunPage = {
  agent: string
  run: EvalRun
  tests: { name: string; is_there: boolean; results: EvalResult[] }[]
  save: [string, string][]
  /** The number of the version that it is compared with, if it is not a change. */
  earlier: string
  agreed: number
  rated: number
}

export type Suggestion = {
  id: string
  kind: string
  title: string
  shown: string
  why: string
  status: string
  result: string
  at: string
  decided_at: string
  link: string
  is_from_team: boolean
}

export type Suggestions = {
  waiting: Suggestion[]
  decided: Suggestion[]
  findings: { about: string; text: string; at: string }[]
  days: number
}

export type Skill = {
  name: string
  description: string
  problem: string
  agents: string[]
  saved_by: string
  saved_at: string
  text: string
  /** Goes along with a change, so that it undoes nobody else's. */
  seen: string
  files: { path: string; size: string }[]
  /** Files that cannot be used. */
  left_out: string[]
  license: string
  /** What it says that it needs. */
  compatibility: string
  metadata: { name: string; value: string }[]
  /** The tools that its author wants to run without a question. loop only shows them. */
  allowed_tools: string[]
  /** Whether agents that have it can run code because of it. */
  brings_code: boolean
}

export type Plugin = {
  name: string
  title: string
  about: string
  version: string
  /** Who uploaded it. Empty for one that comes with loop. */
  added_by: string
  /** Empty if it is not installed. */
  installed_by: string
  installed_at: string
  /** Whether there is another version than the one that is installed. */
  is_newer: boolean
  has_agents: boolean
  /** What is left to do for whoever looks. */
  steps: { kind: "account" | "inbox" | "finish" | "channel"; text: string; service: string }[]
  /** All that it adds. */
  text: string
  /** Those without an answer so far. */
  questions: { key: string; ask: string; optional: boolean }[]
}

export type People = {
  people: { person: string; role: string; given_by: string; last_at: string }[]
  roles: (Option & { may: string })[]
}

export type Settings = {
  wishes: string
  skills: Pick[]
  limits: { name: string; what: string; now: string; default: string }[]
  model: string
  own_model: string
  default_model: string
  models: string[]
  about_models: Record<string, string>
  seen: { loop: string; limits: string; model: string }
  tab: "team" | "you"
  notes: { id: string; text: string; is_learned: boolean; at: string }[]
  booked: { id: string; task: string; next_at: string; repeats: string }[]
  keys: {
    id: string
    name: string
    read_only: boolean
    expires_at: string
    last_used_at: string
  }[]
  key_days: number[]
  /** Only right after it was made. */
  new_key: string
}

/** A connection to another system, or a set of tools that loop brings. */
export type ConnectionRow = {
  name: string
  title: string
  about: string
  group: string
  /** loop brings these tools. */
  is_own: boolean
  can_go: boolean
  /** This server has what they need, such as a Loom. */
  is_ready: boolean
  url: string
  links_to: string
  added_by: string
  how: "none" | "account" | "key" | "github" | "built_in"
  sign_in: string
  agents: string[]
  on: number
  changed: string[]
}

export type Account = {
  service: string
  name: string
  about: string
  how: "link" | "code" | "key"
  account: string
  connected_at: string
  problem: string
}

export type Connection = ConnectionRow & {
  problem: string
  mine: Account | null
  redirect: string
  modes: Option[]
  warnings: { at_once: string; always: string }
  tools: {
    name: string
    title: string
    about: string
    mode: string
    set_by: string
    only_reads: boolean
    has_changed: boolean
    is_there: boolean
    takes: string
    seen: string
  }[]
}

export type Connections = {
  connections: ConnectionRow[]
  accounts: Account[]
  code: { code: string; url: string; minutes: number; problem: string } | null
}

export type Waiting = {
  asked: {
    id: string
    run: string
    agent: string
    question: string
    text: string
    at: string
    link: string
  }[]
  wants: { name: string; saved_by: string; version: string }[]
  offer: { text: string; seen: string } | null
}

export type WorkItem = {
  number: number
  objective: string
  agent: string
  owner: string
  about: string
  state: "open" | "waiting" | "done" | "dropped"
  is_overdue: boolean
  waiting_for: string | null
  due: string | null
  closed_at: string | null
}

export type WorkItems = { items: WorkItem[]; closed: boolean }

export type WorkItemPage = WorkItem & {
  done_when: string[]
  is_mine: boolean
  created_at: string
  history: {
    what: string
    at: string
    by: string
    text: string
    waiting_for: string | null
    link: string | null
  }[]
}

export type Pages = {
  health: Health
  conversations: Conversations
  conversation: Conversation
  agents: Agents
  agent: Agent
  review: Review
  goals: Goals
  goal: GoalPage
  evals: Evals
  agent_evals: AgentEvals
  eval: Eval
  eval_run: EvalRunPage
  suggestions: Suggestions
  skills: { skills: Skill[] }
  skill: Skill
  plugins: { plugins: Plugin[] }
  plugin: Plugin
  people: People
  settings: Settings
  connections: Connections
  connection: Connection
  waiting: Waiting
  work: WorkItems
  work_item: WorkItemPage
  leave: { link: string }
  note: { title: string; text: string }
  sign_in: { text: string; link: string }
}

export type Payload = {
  [Name in keyof Pages]: { page: Name; visitor: Visitor | null; data: Pages[Name] }
}[keyof Pages]
