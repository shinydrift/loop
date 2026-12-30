import * as React from "react"
import {
  ChevronRightIcon,
  FlaskConicalIcon,
  PlayIcon,
  PlusIcon,
  ThumbsDownIcon,
} from "lucide-react"

import { AgentIcon, AgentName } from "@/components/agent"
import { Choose, Field, Form } from "@/components/form"
import { ListCard, Nothing, PageHead, useFound } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { useRouter } from "@/lib/router"
import type { AgentEvals, EvalRun, Evals, TestSummary } from "@/lib/types"
import { count } from "@/lib/utils"

const numbers = "text-right whitespace-nowrap tabular-nums"

export const STATUS = {
  waiting: { text: "Waiting for its turn", variant: "secondary" },
  running: { text: "Running", variant: "info" },
  done: { text: "Done", variant: "success" },
  stopped: { text: "Stopped", variant: "secondary" },
  failed: { text: "Did not finish", variant: "destructive" },
} as const

/** Asks again for the page while something on it goes on. */
export function useFollow(isGoing: boolean) {
  const { refresh } = useRouter()
  React.useEffect(() => {
    if (!isGoing) return
    const timer = setInterval(refresh, 3000)
    return () => clearInterval(timer)
  }, [isGoing, refresh])
}

export const testsOf = (agent: string) => `/evals?${new URLSearchParams({ agent })}`
export const newTest = (agent: string) => `/evals/test?${new URLSearchParams({ agent })}`

/** Runs all tests of an agent, with the models that the server chooses. */
export function RunTests({
  agent,
  one,
  isOn,
}: {
  agent: string
  one: Pick<TestSummary, "tests" | "is_going" | "run">
  isOn: boolean
}) {
  const { busy } = useRouter()
  if (!isOn || !one.tests) return null
  return (
    <Form action="/evals/run" hidden={{ agent }} className="relative z-10">
      <Button size="sm" disabled={busy || one.is_going}>
        <PlayIcon />
        {one.is_going ? "Running" : "Run tests"}
      </Button>
    </Form>
  )
}

const OFF = "Running tests is turned off on this server, with LOOP_MAX_EVAL_USD."

export function EvalsPage({ data }: { data: Evals }) {
  useFollow(data.agents.some((one) => one.is_going))
  return (
    <>
      <PageHead title="Evals">
        Tests show whether an agent still does its job. They run apart from everything else: no
        message, change or note leaves a test.{" "}
        {data.agents.length > 0 &&
          (data.is_on ? `You have ${data.left} left for tests today.` : OFF)}
      </PageHead>
      <Card className="gap-0 overflow-hidden py-0">
        {data.agents.length ? (
          <ul className="divide-y">
            {data.agents.map((one) => (
              <AgentRow key={one.name} one={one} isOn={data.is_on} />
            ))}
          </ul>
        ) : (
          <Nothing icon={FlaskConicalIcon} title="You have no agent to test">
            If loop gives you a bad answer, mark it in its conversation. An admin sees that and can
            make a test of it.
          </Nothing>
        )}
      </Card>
      <Bad data={data} />
    </>
  )
}

function AgentRow({ one, isOn }: { one: Evals["agents"][number]; isOn: boolean }) {
  const ran = one.passed + one.failed.length
  return (
    <li className="relative flex flex-wrap items-center gap-x-4 gap-y-2 px-6 py-3 text-sm">
      <div className="min-w-0 flex-1 basis-56">
        <a
          href={testsOf(one.name)}
          className="font-medium underline-offset-4 after:absolute after:inset-0 hover:underline"
        >
          <AgentName name={one.name} />
        </a>
        <p className="mt-0.5 text-xs break-words text-muted-foreground">
          {one.tests ? count(one.tests, "test") : "No tests yet"}
          {one.ran_at && `, last run ${one.ran_at}`}
          {one.failed.length > 0 &&
            `. Failed: ${one.failed.slice(0, 3).join(", ")}${one.failed.length > 3 ? ` and ${one.failed.length - 3} more` : ""}`}
        </p>
      </div>
      {ran > 0 && (
        <Badge variant={one.failed.length ? "destructive" : "success"}>
          {one.passed} of {ran} passed
        </Badge>
      )}
      <RunTests agent={one.name} one={one} isOn={isOn} />
    </li>
  )
}

