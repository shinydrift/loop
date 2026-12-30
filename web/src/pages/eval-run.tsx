import type * as React from "react"
import {
  ChevronRightIcon,
  FlaskConicalIcon,
  RotateCwIcon,
  SquareIcon,
  ThumbsDownIcon,
  ThumbsUpIcon,
} from "lucide-react"

import { AgentIcon } from "@/components/agent"
import { Form } from "@/components/form"
import { Markdown } from "@/components/markdown"
import { Nothing, PageHead, Problem, Stat } from "@/components/parts"
import { WhatHappened } from "@/components/steps"
import { AnsweredBy, Turn } from "@/components/turns"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useRouter } from "@/lib/router"
import type { EvalResult, EvalRunPage as Data } from "@/lib/types"
import { cn } from "@/lib/utils"
import { STATUS, useFollow } from "@/pages/evals"

const OUTCOMES = {
  passed: { text: "Passed", variant: "success" },
  failed: { text: "Failed", variant: "destructive" },
  void: { text: "Did not count", variant: "secondary" },
} as const

type Test = Data["tests"][number]

/** Passed only if it did each time, and nothing if it never said something about the agent. */
function verdict(test: Test, side: EvalResult["side"]) {
  const counted = test.results.filter((one) => one.side === side && one.outcome !== "void")
  return counted.length ? counted.every((one) => one.outcome === "passed") : null
}

/** What is different from the agent as it is, or from the run before. */
function difference(test: Test, compares: boolean) {
  const now = verdict(test, compares ? "changed" : "now")
  const before = compares ? verdict(test, "now") : (test.results[0]?.was ?? null)
  if (now === null || before === null || now === before) return null
  return now ? "better" : "worse"
}

export function EvalRunPage({ data }: { data: Data }) {
  const { busy } = useRouter()
  const { run } = data
  useFollow(run.is_going)
  const { text, variant } = STATUS[run.status]
  const worse = data.tests.filter((one) => difference(one, run.compares) === "worse").length
  const better = data.tests.filter((one) => difference(one, run.compares) === "better").length
  // What got worse is what they came to see.
  const order = { worse: 0, better: 1, same: 2 }
  const tests = [...data.tests].sort(
    (a, b) =>
      order[difference(a, run.compares) ?? "same"] - order[difference(b, run.compares) ?? "same"]
  )
  const again = data.tests.filter((one) => one.is_there)
  return (
    <>
      <PageHead
        icon={<AgentIcon name={data.agent} size="lg" />}
        title={
          data.earlier
            ? `${data.agent}, now and as version ${data.earlier}`
            : run.compares
              ? `A change to ${data.agent}`
              : `Tests of ${data.agent}`
        }
        above={{
          title: `Tests of ${data.agent}`,
          path: `/evals?${new URLSearchParams({ agent: data.agent })}`,
        }}
        actions={
          <>
            {run.is_going ? (
              <Form
                action={`/evals/runs/${run.id}`}
                hidden={{ do: "stop" }}
                done="It ends in a moment"
              >
                <Button variant="outline" size="sm" disabled={busy || run.stopping}>
                  <SquareIcon />
                  {run.stopping ? "Stopping" : "Stop"}
                </Button>
              </Form>
            ) : (
              !run.compares &&
              again.length > 0 && (
                <Form action="/evals/run" hidden={{ agent: data.agent }}>
                  {again.map((one) => (
                    <input key={one.name} type="hidden" name="test" value={one.name} />
                  ))}
                  <Button variant="outline" size="sm" disabled={busy}>
                    <RotateCwIcon />
                    Run again
                  </Button>
                </Form>
              )
            )}
          </>
        }
        below={
          run.compares &&
          data.save.length > 0 && (
            <>
              <span className="min-w-0 flex-1 basis-64 text-sm text-muted-foreground">
                {data.agent} stays as it is unless you choose otherwise.
              </span>
              {/* You see what it changes once more before it is saved. */}
              <Form action={`/agents/${data.agent}`}>
                {data.save.map(([name, value], index) => (
                  <input key={index} type="hidden" name={name} value={value} />
                ))}
                <Button size="sm" disabled={busy}>
                  {data.earlier ? `Go back to version ${data.earlier}` : "Save this change"}
                </Button>
              </Form>
            </>
          )
        }
      >
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          <Badge variant={variant}>{text}</Badge>
          <span>{run.at}</span>
          {run.asked_by && <span>by {run.asked_by}</span>}
          <span>
            {run.model}, judged by {run.judge}
          </span>
        </span>
      </PageHead>
      {run.problem && <Problem>{run.problem}</Problem>}
      <div className="grid grid-cols-2 gap-3 md:gap-4 lg:grid-cols-4">
        <Stat
          title={run.compares ? "As it is" : "Passed"}
          value={`${run.passed} of ${run.cases}`}
          about={
            run.is_going
              ? `${run.results} of ${run.planned} results so far`
              : run.void
                ? `${run.void} did not count`
                : "tests passed"
          }
        />
        {run.compares && (
          <Stat
            title={data.earlier ? `Version ${data.earlier}` : "With the change"}
            value={`${run.changed_passed} of ${run.changed_cases}`}
            about="tests passed"
          />
        )}
        <Stat
          title="Worse"
          value={String(worse)}
          about={
            better
              ? `${better} better than before`
              : run.compares
                ? data.earlier
                  ? `tests fail only as version ${data.earlier}`
                  : "tests fail only with the change"
                : "tests passed the time before"
          }
          tone={worse ? "bad" : undefined}
        />
        <Stat title="Cost" value={run.cost} about="for all models" />
        {!run.compares && (
          <Stat
            title="The judge"
            value={data.rated ? `${data.agreed} of ${data.rated}` : "Not rated"}
            about={
              run.judges_itself
                ? "The same model as the agent, so rather kind"
                : data.rated
                  ? "of its verdicts people agreed with"
                  : "Say below whether you agree with it"
            }
          />
        )}
      </div>
      <Card className="gap-0 overflow-hidden py-0">
        {tests.length ? (
          <ul className="divide-y">
            {tests.map((one) => (
              <TestResults key={one.name} test={one} data={data} />
            ))}
          </ul>
        ) : (
          <Nothing
            icon={FlaskConicalIcon}
            title={run.is_going ? "The first result comes soon" : "No results"}
          />
        )}
      </Card>
    </>
  )
}

