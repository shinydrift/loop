import * as React from "react"
import {
  BookOpenCheckIcon,
  HashIcon,
  LightbulbIcon,
  PlusIcon,
  TargetIcon,
  Trash2Icon,
} from "lucide-react"

import { AgentName } from "@/components/agent"
import { Choose, Field, Form } from "@/components/form"
import { Nothing, PageHead, Problem } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useRouter } from "@/lib/router"
import type { Goals } from "@/lib/types"

const STATES: Record<string, "success" | "destructive"> = { Met: "success", Missed: "destructive" }

export function GoalsPage({ data, isAdmin }: { data: Goals; isAdmin: boolean }) {
  const { busy } = useRouter()
  if (!data.agents.length) {
    return (
      <>
        <PageHead title="Goals">What agents are meant to achieve.</PageHead>
        <Card className="py-0">
          <Nothing icon={TargetIcon} title="You have no agents yet">
            Goals are set by those who may change an agent. To make one, ask an admin for the
            builder role.
          </Nothing>
        </Card>
      </>
    )
  }
  return (
    <>
      <PageHead title="Goals" actions={<NewGoal data={data} />}>
        What agents are meant to achieve, and whether they do.
      </PageHead>
      <Card className="gap-0 overflow-hidden py-0">
        {data.goals.length ? (
          <Table>
            <TableHeader className="bg-muted/50 max-md:hidden">
              <TableRow>
                <TableHead>Goal</TableHead>
                <TableHead className="max-lg:hidden">Checked by</TableHead>
                <TableHead className="text-right">Target</TableHead>
                <TableHead className="text-right">Now</TableHead>
                <TableHead>State</TableHead>
                <TableHead>
                  <span className="sr-only">Remove</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.goals.map((one) => (
                <TableRow key={one.id} className="align-top">
                  <TableCell className="w-full max-w-0 align-top">
                    <div className="font-medium break-words">{one.title}</div>
                    <Badge variant={STATES[one.state] ?? "secondary"} className="my-1.5 md:hidden">
                      {one.state}
                    </Badge>
                    <div className="text-xs break-words text-muted-foreground">
                      <AgentName name={one.agent} />
                      <span className="md:hidden">
                        . Target {one.target}
                        {one.now && `, now ${one.now}`}
                      </span>
                      {one.note && `. ${one.note}`}
                      {one.read_at && `. Read: ${one.read_at}`}
                    </div>
                    {one.misses.length > 0 && (
                      <Collapsible>
                        <CollapsibleTrigger className="py-1 text-xs font-medium underline-offset-4 hover:underline max-md:py-3">
                          What was missed ({one.misses.length})
                        </CollapsibleTrigger>
                        <CollapsibleContent>
                          <ul className="mt-1 divide-y text-sm">
                            {one.misses.map((miss, index) => (
                              <li key={index} className="flex items-start gap-3 py-2">
                                <span className="min-w-0 flex-1 break-words">
                                  {miss.reason || "No reason was given."}
                                </span>
                                <a
                                  href={miss.link}
                                  className="shrink-0 font-medium underline underline-offset-4"
                                >
                                  Open
                                </a>
                              </li>
                            ))}
                          </ul>
                        </CollapsibleContent>
                      </Collapsible>
                    )}
                  </TableCell>
                  <TableCell className="align-top whitespace-nowrap text-muted-foreground max-lg:hidden">
                    {one.is_read ? "Reading answers" : "Counting"}
                  </TableCell>
                  <TableCell className="text-right align-top whitespace-nowrap tabular-nums max-md:hidden">
                    {one.target}
                  </TableCell>
                  <TableCell className="text-right align-top font-medium whitespace-nowrap tabular-nums max-md:hidden">
                    {one.now}
                  </TableCell>
                  <TableCell className="align-top max-md:hidden">
                    <Badge variant={STATES[one.state] ?? "secondary"}>{one.state}</Badge>
                  </TableCell>
                  <TableCell className="py-1.5 align-top">
                    <Form action="/goals" hidden={{ remove: one.id }} done="Goal removed">
                      <Button
                        variant="ghost"
                        size="icon"
                        disabled={busy}
                        aria-label={`Remove the goal: ${one.title}`}
                      >
                        <Trash2Icon />
                      </Button>
                    </Form>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        ) : (
          <>
            <Nothing icon={TargetIcon} title="No goals yet">
              A goal says what an agent has to achieve, such as few failures or answers in time.
              loop then shows here whether it does. Begin with one of these, or write your own.
            </Nothing>
            <ul className="divide-y border-t">
              {STARTERS.map((one) => (
                <li key={one.title} className="flex items-center gap-4 px-6 py-3 max-md:px-4">
                  <div className="min-w-0 flex-1 text-sm">
                    <div className="font-medium">{one.title}</div>
                    <div className="text-muted-foreground">{one.why}</div>
                  </div>
                  <NewGoal data={data} starter={one} />
                </li>
              ))}
            </ul>
          </>
        )}
      </Card>
      <div className="grid gap-3 md:grid-cols-3 md:gap-4">
        {[
          {
            icon: HashIcon,
            title: "Counting",
            text: "Uses what loop records anyway, over the last 7 days. It costs nothing.",
          },
          {
            icon: BookOpenCheckIcon,
            title: "Reading answers",
            text: data.most_usd
              ? `Once a week, a model reads up to 20 of the agent's answers from the last 7 days, and says for each whether it does what the goal says. It can be wrong${
                  isAdmin ? ", so look at what it says was missed" : ""
                }.`
              : "Turned off on this server.",
          },
          {
            icon: LightbulbIcon,
            title: "When a goal is missed",
            text: (
              <>
                It shows on the health page, and loop has it in mind when it looks for changes to{" "}
                <a href="/suggestions" className="text-foreground underline underline-offset-4">
                  suggest
                </a>{" "}
                at night. Nothing changes without a yes.
              </>
            ),
          },
        ].map((one) => (
          <Card key={one.title} className="gap-2 py-5">
            <CardHeader className="flex items-center gap-2 px-5">
              <one.icon className="size-4 text-muted-foreground" />
              <CardTitle className="text-sm">{one.title}</CardTitle>
            </CardHeader>
            <CardContent className="px-5 text-sm text-muted-foreground">{one.text}</CardContent>
          </Card>
        ))}
      </div>
    </>
  )
}

/** All of these are counted, so they cost nothing. */
const STARTERS = [
  {
    title: "At most 5% of runs fail",
    why: "Shows when something that an agent needs has stopped working.",
    measure: "failed",
    target: "5",
  },
  {
    title: "A run typically takes at most 60 seconds",
    why: "Shows when people have to wait too long.",
    measure: "time",
    target: "60",
  },
  {
    title: "Costs at most $5 in 7 days",
    why: "Shows when an agent spends more than you expect.",
    measure: "cost",
    target: "5",
  },
]

function NewGoal({ data, starter }: { data: Goals; starter?: (typeof STARTERS)[number] }) {
  const { busy } = useRouter()
  // What was wrong is shown once, with what they filled in.
  const [open, setOpen] = React.useState(Boolean(data.problem) && !starter)
  const form = starter ? { ...data.form, ...starter } : data.form
  const wasRead = form.measure === "read"
  const agent = (
    <Field label="Agent">
      {(id) => (
        <Choose
          id={id}
          name="agent"
          className="w-full"
          value={form.agent || data.agents[0]}
          options={data.agents.map((name) => ({ value: name, label: name }))}
        />
      )}
    </Field>
  )
  const buttons = (
    <DialogFooter>
      <Button type="button" variant="outline" onClick={() => setOpen(false)}>
        Cancel
      </Button>
      <Button disabled={busy}>Add it</Button>
    </DialogFooter>
  )
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        {starter ? (
          <Button variant="outline" size="sm" aria-label={`Set this goal: ${starter.title}`}>
            Set it
          </Button>
        ) : (
          <Button className="max-md:w-full">
            <PlusIcon />
            New goal
          </Button>
        )}
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>New goal</DialogTitle>
          <DialogDescription>
            Count something that loop records, or have a model read the answers.
          </DialogDescription>
        </DialogHeader>
        {data.problem && <Problem isInCard>{data.problem}</Problem>}
        <Tabs defaultValue={wasRead ? "read" : "count"}>
          {data.most_usd && (
            <TabsList className="w-full">
              <TabsTrigger value="count">Count something</TabsTrigger>
              <TabsTrigger value="read">Have answers read</TabsTrigger>
            </TabsList>
          )}
          <TabsContent value="count">
            <Form
              action="/goals"
              done="Goal added"
              onDone={() => setOpen(false)}
              className="grid gap-5"
            >
              {agent}
              <Field label="What to count">
                {(id) => (
                  <Choose
                    id={id}
                    name="measure"
                    className="w-full"
                    value={(!wasRead && form.measure) || data.measures[0].value}
                    options={data.measures}
                  />
                )}
              </Field>
              <Field label="Target" hint="A number, or a time such as 09:15 for a time of day.">
                {(id) => (
                  <Input
                    id={id}
                    name="target"
                    className="max-w-32"
                    required
                    maxLength={12}
                    defaultValue={wasRead ? "" : form.target}
                    autoComplete="off"
                  />
                )}
              </Field>
              {buttons}
            </Form>
          </TabsContent>
          {data.most_usd && (
            <TabsContent value="read">
              <Form
                action="/goals"
                hidden={{ measure: "read" }}
                done="Goal added"
                onDone={() => setOpen(false)}
                className="grid gap-5"
              >
                {agent}
                <Field label="What should be true of each answer?">
                  {(id) => (
                    <Input
                      id={id}
                      name="text"
                      required
                      maxLength={300}
                      defaultValue={form.text}
                      placeholder="Gives the order number"
                      autoComplete="off"
                    />
                  )}
                </Field>
                <Field
                  label="Percent of answers, at least"
                  hint={`This costs money every week, up to ${data.most_usd} for one reading of an agent's answers. The first is within minutes.`}
                >
                  {(id) => (
                    <Input
                      id={id}
                      name="target"
                      inputMode="decimal"
                      className="max-w-32"
                      required
                      maxLength={12}
                      defaultValue={wasRead ? form.target : "90"}
                      autoComplete="off"
                    />
                  )}
                </Field>
                {buttons}
              </Form>
            </TabsContent>
          )}
        </Tabs>
      </DialogContent>
    </Dialog>
  )
}