export function AgentEvalsPage({ data, isAdmin }: { data: AgentEvals; isAdmin: boolean }) {
  const isGoing = data.runs.some((run) => run.is_going)
  useFollow(isGoing)
  const { shown, search, pager } = useFound(data.tests, (one) => `${one.name} ${one.about}`, 20)
  return (
    <>
      <PageHead
        title={`Tests of ${data.agent}`}
        icon={<AgentIcon name={data.agent} size="lg" />}
        above={{ title: "Evals", path: "/evals" }}
        actions={
          <>
            <Button asChild variant="outline" size="sm">
              <a href={newTest(data.agent)}>
                <PlusIcon />
                New test
              </a>
            </Button>
            <RunTests
              agent={data.agent}
              one={{ tests: data.tests.length, is_going: isGoing, run: "" }}
              isOn={data.is_on}
            />
          </>
        }
      >
        {data.goals ? (
          <>
            They check the{" "}
            <a
              href={data.is_itself ? "/goals" : `/agents/${data.agent}?tab=goals`}
              className="text-foreground underline underline-offset-4 hover:no-underline"
            >
              {count(data.goals, "goal")}
            </a>{" "}
            of {data.agent}, and what each test asks besides.
          </>
        ) : (
          <>
            {data.agent} has no{" "}
            <a
              href={data.is_itself ? "/goals" : `/agents/${data.agent}?tab=goals`}
              className="text-foreground underline underline-offset-4 hover:no-underline"
            >
              goals
            </a>{" "}
            yet, so each test has to say what it checks.
          </>
        )}{" "}
        {data.is_on ? `You have ${data.left} left for tests today.` : OFF}
      </PageHead>
      <Card className="gap-0 overflow-hidden py-0">
        {data.tests.length > 5 && <div className="border-b px-6 py-4">{search("Find a test")}</div>}
        {shown.length ? (
          <ul className="divide-y">
            {shown.map((one) => (
              <TestRow key={one.name} one={one} agent={data.agent} isOn={data.is_on} />
            ))}
          </ul>
        ) : data.tests.length ? (
          <p className="px-6 py-8 text-center text-sm text-muted-foreground">Nothing found</p>
        ) : (
          <Nothing icon={FlaskConicalIcon} title="No tests yet">
            Write a message for something that {data.agent} has to get right each time.
          </Nothing>
        )}
        {pager}
      </Card>
      {data.runs.length > 0 && <Runs runs={data.runs} />}
      {data.tests.length > 0 && data.is_on && <Models data={data} isAdmin={isAdmin} />}
      {data.removed.length > 0 && <Removed data={data} />}
    </>
  )
}

function TestRow({
  one,
  agent,
  isOn,
}: {
  one: AgentEvals["tests"][number]
  agent: string
  isOn: boolean
}) {
  const { busy } = useRouter()
  return (
    <li className="relative flex items-start gap-3 px-6 py-3 text-sm">
      <div className="min-w-0 flex-1">
        <a
          href={`${newTest(agent)}&${new URLSearchParams({ name: one.name })}`}
          className="font-medium break-words underline-offset-4 after:absolute after:inset-0 hover:underline"
        >
          {one.name}
        </a>
        <p className="line-clamp-2 break-words text-muted-foreground">{one.about}</p>
        <p className="mt-1 text-xs text-muted-foreground">
          {one.is_conversation ? "Conversation" : "One-shot"}
          {one.at && `, last run ${one.at}`}
          {one.changed_by && `, by ${one.changed_by}`}
        </p>
      </div>
      {one.passed === null ? (
        <Badge variant="outline" className="mt-1.5 font-normal text-muted-foreground max-sm:hidden">
          Not run yet
        </Badge>
      ) : (
        <Badge variant={one.passed ? "success" : "destructive"} className="mt-1.5">
          {one.passed ? "Passed" : "Failed"}
        </Badge>
      )}
      {isOn && (
        <Form action="/evals/run" hidden={{ agent, test: one.name }} className="relative z-10">
          <Button
            variant="ghost"
            size="icon"
            disabled={busy}
            aria-label={`Run ${one.name}`}
            title="Run it"
          >
            <PlayIcon />
          </Button>
        </Form>
      )}
    </li>
  )
}

/** For those who want others than the server chooses, and to see whether the judge can be trusted. */
function Models({ data, isAdmin }: { data: AgentEvals; isAdmin: boolean }) {
  const { busy } = useRouter()
  const [chosen, setChosen] = React.useState(data.cast)
  const models = data.models.map((model) => ({ value: model, label: model }))
  return (
    <Card className="gap-0 py-0">
      <Collapsible>
        <CollapsibleTrigger className="group flex w-full items-center gap-2 px-6 py-4 text-left text-sm font-medium">
          <ChevronRightIcon className="size-4 transition-transform group-data-[state=open]:rotate-90" />
          Run with other models
        </CollapsibleTrigger>
        <CollapsibleContent>
          <CardContent className="border-t py-5">
            <Form action="/evals/run" hidden={{ agent: data.agent }} className="grid gap-5">
              <div className="grid gap-5 md:grid-cols-3">
                <Field label="Model of the agent">
                  {(id) =>
                    isAdmin ? (
                      <Choose
                        id={id}
                        name="model"
                        className="w-full"
                        value={chosen.model}
                        onChange={(model) => setChosen({ ...chosen, model })}
                        options={models}
                      />
                    ) : (
                      <span id={id} className="font-mono text-xs break-all">
                        {data.cast.model}
                      </span>
                    )
                  }
                </Field>
                <Field
                  label="Judge"
                  hint={
                    chosen.judge === chosen.model
                      ? "The same model as the agent, which is too kind to its own mistakes."
                      : "It decides whether an answer is right."
                  }
                >
                  {(id) => (
                    <Choose
                      id={id}
                      name="judge"
                      className="w-full"
                      value={chosen.judge}
                      onChange={(judge) => setChosen({ ...chosen, judge })}
                      options={models}
                    />
                  )}
                </Field>
                <Field label="Everyone else" hint="It plays the people and the connected systems.">
                  {(id) => (
                    <Choose
                      id={id}
                      name="person"
                      className="w-full"
                      value={chosen.person}
                      options={models}
                    />
                  )}
                </Field>
              </div>
              {data.agreement.map((one) => (
                <p key={one.judge} className="text-sm text-muted-foreground">
                  People agreed with {one.agreed} of {one.rated} verdicts of{" "}
                  <span className="font-mono text-xs break-all">{one.judge}</span> as the judge.
                </p>
              ))}
              <Button variant="outline" className="w-fit" disabled={busy}>
                <PlayIcon />
                Run with these
              </Button>
            </Form>
          </CardContent>
        </CollapsibleContent>
      </Collapsible>
    </Card>
  )
}

