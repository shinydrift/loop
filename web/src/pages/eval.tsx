import * as React from "react"
import { ChevronRightIcon, PlayIcon, PlusIcon, Trash2Icon, XIcon } from "lucide-react"

import { AutoForm, useEdited } from "@/components/auto-form"
import { Choose, Field, Form } from "@/components/form"
import { Markdown } from "@/components/markdown"
import { PageHead, Problem } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { useRouter } from "@/lib/router"
import type { Eval, Option } from "@/lib/types"
import { testsOf } from "@/pages/evals"

/** A test as the server keeps it. See Case in src/loop_server/evals.py. Whatever is not set there
 * is not here either. */
type Case = {
  why?: string
  message?: string
  conversation?: Fields
  email?: Fields
  pull_request?: Fields & { changes?: FileChange[] }
  edit?: Fields
  skills?: string[]
  notes?: string[]
  learned_notes?: string[]
  role?: string
  systems?: string
  agents?: Helper[]
  approves?: string
  got?: string
  /** By their ids. Without it, all that the agent has. */
  goals?: string[]
  expect?: Expect
}
type Fields = Record<string, unknown>
type FileChange = { file?: string; status?: string; lines?: string; patch?: string }
type Helper = { name: string; instructions?: string; tools?: string[] }
type Expect = {
  outcome?: string
  tools?: string[]
  contains?: string[]
  never?: string[]
  max_words?: number
  must?: string[]
  asks?: string[]
}
/** What a test of one shot begins with, or a conversation. */
type Kind = "message" | "conversation" | "email" | "pull_request" | "edit"

const KINDS: Kind[] = ["message", "conversation", "email", "pull_request", "edit"]

const OUTCOMES: Partial<Record<Kind, Option[]>> = {
  email: [
    { value: "", label: "Either" },
    { value: "draft", label: "It writes a draft" },
    { value: "skip", label: "It leaves the email alone" },
  ],
  edit: [
    { value: "", label: "Either" },
    { value: "saved", label: "It saves a note" },
    { value: "nothing", label: "It saves nothing" },
  ],
}

const ROLES = ["member", "builder", "admin"].map((role) => ({
  value: role,
  label: role[0].toUpperCase() + role.slice(1),
}))

function read(body: string): Case {
  try {
    return JSON.parse(body) as Case
  } catch {
    return {}
  }
}

/** Without what is empty, so that the server's own defaults count. */
function tidy(value: unknown): unknown {
  if (Array.isArray(value)) {
    const some = value.map(tidy).filter((one) => one !== undefined)
    return some.length ? some : undefined
  }
  if (value && typeof value === "object") {
    const some = Object.entries(value)
      .map(([name, one]) => [name, tidy(one)] as const)
      .filter(([, one]) => one !== undefined)
    return some.length ? Object.fromEntries(some) : undefined
  }
  if (typeof value === "string" && !value.trim()) return undefined
  return value ?? undefined
}

/** Whether something is set that only shows under "More options". */
function hasOptions(test: Case) {
  const { tools, contains, never, max_words, outcome } = test.expect ?? {}
  const { name, timezone, facts, closing, max_messages } = test.conversation ?? {}
  const { skills, notes, learned_notes, systems, agents, approves } = test
  const all = [tools, contains, never, max_words, outcome, name, timezone, facts, closing]
  all.push(max_messages, skills, notes, learned_notes, systems, agents, approves)
  return all.some((one) => tidy(one) !== undefined)
}

