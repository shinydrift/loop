import * as React from "react"
import {
  ArrowRightIcon,
  CircleCheckIcon,
  CircleDollarSignIcon,
  CirclePauseIcon,
  CirclePlayIcon,
  CircleXIcon,
  PlusIcon,
  Trash2Icon,
} from "lucide-react"
import { Bar, BarChart, CartesianGrid, ReferenceLine, XAxis, YAxis } from "recharts"

import { AgentName } from "@/components/agent"
import { Choose, Field, Form } from "@/components/form"
import { ListCard, PageHead, Stat } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import {
  type ChartConfig,
  ChartContainer,
  ChartLegend,
  ChartTooltip,
  ChartTooltipBox,
} from "@/components/ui/chart"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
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
import type { Day, Health } from "@/lib/types"
import { cn } from "@/lib/utils"

const RUNS = {
  done: { label: "Done", color: "var(--chart-1)" },
  other: { label: "Stopped or not finished", color: "var(--chart-3)" },
  failed: { label: "Failed", color: "var(--chart-2)" },
} satisfies ChartConfig
const SPENT = { cost: { label: "Spent", color: "var(--chart-1)" } } satisfies ChartConfig

const numbers = "text-right tabular-nums"

export function HealthPage({ data, isAdmin }: { data: Health; isAdmin: boolean }) {
  const { visit } = useRouter()
  const range = data.ranges.find((one) => one.value === String(data.days))?.label ?? ""
  const filter = (days: string, agent: string) => {
    const query = new URLSearchParams({ days })
    if (agent) query.set("agent", agent)
    visit(`/health?${query}`, { stay: true })
  }
  return (
    <>
      <PageHead
        title="Health"
        actions={
          <>
            <Choose
              aria-label="Agent"
              className="max-md:flex-1"
              value={data.agent}
              onChange={(agent) => filter(String(data.days), agent)}
              options={[
                { value: "", label: "All agents" },
                ...data.agents.map((name) => ({ value: name, label: name })),
              ]}
            />
            <Choose
              aria-label="Time"
              className="max-md:flex-1"
              value={String(data.days)}
              onChange={(days) => filter(days, data.agent)}
              options={data.ranges}
            />
          </>
        }
      >
        {isAdmin
          ? "How loop and its agents are doing."
          : "These numbers are of what was done for you."}
      </PageHead>

      <Alerts alerts={data.alerts} />

      <div className="grid grid-cols-2 gap-3 md:gap-4 lg:grid-cols-4">
        <Stat
          title="Runs"
          icon={CirclePlayIcon}
          value={data.runs.toLocaleString("en-US")}
          about={range}
        />
        <Stat
          title="Failed"
          icon={CircleXIcon}
          tone={data.failed ? "bad" : undefined}
          value={data.failed.toLocaleString("en-US")}
          about={data.runs ? `${((data.failed / data.runs) * 100).toFixed(1)}% of runs` : "No runs"}
        />
        <Stat
          title="Spent"
          icon={CircleDollarSignIcon}
          value={data.cost}
          about={`${data.cost_today} today${data.day_limit ? `, limit ${data.day_limit}` : ""}`}
        />
        <Stat
          title="Waiting for a yes"
          icon={CirclePauseIcon}
          tone={data.waiting ? "wait" : undefined}
          value={String(data.waiting)}
          about={data.waiting ? `Longest: ${data.longest_wait}` : "Nobody has to answer"}
        />
      </div>

      {data.days > 1 && <Charts data={data} />}

      <ListCard title="By agent" about="Times leave out waiting for a person or for another agent.">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Agent</TableHead>
              <TableHead className={numbers}>Runs</TableHead>
              <TableHead className={numbers}>Failed</TableHead>
              <TableHead className={cn(numbers, "max-sm:hidden")}>Typical time</TableHead>
              <TableHead className={cn(numbers, "max-md:hidden")}>Slowest 1 in 20</TableHead>
              <TableHead className={numbers}>Spent</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {data.by_agent.map((row) => (
              <TableRow key={row.name}>
                <TableCell className="font-medium">
                  <AgentName name={row.name} />
                </TableCell>
                <TableCell className={numbers}>{row.runs.toLocaleString("en-US")}</TableCell>
                <TableCell className={cn(numbers, row.failed && "font-medium text-destructive")}>
                  {row.failed}
                </TableCell>
                <TableCell className={cn(numbers, "max-sm:hidden")}>{row.typical}</TableCell>
                <TableCell className={cn(numbers, "max-md:hidden")}>{row.slow}</TableCell>
                <TableCell className={numbers}>{row.cost}</TableCell>
              </TableRow>
            ))}
            {!data.by_agent.length && (
              <TableRow>
                <TableCell colSpan={6} className="h-20 text-center text-muted-foreground">
                  No runs in this time.
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </ListCard>

      {data.limited.length > 0 && <Limits data={data} />}

      <ListCard
        title="Tools that failed or were slow"
        about="Slow means typically 10 seconds or more."
      >
        {data.tools.length ? (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Tool</TableHead>
                <TableHead className="max-md:hidden">Agent</TableHead>
                <TableHead className={numbers}>Failed</TableHead>
                <TableHead className={cn(numbers, "max-sm:hidden")}>Typical time</TableHead>
                <TableHead className="max-md:hidden">Last problem</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.tools.map((row) => (
                <TableRow key={`${row.agent} ${row.name}`}>
                  <TableCell className="min-w-0">
                    <div className="font-medium break-all">{row.name}</div>
                    <div className="text-xs break-words text-muted-foreground md:hidden">
                      {row.agent}
                      {row.at && `. ${row.at}: ${row.problem}`}
                    </div>
                  </TableCell>
                  <TableCell className="max-md:hidden">
                    <AgentName name={row.agent} />
                  </TableCell>
                  <TableCell
                    className={cn(
                      numbers,
                      "whitespace-nowrap",
                      row.failed && "font-medium text-destructive"
                    )}
                  >
                    {row.failed} of {row.runs}
                  </TableCell>
                  <TableCell className={cn(numbers, "max-sm:hidden")}>{row.typical}</TableCell>
                  <TableCell className="max-w-sm break-words text-muted-foreground max-md:hidden">
                    {row.at && (
                      <>
                        <span className="text-foreground">{row.at}</span>: {row.problem}
                      </>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        ) : (
          <p className="p-8 text-center text-sm text-muted-foreground">None in this time.</p>
        )}
      </ListCard>
    </>
  )
}

/** What people want to be told about. Nothing is stopped by these. */
function Limits({ data }: { data: Health }) {
  const { busy, path } = useRouter()
  const action = `${path}?${new URLSearchParams({ days: String(data.days), agent: data.agent })}`
  return (
    <Card className="gap-4 overflow-hidden pt-5 pb-0">
      <CardHeader>
        <CardTitle>Limits</CardTitle>
        <CardDescription>
          Over the last 7 days. An agent past its limit goes on, and shows at the top of this page.
        </CardDescription>
        <CardAction>
          <NewLimit data={data} action={action} />
        </CardAction>
      </CardHeader>
      <CardContent className="border-t px-0">
        {data.limits.length ? (
          <ul className="divide-y">
            {data.limits.map((one) => (
              <li key={one.id} className="flex items-center gap-4 px-6 py-2.5 text-sm">
                <div className="min-w-0 flex-1 break-words">
                  <div className="font-medium">{one.title}</div>
                  <div className="text-xs text-muted-foreground">
                    <AgentName name={one.agent} />. {one.now && `Now ${one.now}. `}
                    {one.note}
                  </div>
                </div>
                <Badge
                  variant={
                    one.state === "Met"
                      ? "success"
                      : one.state === "Missed"
                        ? "destructive"
                        : "secondary"
                  }
                >
                  {one.state === "Met" ? "Kept" : one.state === "Missed" ? "Broken" : one.state}
                </Badge>
                <Form action={action} hidden={{ remove: one.id }} done="Limit removed">
                  <Button
                    variant="ghost"
                    size="icon"
                    disabled={busy}
                    aria-label={`Remove the limit of ${one.agent}: ${one.title}`}
                  >
                    <Trash2Icon />
                  </Button>
                </Form>
              </li>
            ))}
          </ul>
        ) : (
          <p className="p-8 text-center text-sm text-muted-foreground">
            None yet. Set one for what an agent may cost, how long it takes or how often it fails.
          </p>
        )}
      </CardContent>
    </Card>
  )
}

function NewLimit({ data, action }: { data: Health; action: string }) {
  const { busy } = useRouter()
  const [open, setOpen] = React.useState(false)
  const first = data.limited.includes(data.agent) ? data.agent : data.limited[0]
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm">
          <PlusIcon />
          New limit
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>New limit</DialogTitle>
          <DialogDescription>It takes the place of an earlier one for the same.</DialogDescription>
        </DialogHeader>
        <Form action={action} done="Limit set" onDone={() => setOpen(false)} className="grid gap-5">
          <Field label="Agent">
            {(id) => (
              <Choose
                id={id}
                name="for"
                className="w-full"
                value={first}
                options={data.limited.map((name) => ({ value: name, label: name }))}
              />
            )}
          </Field>
          <Field label="What to watch">
            {(id) => (
              <Choose
                id={id}
                name="measure"
                className="w-full"
                value={data.measures[0].value}
                options={data.measures}
              />
            )}
          </Field>
          <Field label="Limit" hint="A number, or a time such as 09:15 for a time of day.">
            {(id) => (
              <Input
                id={id}
                name="target"
                className="max-w-32"
                required
                maxLength={12}
                autoComplete="off"
              />
            )}
          </Field>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button disabled={busy}>Set it</Button>
          </DialogFooter>
        </Form>
      </DialogContent>
    </Dialog>
  )
}

function Alerts({ alerts }: { alerts: Health["alerts"] }) {
  if (!alerts.length) {
    return (
      <Card className="flex-row items-center gap-3 px-6 py-4 text-sm">
        <CircleCheckIcon className="size-5 shrink-0 text-emerald-600 dark:text-emerald-400" />
        <span className="font-medium">Nothing needs a look right now.</span>
      </Card>
    )
  }
  return (
    <ListCard title="Needs a look">
      <ul className="divide-y">
        {alerts.map((one, index) => (
          <li key={index} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-6 py-3 text-sm">
            <div className="shrink-0 md:w-40">
              <Badge variant={one.kind === "Failed" ? "destructive" : "warning"}>{one.title}</Badge>
            </div>
            <div className="min-w-0 flex-1 basis-60 break-words">
              <AgentName name={one.agent} className="font-medium" />
              <span className="text-muted-foreground">: {one.text}</span>
            </div>
            {one.link && (
              <Button asChild variant="ghost" size="sm" className="max-md:-ml-3">
                <a href={one.link}>
                  Open the {one.leads_to}
                  <ArrowRightIcon />
                </a>
              </Button>
            )}
          </li>
        ))}
      </ul>
    </ListCard>
  )
}

function Charts({ data }: { data: Health }) {
  const { limit_line: limit } = data
  const hasOther = data.chart.some((day) => day.other)
  const legend: ChartConfig = hasOther ? RUNS : { done: RUNS.done, failed: RUNS.failed }
  const most = Math.max(...data.chart.map((day) => day.cost), limit ?? 0)
  const axes = (
    <XAxis
      dataKey="short"
      tickLine={false}
      axisLine={false}
      tickMargin={8}
      minTickGap={16}
      interval="equidistantPreserveStart"
    />
  )
  return (
    <div className="grid gap-3 md:gap-4 lg:grid-cols-2">
      <Card className="gap-4">
        <CardHeader>
          <CardTitle>Runs each day</CardTitle>
          <CardDescription>
            One message, email, pull request or booked job, and also what loop passes on to another
            agent.
          </CardDescription>
        </CardHeader>
        <CardContent className="grid gap-3 px-4 sm:px-6">
          <ChartLegend config={legend} />
          <ChartContainer config={RUNS} className="aspect-auto h-56 w-full">
            <BarChart data={data.chart} accessibilityLayer margin={{ left: 0, right: 0, top: 4 }}>
              <CartesianGrid vertical={false} />
              {axes}
              <YAxis
                width={32}
                tickLine={false}
                axisLine={false}
                allowDecimals={false}
                tickCount={4}
              />
              <ChartTooltip
                content={({ active, payload }) => {
                  const day = active && (payload?.[0]?.payload as Day | undefined)
                  return day ? (
                    <ChartTooltipBox
                      title={day.day}
                      rows={(Object.keys(legend) as (keyof typeof RUNS)[]).map((kind) => ({
                        key: kind,
                        label: RUNS[kind].label,
                        color: RUNS[kind].color,
                        value: day[kind],
                      }))}
                    />
                  ) : null
                }}
              />
              {(["done", "other", "failed"] as const).map((kind) => (
                <Bar
                  key={kind}
                  dataKey={kind}
                  stackId="runs"
                  fill={`var(--color-${kind})`}
                  stroke="var(--card)"
                  strokeWidth={1}
                  radius={3}
                  maxBarSize={36}
                  isAnimationActive={false}
                />
              ))}
            </BarChart>
          </ChartContainer>
        </CardContent>
        <CardFooter className="text-xs text-muted-foreground">
          Days begin at midnight UTC.
        </CardFooter>
      </Card>
      <Card className="gap-4">
        <CardHeader>
          <CardTitle>Spent each day</CardTitle>
          <CardDescription>At API prices, also when loop runs on a Claude plan.</CardDescription>
        </CardHeader>
        <CardContent className="mt-auto px-4 sm:px-6">
          <ChartContainer config={SPENT} className="aspect-auto h-64 w-full">
            <BarChart data={data.chart} accessibilityLayer margin={{ left: 0, right: 0, top: 20 }}>
              <CartesianGrid vertical={false} />
              {axes}
              <YAxis
                width={44}
                tickLine={false}
                axisLine={false}
                tickCount={4}
                domain={[0, most || 1]}
                niceTicks="auto"
                tickFormatter={(amount: number) => `$${Number(amount.toFixed(2))}`}
              />
              <ChartTooltip
                content={({ active, payload }) => {
                  const day = active && (payload?.[0]?.payload as Day | undefined)
                  return day ? (
                    <ChartTooltipBox
                      title={day.day}
                      rows={[
                        {
                          key: "cost",
                          label: SPENT.cost.label,
                          color: SPENT.cost.color,
                          value: day.spent,
                        },
                      ]}
                    />
                  ) : null
                }}
              />
              {limit !== null && (
                <ReferenceLine
                  y={limit}
                  strokeDasharray="4 4"
                  label={{
                    value: `Daily limit ${data.day_limit}`,
                    position: "insideBottomLeft",
                    className: "fill-muted-foreground",
                  }}
                />
              )}
              <Bar
                dataKey="cost"
                fill="var(--color-cost)"
                radius={[4, 4, 0, 0]}
                maxBarSize={36}
                isAnimationActive={false}
              />
            </BarChart>
          </ChartContainer>
        </CardContent>
        <CardFooter className="text-xs text-muted-foreground">
          <DaysAsTable days={data.chart} />
        </CardFooter>
      </Card>
    </div>
  )
}

function DaysAsTable({ days }: { days: Day[] }) {
  return (
    <Collapsible className="w-full min-w-0">
      <CollapsibleTrigger className="underline-offset-4 hover:underline max-md:py-3">
        Show the days as a table
      </CollapsibleTrigger>
      <CollapsibleContent className="mt-3 max-h-72 overflow-auto text-foreground">
        <Table className="text-xs">
          <TableHeader>
            <TableRow>
              <TableHead className="first:pl-3">Day</TableHead>
              {["Done", "Failed", "Other", "Spent"].map((name) => (
                <TableHead key={name} className={cn(numbers, "last:pr-3")}>
                  {name}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {[...days].reverse().map((day) => (
              <TableRow key={day.day}>
                <TableCell className="py-2 first:pl-3">{day.day}</TableCell>
                {[day.done, day.failed, day.other, day.spent].map((value, index) => (
                  <TableCell key={index} className={cn(numbers, "py-2 last:pr-3")}>
                    {value}
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CollapsibleContent>
    </Collapsible>
  )
}