function Runs({ runs }: { runs: EvalRun[] }) {
  return (
    <ListCard title="Runs">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>When</TableHead>
            <TableHead className="max-md:hidden">Model</TableHead>
            <TableHead className="max-md:hidden">Judge</TableHead>
            <TableHead className={numbers}>Passed</TableHead>
            <TableHead className={numbers}>Cost</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {runs.map((run) => (
            <TableRow key={run.id} className="relative">
              <TableCell>
                <a
                  href={`/evals/runs/${run.id}`}
                  className="font-medium whitespace-nowrap underline-offset-4 after:absolute after:inset-0 hover:underline"
                >
                  {run.at}
                </a>
                <div className="text-xs text-muted-foreground">
                  {run.status !== "done"
                    ? STATUS[run.status].text
                    : run.compares
                      ? "Compared with another version"
                      : ""}
                </div>
              </TableCell>
              <TableCell className="font-mono text-xs max-md:hidden">{run.model}</TableCell>
              <TableCell className="font-mono text-xs max-md:hidden">{run.judge}</TableCell>
              <TableCell className={numbers}>
                {run.passed} of {run.cases}
                {run.compares && (
                  <div className="text-xs text-muted-foreground">
                    {run.changed_passed} of {run.changed_cases} for the other
                  </div>
                )}
                {run.void > 0 && (
                  <div className="text-xs text-muted-foreground">{run.void} did not count</div>
                )}
              </TableCell>
              <TableCell className={numbers}>{run.cost}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </ListCard>
  )
}

function Removed({ data }: { data: AgentEvals }) {
  const { busy } = useRouter()
  return (
    <ListCard title="Removed" about="These come with loop. You can have them back.">
      <ul className="divide-y">
        {data.removed.map((name) => (
          <li key={name} className="flex items-center gap-3 px-6 py-3 text-sm">
            <span className="min-w-0 flex-1 break-words">{name}</span>
            <Form
              action="/evals/test"
              hidden={{ agent: data.agent, was: name, do: "restore" }}
              done="It is back"
            >
              <Button variant="outline" size="sm" disabled={busy} aria-label={`Bring back ${name}`}>
                Bring it back
              </Button>
            </Form>
          </li>
        ))}
      </ul>
    </ListCard>
  )
}

/** Answers that people were not happy with, for somebody to make tests of. */
function Bad({ data }: { data: Evals }) {
  const { busy } = useRouter()
  if (!data.bad.length) return null
  return (
    <ListCard title="Bad answers" about="People marked these in a conversation.">
      <ul className="divide-y">
        {data.bad.map((one) => (
          <li key={one.id} className="flex flex-wrap items-start gap-x-6 gap-y-3 px-6 py-4 text-sm">
            <ThumbsDownIcon className="mt-0.5 size-4 text-muted-foreground max-sm:hidden" />
            <div className="min-w-0 flex-1 basis-64 space-y-1">
              <p className="break-words">{one.note}</p>
              <p className="text-xs break-words text-muted-foreground">
                {one.agent}, marked by {one.by}, {one.at}.{" "}
                <a href={one.link} className="font-medium text-foreground hover:underline">
                  See the conversation
                </a>
              </p>
            </div>
            <div className="flex gap-2">
              {one.can_test && (
                <Form
                  action="/evals/bad"
                  hidden={{ do: "test", id: one.id }}
                  done="Test added. Take out what is private."
                >
                  <Button size="sm" variant="outline" disabled={busy}>
                    Make a test
                  </Button>
                </Form>
              )}
              <Form
                action="/evals/bad"
                hidden={{ do: "settle", id: one.id }}
                done="Taken off the list"
              >
                <Button size="sm" variant="ghost" disabled={busy}>
                  Dismiss
                </Button>
              </Form>
            </div>
          </li>
        ))}
      </ul>
    </ListCard>
  )
}