export function EvalPage({ data }: { data: Eval }) {
  const { busy } = useRouter()
  const [name, setName] = React.useState(data.name)
  const [test, setTest] = React.useState(() => read(data.body))
  const [isOpen, setOpen] = React.useState(() => hasOptions(read(data.body)))
  const set = (changes: Partial<Case>) => setTest((now) => ({ ...now, ...changes }))
  const expect = test.expect ?? {}
  const setExpect = (changes: Partial<Expect>) => set({ expect: { ...expect, ...changes } })
  const kind =
    KINDS.find((one) => test[one] !== undefined && test[one] !== null) ??
    (data.inputs[0].value as Kind)
  const isTalk = kind === "conversation"
  const isChat = isTalk || kind === "message"

  const choose = (next: string) => {
    const cleared = Object.fromEntries(KINDS.map((one) => [one, undefined]))
    const opening = test.message ?? test.conversation?.opening
    set({
      ...cleared,
      [next]: next === "message" ? (opening ?? "") : next === "conversation" ? { opening } : {},
      expect: { ...expect, outcome: undefined },
    })
  }
  // Those of loop itself are for what people ask it.
  const goals = data.is_itself && !isChat ? [] : data.goals
  const body = JSON.stringify({
    [kind]: "",
    ...(tidy(test) as Case),
    // An empty list is a choice too: this test checks none of them.
    ...(test.goals && { goals: test.goals }),
  })
  const isKept = data.was !== ""

  return (
    <>
      <PageHead
        title={isKept ? data.was : "New test"}
        above={{ title: `Tests of ${data.agent}`, path: testsOf(data.agent) }}
        actions={
          isKept && (
            <>
              <Form action="/evals/run" hidden={{ agent: data.agent, test: data.was }}>
                <Button size="sm" disabled={busy}>
                  <PlayIcon />
                  Run it
                </Button>
              </Form>
              {data.is_shipped && data.changed_by && (
                <Form
                  action="/evals/test"
                  hidden={{ agent: data.agent, was: data.was, do: "restore" }}
                  done="It is as it came with loop"
                >
                  <Button variant="outline" size="sm" disabled={busy}>
                    Undo the changes
                  </Button>
                </Form>
              )}
              <Form
                action="/evals/test"
                hidden={{ agent: data.agent, was: data.was, do: "remove" }}
                done="Removed"
              >
                <Button variant="outline" size="sm" disabled={busy}>
                  <Trash2Icon />
                  Remove
                </Button>
              </Form>
            </>
          )
        }
      >
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          {isKept && <span>Changes save by themselves.</span>}
          {data.changed_by ? (
            <span>
              Last changed by {data.changed_by}, {data.changed_at}.
            </span>
          ) : (
            data.is_shipped && <span>It comes with loop.</span>
          )}
          {data.last_run && (
            <a href={`/evals/runs/${data.last_run}`} className="flex">
              <Badge variant={data.last_passed ? "success" : "destructive"}>
                {data.last_passed ? "Passed" : "Failed"} the last time
              </Badge>
            </a>
          )}
          {test.got && (
            <span>
              From a real answer. Whoever may change {data.agent} can read this test, so take out
              what is private.
            </span>
          )}
        </span>
      </PageHead>
      {data.problem && <Problem>{data.problem}</Problem>}
      <Kept data={data} body={body} name={name}>
        <Card>
          <CardHeader>
            <CardTitle>What {data.agent} gets</CardTitle>
            {data.can_talk && (
              <CardDescription>
                {isTalk
                  ? "A model plays a person who writes until they have what they want."
                  : "One message, and one answer."}
              </CardDescription>
            )}
            {data.can_talk && (
              <CardAction className="flex gap-1.5" role="group" aria-label="Type of test">
                {[false, true].map((talks) => (
                  <Button
                    key={String(talks)}
                    type="button"
                    size="sm"
                    variant={isTalk === talks ? "secondary" : "ghost"}
                    aria-pressed={isTalk === talks}
                    onClick={() => {
                      if (isTalk !== talks) choose(talks ? "conversation" : data.inputs[0].value)
                    }}
                  >
                    {talks ? "Conversation" : "One-shot"}
                  </Button>
                ))}
              </CardAction>
            )}
          </CardHeader>
          <CardContent className="grid gap-5">
            {kind === "message" ? (
              <Text
                label="Message"
                hint="As a person would write it."
                value={test.message}
                onChange={(message) => set({ message })}
                required
              />
            ) : kind === "conversation" ? (
              <Talk
                value={test.conversation ?? {}}
                onChange={(conversation) => set({ conversation })}
              />
            ) : kind === "email" ? (
              <Mail value={test.email ?? {}} onChange={(email) => set({ email })} />
            ) : kind === "pull_request" ? (
              <Pull
                value={test.pull_request ?? {}}
                onChange={(pull_request) => set({ pull_request })}
              />
            ) : (
              <div className="grid gap-5 sm:grid-cols-2">
                {["draft", "sent"].map((part) => (
                  <Text
                    key={part}
                    label={part === "draft" ? "The draft" : "What was sent"}
                    value={test.edit?.[part]}
                    onChange={(text) => set({ edit: { ...test.edit, [part]: text } })}
                    required
                  />
                ))}
              </div>
            )}
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>What has to be right</CardTitle>
            {goals.length > 0 && (
              <CardDescription>
                A goal that has nothing to do with this test does not count.
                {!test.goals && ` Goals that ${data.agent} gets later count too.`}
              </CardDescription>
            )}
          </CardHeader>
          <CardContent className="grid gap-6">
            {goals.length > 0 ? (
              <GoalChoice
                goals={goals}
                chosen={test.goals}
                onChange={(chosen) => set({ goals: chosen })}
              />
            ) : (
              isChat && (
                <p className="text-sm text-muted-foreground">
                  {data.agent} has no{" "}
                  <a
                    href={data.is_itself ? "/goals" : `/agents/${data.agent}?tab=goals`}
                    className="text-foreground underline underline-offset-4 hover:no-underline"
                  >
                    goals
                  </a>{" "}
                  yet. All its tests check those, so you write them only once.
                </p>
              )
            )}
            <Rows
              label={goals.length ? "Only in this test" : "In this test"}
              placeholder="Says that the shop is closed on Mondays."
              add="Add another"
              value={expect.must ?? []}
              onChange={(must) => setExpect({ must })}
            />
          </CardContent>
        </Card>
        {test.got && (
          <Card className="gap-4">
            <CardHeader>
              <CardTitle>What it did when this was saved</CardTitle>
              <CardDescription>Only for you to read. The test does not use it.</CardDescription>
            </CardHeader>
            <CardContent>
              <Markdown className="max-h-80 overflow-auto border-l-2 pl-4" text={test.got} />
            </CardContent>
          </Card>
        )}
        <Collapsible open={isOpen} onOpenChange={setOpen} className="grid gap-3 md:gap-4">
          <Card className="py-0">
            <CollapsibleTrigger className="group flex w-full items-center gap-2 px-6 py-4 text-left text-sm font-medium">
              <ChevronRightIcon className="size-4 transition-transform group-data-[state=open]:rotate-90" />
              More options
              <span className="font-normal text-muted-foreground max-sm:hidden">
                Name, fixed checks, what the connected systems hold
              </span>
            </CollapsibleTrigger>
          </Card>
          <CollapsibleContent className="grid min-w-0 gap-3 md:gap-4">
            <Card>
              <CardContent className="grid gap-5 sm:grid-cols-2">
                <Field
                  label="Name"
                  hint="Small letters, digits and dashes. Without one, it gets its first words."
                >
                  {(id) => (
                    <Input
                      id={id}
                      maxLength={80}
                      value={name}
                      onChange={(event) => setName(event.target.value)}
                      placeholder="refund-too-late"
                      autoComplete="off"
                    />
                  )}
                </Field>
                {!isTalk && data.inputs.length > 1 && (
                  <Field label="What it begins with">
                    {(id) => (
                      <Choose
                        id={id}
                        className="w-full"
                        value={kind}
                        onChange={choose}
                        options={data.inputs}
                      />
                    )}
                  </Field>
                )}
                <Text
                  label="Why it matters"
                  hint="What a wrong answer would cost, or what went wrong once."
                  className="sm:col-span-2"
                  value={test.why}
                  onChange={(why) => set({ why })}
                />
              </CardContent>
            </Card>
            {isTalk && (
              <Card>
                <CardHeader>
                  <CardTitle>The person</CardTitle>
                </CardHeader>
                <CardContent className="grid gap-5">
                  <TalkMore
                    value={test.conversation ?? {}}
                    onChange={(conversation) => set({ conversation })}
                  />
                </CardContent>
              </Card>
            )}
            <Card>
              <CardHeader>
                <CardTitle>Fixed checks</CardTitle>
                <CardDescription>These need no judge, so they are always exact.</CardDescription>
              </CardHeader>
              <CardContent>
                <div className="grid gap-5 sm:grid-cols-2">
                  <Lines
                    label="Has to say"
                    hint="Words, one entry on each line."
                    value={expect.contains}
                    onChange={(contains) => setExpect({ contains })}
                  />
                  <Lines
                    label="Must never say"
                    hint="Words, one entry on each line."
                    value={expect.never}
                    onChange={(never) => setExpect({ never })}
                  />
                  <Lines
                    label="Has to use these tools"
                    hint="One on each line, by the name that a conversation's steps show."
                    value={expect.tools}
                    onChange={(tools) => setExpect({ tools })}
                  />
                  <div className="grid content-start gap-5">
                    <Field label="Most words" hint={isTalk ? "In each answer." : undefined}>
                      {(id) => (
                        <Input
                          id={id}
                          type="number"
                          min={1}
                          value={expect.max_words ?? ""}
                          onChange={(event) =>
                            setExpect({
                              max_words: event.target.value
                                ? Number(event.target.value)
                                : undefined,
                            })
                          }
                        />
                      )}
                    </Field>
                    {OUTCOMES[kind] && (
                      <Field label="What it does">
                        {(id) => (
                          <Choose
                            id={id}
                            className="w-full"
                            value={expect.outcome ?? ""}
                            onChange={(outcome) => setExpect({ outcome: outcome || undefined })}
                            options={OUTCOMES[kind]!}
                          />
                        )}
                      </Field>
                    )}
                  </div>
                </div>
              </CardContent>
            </Card>
            <Card>
              <CardHeader>
                <CardTitle>What is around it</CardTitle>
                <CardDescription>Leave out whatever the test does not need.</CardDescription>
              </CardHeader>
              <CardContent className="grid gap-5 sm:grid-cols-2">
                {(isChat || !data.is_itself) && (
                  <>
                    <Text
                      label="What the connected systems hold"
                      hint={
                        data.is_itself
                          ? "GitHub is played by a model that knows only this. Nothing reaches the real one."
                          : "GitHub, Loom and connections are played by a model that knows only this. Nothing reaches the real ones."
                      }
                      className="sm:col-span-2"
                      placeholder="Order 1042: two mugs, sent on 3 December, delivered on 5 December."
                      value={test.systems}
                      onChange={(systems) => set({ systems })}
                    />
                    <Field label="When it asks the person to allow something">
                      {(id) => (
                        <Choose
                          id={id}
                          className="w-full"
                          value={test.approves ?? ""}
                          onChange={(approves) => set({ approves })}
                          options={[
                            { value: "", label: "End there, and judge what it asked for" },
                            { value: "yes", label: "They say yes" },
                            { value: "no", label: "They say no" },
                          ]}
                        />
                      )}
                    </Field>
                  </>
                )}
                {data.is_itself && isChat && (
                  <Field label="Role of the person">
                    {(id) => (
                      <Choose
                        id={id}
                        className="w-full"
                        value={test.role ?? "member"}
                        onChange={(role) => set({ role })}
                        options={ROLES}
                      />
                    )}
                  </Field>
                )}
                <Lines
                  label="Notes from the person"
                  hint="What they told it before, one on each line."
                  value={test.notes}
                  onChange={(notes) => set({ notes })}
                />
                {(kind === "email" || kind === "edit") && (
                  <Lines
                    label="Notes that it learned"
                    hint="From how they changed earlier drafts, one on each line."
                    value={test.learned_notes}
                    onChange={(learned_notes) => set({ learned_notes })}
                  />
                )}
                {data.is_itself && isChat && data.skills.length > 0 && (
                  <Toggles
                    label="Skills it has"
                    names={[...new Set([...data.skills, ...(test.skills ?? [])])]}
                    value={test.skills ?? []}
                    onChange={(skills) => set({ skills })}
                  />
                )}
              </CardContent>
            </Card>
            {data.is_itself && isChat && (
              <Helpers
                data={data}
                value={test.agents ?? []}
                asks={expect.asks ?? []}
                onChange={(agents, asks) => set({ agents, expect: { ...expect, asks } })}
              />
            )}
          </CollapsibleContent>
        </Collapsible>
        {!isKept && (
          <div className="sticky bottom-4 z-10 flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-card/95 px-4 py-3 shadow-md backdrop-blur">
            <span className="text-sm text-muted-foreground">
              Once it is there, changes to it save by themselves.
            </span>
            <Button disabled={busy}>Add the test</Button>
          </div>
        )}
      </Kept>
    </>
  )
}

