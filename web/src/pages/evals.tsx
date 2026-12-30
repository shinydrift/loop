import * as React from "react"
import { FlaskConicalIcon, PlayIcon, PlusIcon, ThumbsDownIcon } from "lucide-react"

import { Choose, Field, Form } from "@/components/form"
import { Nothing, PageHead, ListCard } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { useRouter } from "@/lib/router"
import type { EvalRun, Evals } from "@/lib/types"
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

const newTest = (agent: string) => `/evals/test?${new URLSearchParams({ agent })}`

export function EvalsPage({ data, isAdmin }: { data: Evals; isAdmin: boolean }) {
  const { visit } = useRouter()
  const [filter, setFilter] = React.useState("")
  useFollow(data.runs.some((run) => run.is_going))
  if (!data.agent) {
    return (
      <>
        <PageHead title="Evals">
          Tests that show whether an agent still does its job. Whoever may change an agent can write
          tests for it.
        </PageHead>
        <Card className="py-0">
          <Nothing icon={FlaskConicalIcon} title="You have no agent to test">
            If loop gives you a bad answer, mark it in its conversation. An admin sees that and can
            make a test of it.
          </Nothing>
        </Card>
        <Bad data={data} />
      </>
    )
  }
  const words = filter.trim().toLowerCase()
  const shown = data.tests.filter((one) => `${one.name} ${one.kind}`.toLowerCase().includes(words))
  return (
    <>
      <PageHead
        title="Evals"
        actions={
          <>
            {data.agents.length > 1 && (
              <Choose
                aria-label="Agent"
                value={data.agent}
                onChange={(agent) => visit(`/evals?${new URLSearchParams({ agent })}`)}
                options={data.agents.map((name) => ({ value: name, label: name }))}
                className="max-md:flex-1"
              />
            )}
            <Button asChild className="max-md:flex-1">
              <a href={newTest(data.agent)}>
                <PlusIcon />
                New test
              </a>
            </Button>
          </>
        }
      >
        Tests that show whether {data.agent} still does its job. They run apart from everything
        else: no message, change or note leaves the test.
      </PageHead>
      <div className="grid items-start gap-3 md:gap-4 lg:grid-cols-[minmax(0,1fr)_18rem] xl:grid-cols-[minmax(0,1fr)_20rem]">
        <div className="grid min-w-0 gap-3 md:gap-4">
          <Card className="gap-4 overflow-hidden pt-5 pb-0">
            <CardHeader className="flex flex-wrap items-center justify-between gap-3">
              <CardTitle>{count(data.tests.length, "test")}</CardTitle>
              {data.tests.length > 5 && (
                <Input
                  aria-label="Find a test"
                  placeholder="Find a test"
                  value={filter}
                  onChange={(event) => setFilter(event.target.value)}
                  className="w-full sm:w-56"
                />
              )}
            </CardHeader>
            <CardContent className="border-t px-0">
              {shown.length ? (
                <ul className="divide-y">
                  {shown.map((one) => (
                    <TestRow key={one.name} one={one} agent={data.agent} isOn={data.is_on} />
                  ))}
                </ul>
              ) : data.tests.length ? (
                <Nothing icon={FlaskConicalIcon} title="No test has this in its name" />
              ) : (
                <Nothing icon={FlaskConicalIcon} title="No tests yet">
                  Write one for something that {data.agent} has to get right each time.
                </Nothing>
              )}
            </CardContent>
          </Card>
          {data.runs.length > 0 && <Runs runs={data.runs} />}
          {data.removed.length > 0 && <Removed data={data} />}
        </div>
        <div className="grid min-w-0 gap-3 md:gap-4">
          {data.tests.length > 0 && data.cast && (
            <RunCard data={data} isAdmin={isAdmin} names={shown.map((one) => one.name)} />
          )}
          {data.agreement.length > 0 && (
            <Card className="gap-4">
              <CardHeader>
                <CardTitle>Can you trust the judge?</CardTitle>
                <CardDescription>How often people agreed with what it said.</CardDescription>
              </CardHeader>
              <CardContent className="grid gap-3 text-sm">
                {data.agreement.map((one) => (
                  <div key={one.judge} className="flex items-baseline justify-between gap-3">
                    <span className="min-w-0 font-mono text-xs break-all">{one.judge}</span>
                    <span className="whitespace-nowrap tabular-nums">
                      {one.agreed} of {one.rated}
                    </span>
                  </div>
                ))}
              </CardContent>
            </Card>
          )}
        </div>
      </div>
      <Bad data={data} />
    </>
  )
}

function TestRow({
  one,
  agent,
  isOn,
}: {
  one: Evals["tests"][number]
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
        <p className="line-clamp-2 break-words text-muted-foreground">{one.why}</p>
        <p className="mt-1 text-xs text-muted-foreground">
          {one.kind}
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

function RunCard({ data, isAdmin, names }: { data: Evals; isAdmin: boolean; names: string[] }) {
  const { busy } = useRouter()
  const cast = data.cast!
  const [chosen, setChosen] = React.useState(cast)
  const models = data.models.map((model) => ({ value: model, label: model }))
  if (!data.is_on) {
    return (
      <Card className="gap-4">
        <CardHeader>
          <CardTitle>Run them</CardTitle>
          <CardDescription>
            Running tests here is turned off on this server, with LOOP_MAX_EVAL_USD.
          </CardDescription>
        </CardHeader>
      </Card>
    )
  }
  return (
    <Card className="gap-4">
      <CardHeader>
        <CardTitle>Run them</CardTitle>
        <CardDescription>
          Each answer calls the model. You have {data.left} left for tests today.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <Form action="/evals/run" hidden={{ agent: data.agent }} className="grid gap-4">
          {names.map((name) => (
            <input key={name} type="hidden" name="test" value={name} />
          ))}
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
                  {cast.model}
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
          <Button disabled={busy || !names.length}>
            <PlayIcon />
            {names.length === data.tests.length
              ? `Run ${names.length === 1 ? "it" : `all ${names.length}`}`
              : `Run these ${names.length}`}
          </Button>
        </Form>
      </CardContent>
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

function Removed({ data }: { data: Evals }) {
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
                <Button asChild size="sm" variant="outline">
                  <a href={`/evals/test?${new URLSearchParams({ bad: one.id })}`}>Make a test</a>
                </Button>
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