function TestResults({ test, data }: { test: Test; data: Data }) {
  const { compares } = data.run
  const change = difference(test, compares)
  const link = `/evals/test?${new URLSearchParams({ agent: data.agent, name: test.name })}`
  return (
    <li className="grid gap-4 px-6 py-4 text-sm">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {test.is_there ? (
          <a href={link} className="font-medium break-words underline-offset-4 hover:underline">
            {test.name}
          </a>
        ) : (
          <span className="font-medium break-words">{test.name}</span>
        )}
        {change && (
          <Badge variant={change === "worse" ? "destructive" : "success"}>
            {change === "worse" ? "Worse" : "Better"}
            {data.earlier
              ? ` as version ${data.earlier}`
              : compares
                ? " with the change"
                : " than the time before"}
          </Badge>
        )}
      </div>
      <div className={cn("grid min-w-0 gap-x-8 gap-y-5", compares && "lg:grid-cols-2")}>
        {test.results.map((one) => (
          <Result
            key={one.place}
            one={one}
            data={data}
            isOpen={one.outcome === "failed" || data.tests.length === 1}
          />
        ))}
      </div>
    </li>
  )
}

function Result({ one, data, isOpen }: { one: EvalResult; data: Data; isOpen: boolean }) {
  const { text, variant } = OUTCOMES[one.outcome]
  const { compares } = data.run
  // Without the goals that the conversation never came to.
  const counted = one.verdicts.filter((verdict) => verdict.met !== null).length
  const hasMore = one.verdicts.length > 0 || one.turns.length > 0
  return (
    <div className="grid min-w-0 content-start gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={variant}>{text}</Badge>
        <span className="text-xs text-muted-foreground">
          {compares &&
            (one.side === "now"
              ? "As it is"
              : data.earlier
                ? `Version ${data.earlier}`
                : "With the change")}
          {compares && counted > 0 && ", "}
          {counted > 0 && `${one.met} of ${counted} goals met`}
        </span>
      </div>
      {one.problems.length > 0 && (
        <ul className="list-disc space-y-1 pl-5 break-words">
          {one.problems.map((problem, index) => (
            <li key={index}>
              <Markdown text={problem} />
            </li>
          ))}
        </ul>
      )}
      {hasMore && (
        <Collapsible defaultOpen={isOpen}>
          <CollapsibleTrigger className="group flex items-center gap-1 text-xs font-medium underline-offset-4 hover:underline max-md:py-2">
            <ChevronRightIcon className="size-3.5 transition-transform group-data-[state=open]:rotate-90" />
            Details
          </CollapsibleTrigger>
          <CollapsibleContent className="pt-3">
            <Tabs defaultValue="said" className="gap-5">
              <TabsList className="max-sm:w-full">
                <TabsTrigger value="said">Conversation</TabsTrigger>
                <TabsTrigger value="goals">Goals</TabsTrigger>
              </TabsList>
              <TabsContent value="said" className="grid gap-10">
                {one.turns.length ? (
                  one.turns.map((turn, index) => (
                    <Turn
                      key={index}
                      who="Test"
                      asked={{ text: turn.said, isText: turn.is_text }}
                      answer={{ text: turn.answer }}
                    >
                      <WhatHappened
                        steps={turn.steps}
                        end={<AnsweredBy agent={data.agent} />}
                        note={turn.steps.length ? undefined : "The steps were not kept."}
                      />
                    </Turn>
                  ))
                ) : (
                  <None>Nothing was said.</None>
                )}
              </TabsContent>
              <TabsContent value="goals" className="grid max-w-3xl gap-4">
                {one.verdicts.length ? (
                  one.verdicts.map((verdict, goal) => (
                    <Verdict
                      key={goal}
                      verdict={verdict}
                      goal={goal}
                      place={one.place}
                      run={data.run.id}
                    />
                  ))
                ) : (
                  <None>
                    The judge was not asked. Either this test checks no goals, or something else was
                    wrong before.
                  </None>
                )}
              </TabsContent>
            </Tabs>
          </CollapsibleContent>
        </Collapsible>
      )}
    </div>
  )
}