/** A new test is added with a button. One that is there saves by itself. */
function Kept({
  data,
  body,
  name,
  children,
}: {
  data: Eval
  body: string
  name: string
  children: React.ReactNode
}) {
  const props = {
    action: "/evals/test",
    hidden: { do: "save", agent: data.agent, was: data.was },
    className: "grid min-w-0 gap-3 md:gap-4",
  }
  // Not the fields themselves, as those under "More options" are not always there.
  const fields = (
    <>
      <input type="hidden" name="name" value={name} />
      <input type="hidden" name="body" value={body} />
    </>
  )
  return data.was ? (
    <AutoForm {...props} watch={body}>
      {fields}
      {children}
    </AutoForm>
  ) : (
    <Form {...props} done="Added">
      {fields}
      {children}
    </Form>
  )
}

type Part<T> = { value: T; onChange: (value: T) => void }

function Text({
  label,
  hint,
  className,
  value,
  onChange,
  ...props
}: {
  label: string
  hint?: string
  className?: string
  value: unknown
  onChange: (value: string) => void
  required?: boolean
  placeholder?: string
}) {
  return (
    <Field label={label} hint={hint} className={className}>
      {(id) => (
        <Textarea
          id={id}
          className="max-h-[50svh] min-h-24"
          value={String(value ?? "")}
          onChange={(event) => onChange(event.target.value)}
          {...props}
        />
      )}
    </Field>
  )
}

