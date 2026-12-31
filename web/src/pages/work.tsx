import * as React from "react"
import {
  CheckIcon,
  ListChecksIcon,
  MessageSquarePlusIcon,
  RotateCcwIcon,
  XIcon,
} from "lucide-react"

import { AgentName } from "@/components/agent"
import { Field, Form } from "@/components/form"
import { ListCard, Nothing, PageHead } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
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
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { useRouter } from "@/lib/router"
import type { WorkItem, WorkItemPage as Data, WorkItems } from "@/lib/types"

const STATES = {
  open: { title: "Open", variant: "info" },
  waiting: { title: "Waiting", variant: "warning" },
  done: { title: "Done", variant: "success" },
  dropped: { title: "Given up", variant: "secondary" },
} as const

function States({ item }: { item: WorkItem }) {
  const state = STATES[item.state]
  return (
    <span className="flex shrink-0 flex-wrap justify-end gap-1.5">
      {item.is_overdue && <Badge variant="destructive">Overdue</Badge>}
      <Badge variant={state.variant}>{state.title}</Badge>
    </span>
  )
}

export function WorkPage({ data, isAdmin }: { data: WorkItems; isAdmin: boolean }) {
  const { visit } = useRouter()
  return (
    <>
      <PageHead
        title="Work items"
        below={
          <Tabs
            value={data.closed ? "closed" : "open"}
            onValueChange={(show) =>
              visit(show === "closed" ? "/work?show=closed" : "/work", { stay: true })
            }
          >
            <TabsList aria-label="Which work items">
              <TabsTrigger value="open">Open</TabsTrigger>
              <TabsTrigger value="closed">Closed</TabsTrigger>
            </TabsList>
          </Tabs>
        }
      >
        Jobs that stay open until they are really done, however many conversations that takes. Ask
        loop to track something, and it shows up here.
      </PageHead>
      <Card className="gap-0 overflow-hidden py-0">
        {data.items.length ? (
          <ul className="divide-y">
            {data.items.map((item) => (
              <li key={item.number} className="relative flex items-start gap-4 px-6 py-4 text-sm">
                <div className="min-w-0 flex-1 space-y-1">
                  <a
                    href={`/work/${item.number}`}
                    className="font-medium break-words underline-offset-4 after:absolute after:inset-0 hover:underline"
                  >
                    {item.objective}
                  </a>
                  {item.waiting_for && <p className="break-words">Waits for: {item.waiting_for}</p>}
                  <p className="text-xs break-words text-muted-foreground">
                    {[
                      `#${item.number}`,
                      item.agent,
                      item.about,
                      isAdmin && item.owner,
                      item.closed_at ? `Closed: ${item.closed_at}` : item.due && `Due: ${item.due}`,
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </p>
                </div>
                <States item={item} />
              </li>
            ))}
          </ul>
        ) : (
          <Nothing
            icon={ListChecksIcon}
            title={data.closed ? "Nothing was closed yet" : "Nothing is open"}
          >
            {!data.closed && "Try “Track order 123 until it is delivered” in Slack."}
          </Nothing>
        )}
      </Card>
    </>
  )
}

export function WorkItemPage({ data }: { data: Data }) {
  const facts = [
    ["Belongs to", data.owner],
    ["Worked on by", <AgentName key="agent" name={data.agent} />],
    ["About", data.about],
    ["Waits for", data.waiting_for],
    ["Due", data.due],
    ["Opened", data.created_at],
    ["Closed", data.closed_at],
  ].filter(([, value]) => value)
  return (
    <>
      <PageHead
        title={data.objective}
        above={{ title: "Work items", path: "/work" }}
        actions={
          data.closed_at ? (
            <Decide data={data} act="reopen" />
          ) : (
            <>
              {data.is_mine && <Decide data={data} act="tell" />}
              <Decide data={data} act="done" />
              <Decide data={data} act="dropped" />
            </>
          )
        }
      >
        <span className="flex flex-wrap items-center gap-2">
          #{data.number}
          <States item={data} />
        </span>
      </PageHead>
      <Card>
        <CardContent className="grid gap-6 md:grid-cols-2">
          <dl className="grid content-start gap-3 text-sm">
            {facts.map(([name, value]) => (
              <div key={String(name)} className="grid grid-cols-[7rem_1fr] gap-3">
                <dt className="text-muted-foreground">{name}</dt>
                <dd className="min-w-0 break-words">{value}</dd>
              </div>
            ))}
          </dl>
          <div className="min-w-0 text-sm">
            <h2 className="font-medium">Done when</h2>
            <ul className="mt-2 list-disc space-y-1 pl-5">
              {data.done_when.map((one, index) => (
                <li key={index} className="break-words">
                  {one}
                </li>
              ))}
            </ul>
          </div>
        </CardContent>
      </Card>
      <ListCard title="What happened" about="Newest first, from every conversation about it.">
        <ol className="divide-y">
          {data.history.map((one, index) => (
            <li key={index} className="flex items-start gap-4 px-6 py-3 text-sm">
              <div className="min-w-0 flex-1 space-y-1">
                <p className="text-xs text-muted-foreground">
                  {one.at} · {one.what} {one.by && `by ${one.by}`}
                </p>
                {one.text && <p className="break-words">{one.text}</p>}
                {one.waiting_for && (
                  <p className="break-words text-muted-foreground">Waits for: {one.waiting_for}</p>
                )}
              </div>
              {one.link && (
                <a
                  href={one.link}
                  className="shrink-0 font-medium underline underline-offset-4 max-md:py-2"
                >
                  Conversation
                </a>
              )}
            </li>
          ))}
        </ol>
      </ListCard>
    </>
  )
}

const ACTS = {
  tell: {
    button: "Say what happened",
    icon: MessageSquarePlusIcon,
    title: "What happened?",
    label: "The agent looks at the item again and goes by this",
    said: "Saved. The agent looks at it now",
  },
  done: {
    button: "It is done",
    icon: CheckIcon,
    title: "Is all of this true?",
    label: "How you know (optional)",
    said: "Closed as done",
  },
  dropped: {
    button: "Give up",
    icon: XIcon,
    title: "Give this up?",
    label: "Why (optional)",
    said: "Given up",
  },
  reopen: {
    button: "Open again",
    icon: RotateCcwIcon,
    title: "Open this again?",
    label: "Why (optional)",
    said: "Open again",
  },
} as const

function Decide({ data, act }: { data: Data; act: keyof typeof ACTS }) {
  const { busy } = useRouter()
  const [open, setOpen] = React.useState(false)
  const { button, icon: Icon, title, label, said } = ACTS[act]
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button size="sm" variant={act === "done" ? "default" : "outline"}>
          <Icon />
          {button}
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription asChild>
            {act === "done" ? (
              <ul className="list-disc space-y-1 pl-5 text-left">
                {data.done_when.map((one, index) => (
                  <li key={index}>{one}</li>
                ))}
              </ul>
            ) : (
              <p>{data.objective}</p>
            )}
          </DialogDescription>
        </DialogHeader>
        <Form
          action={`/work/${data.number}`}
          hidden={{ do: act }}
          done={said}
          onDone={() => setOpen(false)}
          className="grid gap-5"
        >
          <Field label={label}>
            {(id) => (
              <Textarea id={id} name="text" maxLength={1000} rows={3} required={act === "tell"} />
            )}
          </Field>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button disabled={busy}>{act === "tell" ? "Send" : button}</Button>
          </DialogFooter>
        </Form>
      </DialogContent>
    </Dialog>
  )
}
