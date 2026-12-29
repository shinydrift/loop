import { ChevronRightIcon, FlaskConicalIcon } from "lucide-react"

import { ListCard, PageHead, Said, Stat } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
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
import type { Evals } from "@/lib/types"

const OUTCOMES = {
  passed: { text: "Passed", variant: "success" },
  failed: { text: "Failed", variant: "destructive" },
  void: { text: "Did not count", variant: "secondary" },
} as const

const numbers = "text-right whitespace-nowrap tabular-nums"

export function EvalsPage({ data }: { data: Evals }) {
  const chosen = data.runs.find((run) => run.id === data.chosen)
  return (
    <>
      <PageHead title="Evals">
        Practice cases with a known good result, run against the real agents. They cover loop
        itself, and an example of an agent for email and for pull requests, not the agents of your
        team.
      </PageHead>
      {chosen ? (
        <>
          <section className="grid gap-3">
            <div className="grid grid-cols-2 gap-3 md:gap-4 lg:grid-cols-4">
              {data.standings.map((one) => (
                <Stat
                  key={one.agent}
                  title={one.agent}
                  value={`${one.passed} of ${one.cases}`}
                  about={one.failing.length ? `Failing: ${one.failing.join(", ")}` : "Cases passed"}
                />
              ))}
            </div>
            <p className="px-2 text-xs text-muted-foreground">
              Each case counts as it did the last time it was run.
            </p>
          </section>
          <ListCard title="Runs" about="Choose one to see its cases below.">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>When</TableHead>
                  <TableHead className="max-md:hidden">Model</TableHead>
                  <TableHead className="max-md:hidden">Checked by</TableHead>
                  <TableHead className={numbers}>Passed</TableHead>
                  <TableHead className={numbers}>Cost</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.runs.map((run) => (
                  <TableRow
                    key={run.id}
                    data-state={run.id === data.chosen ? "selected" : undefined}
                    className="relative"
                  >
                    <TableCell>
                      <a
                        href={`/evals?run=${run.id}`}
                        data-stay
                        aria-current={run.id === data.chosen || undefined}
                        className="font-medium whitespace-nowrap underline-offset-4 after:absolute after:inset-0 hover:underline"
                      >
                        {run.at}
                      </a>
                      <div className="font-mono text-xs break-all text-muted-foreground md:hidden">
                        {run.model}
                      </div>
                    </TableCell>
                    <TableCell className="font-mono text-xs max-md:hidden">{run.model}</TableCell>
                    <TableCell className="font-mono text-xs max-md:hidden">{run.judge}</TableCell>
                    <TableCell className={numbers}>
                      {run.passed} of {run.cases}
                      {run.void > 0 && (
                        <div className="text-xs text-muted-foreground">
                          {run.void} did not count
                        </div>
                      )}
                    </TableCell>
                    <TableCell className={numbers}>{run.cost}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </ListCard>
          <ListCard title={`Cases of the run from ${chosen.at}`}>
            <ul className="divide-y">
              {data.results.map((one) => (
                <Result key={one.name} one={one} />
              ))}
            </ul>
          </ListCard>
        </>
      ) : (
        <Card>
          <CardContent className="grid gap-3 text-sm">
            <div className="flex items-center gap-3">
              <div className="flex size-10 items-center justify-center rounded-lg bg-muted">
                <FlaskConicalIcon className="size-5" />
              </div>
              <h2 className="text-base font-medium">No results yet</h2>
            </div>
            <p className="text-muted-foreground">
              Results are kept from now on. Earlier ones were only printed. To run the cases, use
              this on the server. It calls your model provider and costs money, up to $2 unless you
              say otherwise:
            </p>
            <code className="overflow-x-auto border-l-2 py-1 pl-4 font-mono text-xs">
              docker compose run --rm worker loop-server eval
            </code>
          </CardContent>
        </Card>
      )}
      {data.cases.length > 0 && (
        <Collapsible className="text-sm">
          <CollapsibleTrigger className="group flex items-center gap-1 text-muted-foreground hover:text-foreground max-md:py-3">
            <ChevronRightIcon className="size-4 transition-transform group-data-[state=open]:rotate-90" />
            All {data.cases.length} cases on this server
          </CollapsibleTrigger>
          <CollapsibleContent className="pt-3">
            <ul className="flex flex-wrap gap-2">
              {data.cases.map((name) => (
                <li key={name} className="min-w-0">
                  <Badge variant="outline" className="font-mono font-normal">
                    {name}
                  </Badge>
                </li>
              ))}
            </ul>
          </CollapsibleContent>
        </Collapsible>
      )}
    </>
  )
}

function Result({ one }: { one: Evals["results"][number] }) {
  const { text, variant } = OUTCOMES[one.outcome]
  return (
    <li className="grid gap-2 px-6 py-4 text-sm">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="font-medium break-words">{one.name}</div>
          <div className="text-xs text-muted-foreground">
            {one.agent}
            {one.verdicts.length > 0 && `, ${one.met} of ${one.verdicts.length} goals met`}
          </div>
        </div>
        <Badge variant={variant}>{text}</Badge>
      </div>
      {one.problems.length > 0 && (
        <ul className="list-disc space-y-1 pl-5 break-words">
          {one.problems.map((problem, index) => (
            <li key={index}>{problem}</li>
          ))}
        </ul>
      )}
      {(one.verdicts.length > 0 || one.answer) && (
        <Collapsible>
          <CollapsibleTrigger className="group flex items-center gap-1 text-xs font-medium underline-offset-4 hover:underline max-md:py-2">
            <ChevronRightIcon className="size-3.5 transition-transform group-data-[state=open]:rotate-90" />
            Details
          </CollapsibleTrigger>
          <CollapsibleContent className="grid gap-3 pt-3">
            {one.verdicts.map((verdict, index) => (
              <div key={index} className="flex items-start gap-3">
                <Badge
                  className="w-24"
                  variant={
                    verdict.met ? "success" : verdict.met === null ? "secondary" : "destructive"
                  }
                >
                  {verdict.met ? "Met" : verdict.met === null ? "Never came up" : "Not met"}
                </Badge>
                <div className="min-w-0 flex-1 break-words">
                  {verdict.goal}
                  {verdict.reason && (
                    <div className="text-xs text-muted-foreground">{verdict.reason}</div>
                  )}
                </div>
              </div>
            ))}
            {one.answer && (
              <Said className="max-h-80 overflow-auto border-l-2 pl-4">{one.answer}</Said>
            )}
          </CollapsibleContent>
        </Collapsible>
      )}
    </li>
  )
}