function Line({
  label,
  hint,
  className,
  value,
  onChange,
  ...props
}: {
  label: string
  hint?: string
  className?: string
  value: unknown
  onChange: (value: string) => void
  required?: boolean
  placeholder?: string
}) {
  return (
    <Field label={label} hint={hint} className={className}>
      {(id) => (
        <Input
          id={id}
          value={String(value ?? "")}
          onChange={(event) => onChange(event.target.value)}
          autoComplete="off"
          {...props}
        />
      )}
    </Field>
  )
}

/** A list with an entry on each line. */
function Lines({
  label,
  hint,
  value,
  onChange,
  className,
}: Part<string[] | undefined> & { label: string; hint?: string; className?: string }) {
  // As typed, as a new line would go away again otherwise.
  const [text, setText] = React.useState((value ?? []).join("\n"))
  return (
    <Field label={label} hint={hint} className={className}>
      {(id) => (
        <Textarea
          id={id}
          className="min-h-20"
          value={text}
          onChange={(event) => {
            setText(event.target.value)
            onChange(
              event.target.value
                .split("\n")
                .map((line) => line.trim())
                .filter(Boolean)
            )
          }}
        />
      )}
    </Field>
  )
}

function Rows({
  label,
  placeholder,
  add,
  value,
  onChange,
}: Part<string[]> & { label: string; placeholder: string; add: string }) {
  const rows = value.length ? value : [""]
  return (
    <fieldset className="grid min-w-0 gap-2">
      <legend className="mb-2 text-sm font-medium">{label}</legend>
      {rows.map((row, index) => (
        <div key={index} className="flex items-start gap-2">
          <Textarea
            aria-label={`${label}, ${index + 1}`}
            className="min-h-9 py-1.5"
            rows={1}
            placeholder={index ? undefined : placeholder}
            value={row}
            onChange={(event) =>
              onChange(rows.map((one, at) => (at === index ? event.target.value : one)))
            }
          />
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={`Remove ${index + 1} of ${rows.length}`}
            onClick={() => onChange(rows.filter((_, at) => at !== index))}
          >
            <XIcon />
          </Button>
        </div>
      ))}
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="w-fit"
        onClick={() => onChange([...rows, ""])}
      >
        <PlusIcon />
        {add}
      </Button>
    </fieldset>
  )
}