function None({ children }: { children: React.ReactNode }) {
  return <p className="text-muted-foreground">{children}</p>
}

function Verdict({
  verdict,
  goal,
  place,
  run,
}: {
  verdict: EvalResult["verdicts"][number]
  goal: number
  place: number
  run: string
}) {
  const { busy } = useRouter()
  return (
    <div className="flex items-start gap-3">
      <Badge
        className="w-24"
        variant={verdict.met ? "success" : verdict.met === null ? "secondary" : "destructive"}
      >
        {verdict.met ? "Met" : verdict.met === null ? "Never came up" : "Not met"}
      </Badge>
      <div className="min-w-0 flex-1 break-words">
        <Markdown text={verdict.goal} />
        {verdict.is_own && <p className="text-xs text-muted-foreground">Only in this test</p>}
        {verdict.reason && (
          <Markdown className="text-xs text-muted-foreground" text={verdict.reason} />
        )}
      </div>
      <Form
        action={`/evals/runs/${run}`}
        hidden={{ place: String(place), goal: String(goal) }}
        className="flex shrink-0"
      >
        {(
          [
            ["agree", "The judge is right", ThumbsUpIcon, true],
            ["disagree", "The judge is wrong", ThumbsDownIcon, false],
          ] as const
        ).map(([value, label, Icon, agrees]) => (
          <Button
            key={value}
            name="do"
            value={value}
            size="icon"
            variant={verdict.agrees === agrees ? "secondary" : "ghost"}
            aria-pressed={verdict.agrees === agrees}
            aria-label={`${label}: ${verdict.goal}`}
            title={label}
            disabled={busy}
          >
            <Icon />
          </Button>
        ))}
      </Form>
    </div>
  )
}
