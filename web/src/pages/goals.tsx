import * as React from "react"
import { PlusIcon, TargetIcon, Trash2Icon } from "lucide-react"

import { AgentName } from "@/components/agent"
import { AutoForm, useEdited } from "@/components/auto-form"
import { Field, Form } from "@/components/form"
import { ListCard, Nothing, PageHead } from "@/components/parts"
import { Misses, StateBadge } from "@/components/standing"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"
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
import { Switch } from "@/components/ui/switch"
import { useRouter } from "@/lib/router"
import type { Goal, GoalPage as Data, Goals } from "@/lib/types"
import { count } from "@/lib/utils"

export const GOAL_EXAMPLE = "Always gives the order number"

export function GoalsPage({ data }: { data: Goals }) {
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
      <PageHead title="Goals" actions={<NewGoal agents={data.agents} />}>
        A goal is one sentence that should be true of an agent’s answers. Switch it on for any
        number of agents. Their tests check it
        {data.most_usd && ", and once a week a model checks it in their real answers"}.
      </PageHead>
      <Card className="gap-0 overflow-hidden py-0">
        {data.goals.length ? (
          <ul className="divide-y">
            {data.goals.map((one) => (
              <li key={one.id} className="relative flex items-start gap-4 px-6 py-4 text-sm">
                <div className="min-w-0 flex-1">
                  <a
                    href={`/goals/${one.id}`}
                    className="font-medium break-words underline-offset-4 after:absolute after:inset-0 hover:underline"
                  >
                    {one.text}
                  </a>
                  <p className="mt-1 text-xs break-words text-muted-foreground">{usedBy(one)}</p>
                </div>
                {one.state && <StateBadge state={one.state} />}
              </li>
            ))}
          </ul>
        ) : (
          <Nothing icon={TargetIcon} title="No goals yet">
            Write down what a good answer always does, such as “{GOAL_EXAMPLE}”.
          </Nothing>
        )}
      </Card>
    </>
  )
}

function usedBy(one: Goal) {
  const names = one.standings.map((each) => each.agent)
  if (one.others) names.push(count(one.others, "agent") + " of others")
  return names.length ? `Used by ${names.join(", ")}` : "No agent has it yet"
}

function NewGoal({ agents }: { agents: string[] }) {
  const { busy } = useRouter()
  const [open, setOpen] = React.useState(false)
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button className="max-md:w-full">
          <PlusIcon />
          New goal
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>New goal</DialogTitle>
          <DialogDescription>
            One thing that somebody could check from the answer alone.
          </DialogDescription>
        </DialogHeader>
        <Form
          action="/goals"
          hidden={{ do: "add" }}
          done="Goal added"
          onDone={() => setOpen(false)}
          className="grid gap-5"
        >
          <Field label="What should be true of each answer?">
            {(id) => (
              <Input
                id={id}
                name="text"
                required
                maxLength={300}
                placeholder={GOAL_EXAMPLE}
                autoComplete="off"
              />
            )}
          </Field>
          <fieldset className="grid min-w-0 gap-1">
            <legend className="mb-2 text-sm font-medium">Agents that have it</legend>
            <div className="max-h-60 overflow-y-auto">
              {agents.map((name) => (
                <AgentSwitch key={name} name={name} isOn={agents.length === 1} />
              ))}
            </div>
          </fieldset>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button disabled={busy}>Add it</Button>
          </DialogFooter>
        </Form>
      </DialogContent>
    </Dialog>
  )
}

function AgentSwitch({
  name,
  isOn: wasOn,
  children,
}: {
  name: string
  isOn: boolean
  children?: React.ReactNode
}) {
  const edited = useEdited()
  const [isOn, setOn] = React.useState(wasOn)
  return (
    <label className="flex min-h-9 items-center gap-4 text-sm">
      {isOn && <input type="hidden" name="agent" value={name} />}
      <span className="min-w-0 flex-1 break-words">
        <AgentName name={name} />
      </span>
      {isOn && children}
      <Switch
        checked={isOn}
        onCheckedChange={(next) => {
          setOn(next)
          edited?.("now")
        }}
      />
    </label>
  )
}

export function GoalPage({ data, isAdmin }: { data: Data; isAdmin: boolean }) {
  const has = data.standings.map((one) => one.agent)
  const read = data.standings.filter((one) => one.now)
  return (
    <>
      <PageHead
        title={data.text}
        above={{ title: "Goals", path: "/goals" }}
        actions={data.may_change && <Remove data={data} />}
      >
        Written by {data.made_by}.{data.may_change && " Changes save by themselves."}
        {data.others > 0 && ` Also used by ${count(data.others, "agent")} of others.`}
      </PageHead>
      {data.may_change && (
        <Card>
          <CardContent>
            <AutoForm action="/goals" hidden={{ do: "change", id: data.id }}>
              <Field
                label="What should be true of each answer?"
                hint={
                  has.length + data.others > 1
                    ? "What you change here counts for all agents that have it."
                    : undefined
                }
              >
                {(id) => (
                  <Input
                    id={id}
                    name="text"
                    required
                    maxLength={300}
                    defaultValue={data.text}
                    autoComplete="off"
                  />
                )}
              </Field>
            </AutoForm>
          </CardContent>
        </Card>
      )}
      <ListCard
        title="Agents that have it"
        about="Tests of these agents check it, unless a test leaves it out."
      >
        <AutoForm action="/goals" hidden={{ do: "give", id: data.id }}>
          <ul className="divide-y">
            {data.agents.map((name) => (
              <li key={name} className="px-6 py-2">
                <input type="hidden" name="shown" value={name} />
                <AgentSwitch name={name} isOn={has.includes(name)} />
              </li>
            ))}
          </ul>
        </AutoForm>
      </ListCard>
      <ListCard
        title="In real use"
        about={
          data.most_usd
            ? `Once a week, a model reads up to 20 real answers of each agent that has it. That costs up to ${data.most_usd} for all goals of an agent. The goal is met if ${data.enough}% of the answers do what it says, and the model can be wrong${isAdmin ? ", so look at what it says was missed" : ""}.`
            : "Reading real answers is turned off on this server, so only tests check it."
        }
      >
        {read.length ? (
          <ul className="divide-y">
            {read.map((one) => (
              <li key={one.agent} className="flex items-start gap-4 px-6 py-3 text-sm">
                <div className="min-w-0 flex-1">
                  <AgentName name={one.agent} className="font-medium" />
                  <p className="text-xs text-muted-foreground">
                    {one.note}. Read: {one.read_at}
                  </p>
                  <Misses misses={one.misses} />
                </div>
                <StateBadge state={one.state} />
              </li>
            ))}
          </ul>
        ) : (
          <p className="px-6 py-8 text-center text-sm text-muted-foreground">Nothing read yet</p>
        )}
      </ListCard>
    </>
  )
}

function Remove({ data }: { data: Data }) {
  const { busy } = useRouter()
  const having = data.standings.length + data.others
  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm">
          <Trash2Icon />
          Remove
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Remove this goal?</DialogTitle>
          <DialogDescription>
            {having
              ? `It then no longer counts for the ${count(having, "agent")} that ${having === 1 ? "has" : "have"} it, nor in their tests.`
              : "No agent has it."}
          </DialogDescription>
        </DialogHeader>
        <Form action="/goals" hidden={{ do: "remove", id: data.id }} done="Goal removed">
          <DialogFooter>
            <Button variant="destructive" disabled={busy}>
              Remove it
            </Button>
          </DialogFooter>
        </Form>
      </DialogContent>
    </Dialog>
  )
}