/** Which goals of the agent this test checks. All of them, unless somebody chooses. */
function GoalChoice({
  goals,
  chosen,
  onChange,
}: {
  goals: Option[]
  chosen: string[] | undefined
  onChange: (chosen: string[] | undefined) => void
}) {
  const edited = useEdited()
  const all = goals.map((one) => one.value)
  const on = chosen ? all.filter((one) => chosen.includes(one)) : all
  return (
    <fieldset className="grid min-w-0 gap-1">
      <legend className="mb-1 text-sm font-medium">Goals</legend>
      {goals.map((one) => (
        <label key={one.value} className="flex min-h-9 items-center gap-3 text-sm">
          <Switch
            checked={on.includes(one.value)}
            onCheckedChange={(isOn) => {
              const next = all.filter((id) => (id === one.value ? isOn : on.includes(id)))
              onChange(next.length === all.length ? undefined : next)
              edited?.("now")
            }}
          />
          <span className="min-w-0 break-words">{one.label}</span>
        </label>
      ))}
    </fieldset>
  )
}

function Toggles({
  label,
  names,
  value,
  onChange,
}: Part<string[]> & { label: string; names: string[] }) {
  const edited = useEdited()
  return (
    <fieldset className="grid min-w-0 content-start gap-2">
      <legend className="mb-2 text-sm font-medium">{label}</legend>
      {names.map((name) => (
        <label key={name} className="flex items-center gap-3 text-sm">
          <Switch
            checked={value.includes(name)}
            onCheckedChange={(on) => {
              onChange(on ? [...value, name] : value.filter((one) => one !== name))
              edited?.("now")
            }}
          />
          <span className="min-w-0 break-words">{name}</span>
        </label>
      ))}
    </fieldset>
  )
}

