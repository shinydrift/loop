/** What the server hands to each page. See src/loop_server/views.py. */

export type Visitor = { person: string; is_admin: boolean; timezone: string; key: string }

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

export type Conversation = {
  turn: Turn
  turns: (Turn & { asked: string; answer: string })[]
  has_more: boolean
  waited: string
  chosen: number
  is_running: boolean
  steps: Step[]
}

export type Between = {
  days: number
  agent: string
  agents: string[]
  more: string | null
  newest: string | null
  pairs: {
    asker: string
    agent: string
    times: number
    failed: number
    typical: string
    cost: string
  }[]
  asked: {
    asker: string
    agent: string
    person: string | null
    at: string
    outcome: string
    question: string
    answer: string
    time: string
    cost: string
    link: string
  }[]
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
  team: AgentRow[]
  built_in: AgentRow[]
  can_add: boolean
  tools: Pick[]
  skills: Pick[]
  name: string
  instructions: string
  problem: string
}

export type Change = { what: string; now: string; then: string; lines: string[] }

export type Pick = { name: string; title: string; about: string; rule: string; is_on: boolean }

export type Agent = AgentRow & {
  tab: string
  problem: string
  text: string
  is_built_in: boolean
  is_from_settings: boolean
  reads_strangers: boolean
  runs_as: string
  instructions: string
  tools: Pick[]
  skills: Pick[]
  can_schedule: boolean
  repositories: string
  saved_runs_as: string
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
  versions: { number: number; what: string; saved_by: string; at: string; changes: Change[] }[]
  keeps_knowledge: boolean
  uses_knowledge: boolean
  knows: { text: string; added_by: string; added_at: string }[] | null
}

export type Review = {
  path: string
  done: string
  is_removal: boolean
  goes_on: boolean
  title: string
  button: string
  text: string
  changes: Change[]
  form: [string, string][]
}

export type Goals = {
  goals: {
    id: string
    title: string
    agent: string
    is_read: boolean
    target: string
    now: string
    state: string
    note: string
    read_at: string
    misses: { reason: string; link: string }[]
  }[]
  agents: string[]
  measures: Option[]
  most_usd: string | null
  problem: string
  form: { agent: string; measure: string; target: string; text: string }
}

export type Evals = {
  standings: { agent: string; passed: number; cases: number; failing: string[] }[]
  runs: {
    id: string
    at: string
    model: string
    judge: string
    passed: number
    cases: number
    void: number
    cost: string
  }[]
  chosen: string | null
  results: {
    name: string
    agent: string
    outcome: "passed" | "failed" | "void"
    problems: string[]
    met: number
    verdicts: { goal: string; met: boolean | null; reason: string }[]
    answer: string
  }[]
  cases: string[]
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
  files: string[]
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
}

export type ConnectionRow = {
  name: string
  url: string
  links_to: string
  added_by: string
  how: "none" | "account" | "key"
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
  tools: {
    name: string
    about: string
    mode: string
    set_by: string
    only_reads: boolean
    has_changed: boolean
    is_there: boolean
  }[]
}

export type You = {
  accounts: Account[]
  code: { code: string; url: string; minutes: number; problem: string } | null
  notes: { id: string; text: string; is_learned: boolean; at: string }[]
  booked: { id: string; task: string; next_at: string; repeats: string }[]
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

export type Pages = {
  health: Health
  conversations: Conversations
  conversation: Conversation
  between: Between
  agents: Agents
  agent: Agent
  review: Review
  goals: Goals
  evals: Evals
  suggestions: Suggestions
  skills: { skills: Skill[] }
  skill: Skill
  people: People
  settings: Settings
  connections: { connections: ConnectionRow[] }
  connection: Connection
  you: You
  waiting: Waiting
  leave: { link: string }
  note: { title: string; text: string }
  sign_in: { text: string; link: string }
}

export type Payload = {
  [Name in keyof Pages]: { page: Name; visitor: Visitor | null; data: Pages[Name] }
}[keyof Pages]