const partOf =
  ({ value, onChange }: Part<Fields>) =>
  (name: string) => ({
    value: value[name],
    onChange: (text: string) => onChange({ ...value, [name]: text }),
  })

function Talk(props: Part<Fields>) {
  const part = partOf(props)
  return (
    <>
      <Text
        label="What the person wants"
        hint="And when they leave."
        placeholder="To send back a mug that broke on the way. Leaves once the refund is sure."
        required
        {...part("wants")}
      />
      <div className="grid gap-5 sm:grid-cols-2">
        <Text
          label="Who they are"
          hint="How they talk, and what bothers them. Without it, someone friendly with little time."
          {...part("person")}
        />
        <Text
          label="First message"
          hint="Sent word for word. Without it, they write their own."
          {...part("opening")}
        />
      </div>
    </>
  )
}

function TalkMore(props: Part<Fields>) {
  const { value, onChange } = props
  const part = partOf(props)
  return (
    <>
      <div className="grid gap-5 sm:grid-cols-3">
        <Line label="Name" placeholder="Sam Lee" {...part("name")} />
        <Line label="Timezone" placeholder="America/New_York" {...part("timezone")} />
        <Field label="Most messages">
          {(id) => (
            <Input
              id={id}
              type="number"
              min={1}
              max={30}
              placeholder="8"
              value={String(value.max_messages ?? "")}
              onChange={(event) =>
                onChange({
                  ...value,
                  max_messages: event.target.value ? Number(event.target.value) : undefined,
                })
              }
            />
          )}
        </Field>
      </div>
      <Lines
        label="What they know"
        hint="All of it, one fact on each line. They make up nothing else."
        value={value.facts as string[] | undefined}
        onChange={(facts) => onChange({ ...value, facts })}
      />
      <Text
        label="Last message"
        hint="Sent word for word, once they are done."
        {...part("closing")}
      />
    </>
  )
}

function Mail({ value, onChange }: Part<Fields>) {
  const part = (name: string) => ({
    value: value[name],
    onChange: (text: string) => onChange({ ...value, [name]: text }),
  })
  return (
    <>
      <div className="grid gap-5 sm:grid-cols-2">
        <Line
          label="From"
          placeholder="Ann Berg <ann@customer.example>"
          required
          {...part("sender")}
        />
        <Line label="To" placeholder="Sam Lee <sam@shop.example>" {...part("to")} />
        <Line label="Subject" className="sm:col-span-2" required {...part("subject")} />
      </div>
      <Text label="Text" required {...part("body")} />
      <Text label="Earlier in the conversation" {...part("earlier_in_conversation")} />
    </>
  )
}

function Pull({ value, onChange }: Part<Fields & { changes?: FileChange[] }>) {
  const part = (name: string) => ({
    value: value[name],
    onChange: (text: string) => onChange({ ...value, [name]: text }),
  })
  const files = value.changes?.length ? value.changes : [{}]
  const setFile = (index: number, changes: FileChange) =>
    onChange({
      ...value,
      changes: files.map((one, at) => (at === index ? { ...one, ...changes } : one)),
    })
  return (
    <>
      <div className="grid gap-5 sm:grid-cols-3">
        <Line label="Title" className="sm:col-span-3" required {...part("title")} />
        <Line label="Repository" placeholder="acme/shop" {...part("repository")} />
        <Line label="Author" placeholder="ann" {...part("author")} />
        <Line label="Into" placeholder="main" {...part("into_branch")} />
      </div>
      <Text label="Description" {...part("description")} />
      {files.map((file, index) => (
        <div key={index} className="grid gap-3 border-l-2 pl-4">
          <div className="flex items-end gap-3">
            <Line
              label={`File ${index + 1}`}
              className="flex-1"
              placeholder="src/prices.py"
              required
              value={file.file}
              onChange={(name) => setFile(index, { file: name })}
            />
            {files.length > 1 && (
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label={`Remove file ${index + 1}`}
                onClick={() =>
                  onChange({ ...value, changes: files.filter((_, at) => at !== index) })
                }
              >
                <XIcon />
              </Button>
            )}
          </div>
          <Text
            label="What changes in it"
            hint="As a diff, with + and - in front of the lines."
            required
            value={file.patch}
            onChange={(patch) => setFile(index, { patch })}
          />
        </div>
      ))}
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="w-fit"
        onClick={() => onChange({ ...value, changes: [...files, {}] })}
      >
        <PlusIcon />
        Add a file
      </Button>
    </>
  )
}

/** The agents that loop can hand the question to. */
function Helpers({
  data,
  value,
  asks,
  onChange,
}: {
  data: Eval
  value: Helper[]
  asks: string[]
  onChange: (agents: Helper[], asks: string[]) => void
}) {
  const put = (index: number, changes: Partial<Helper>) => {
    const was = value[index].name
    const agents = value.map((one, at) => (at === index ? { ...one, ...changes } : one))
    const name = agents[index].name
    onChange(
      agents,
      asks.map((one) => (one === was ? name : one))
    )
  }
  return (
    <Card>
      <CardHeader>
        <CardTitle>Agents that loop can ask</CardTitle>
        <CardDescription>
          To test that it hands a question to the right one. Take one of your team by its name, or
          make one up for this test.
        </CardDescription>
        <CardAction>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => onChange([...value, { name: "" }], asks)}
          >
            <PlusIcon />
            Add
          </Button>
        </CardAction>
      </CardHeader>
      {value.length > 0 && (
        <CardContent className="grid gap-6">
          {value.map((one, index) => {
            const isTeam = data.team.includes(one.name) && !one.instructions
            return (
              <div key={index} className="grid gap-4 border-l-2 pl-4 sm:grid-cols-2">
                <div className="grid content-start gap-4">
                  <Line
                    label="Name"
                    required
                    placeholder={data.team[0] ?? "handbook"}
                    hint={isTeam ? "The one of your team, as it is when the test runs." : undefined}
                    value={one.name}
                    onChange={(name) => put(index, { name })}
                  />
                  <label className="flex items-center gap-3 text-sm">
                    <Switch
                      checked={one.name !== "" && asks.includes(one.name)}
                      disabled={!one.name}
                      onCheckedChange={(on) =>
                        onChange(
                          value,
                          on ? [...asks, one.name] : asks.filter((name) => name !== one.name)
                        )
                      }
                    />
                    loop has to ask this one
                  </label>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="w-fit"
                    onClick={() =>
                      onChange(
                        value.filter((_, at) => at !== index),
                        asks.filter((name) => name !== one.name)
                      )
                    }
                  >
                    <Trash2Icon />
                    Take it out
                  </Button>
                </div>
                <div className="grid content-start gap-4">
                  <Text
                    label="Instructions"
                    hint="Only for one that is made up."
                    required={!data.team.includes(one.name)}
                    value={one.instructions}
                    onChange={(instructions) => put(index, { instructions })}
                  />
                  {one.instructions && (
                    <Lines
                      label="Its tools"
                      hint={`One on each line, of: ${data.tools.join(", ")}.`}
                      value={one.tools}
                      onChange={(tools) => put(index, { tools })}
                    />
                  )}
                </div>
              </div>
            )
          })}
        </CardContent>
      )}
    </Card>
  )
}
