import * as React from "react"
import { BotIcon, MailIcon, PlusIcon } from "lucide-react"

import { Field, Form } from "@/components/form"
import { Picks } from "@/components/picks"
import { ListCard, Nothing, PageHead, Problem } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { Textarea } from "@/components/ui/textarea"
import { useRouter } from "@/lib/router"
import type { AgentRow, Agents } from "@/lib/types"
import { count } from "@/lib/utils"

export function AgentsPage({ data, isAdmin }: { data: Agents; isAdmin: boolean }) {
  return (
    <>
      <PageHead
        title="Agents"
        actions={
          <>
            {isAdmin && <ForEmail data={data} />}
            {data.can_add && <NewAgent data={data} />}
          </>
        }
      >
        You can also ask loop in Slack. Both change the same agents, with the same roles.
        {!isAdmin && " The runs are those that were for you."}
        {!data.can_add && " To add or change agents, ask an admin for the builder role."}
      </PageHead>
      <ListCard title="Made by your team">
        <Rows rows={data.team} />
      </ListCard>
      <ListCard title="Come with loop">
        <Rows rows={data.built_in} />
      </ListCard>
    </>
  )
}

function Rows({ rows }: { rows: AgentRow[] }) {
  if (!rows.length) {
    return (
      <Nothing icon={BotIcon} title="None yet">
        An agent has one job, with its own instructions and tools.
      </Nothing>
    )
  }
  return (
    <Table>
      <TableHeader className="max-md:hidden">
        <TableRow>
          <TableHead>Agent</TableHead>
          <TableHead className="max-lg:hidden">Owner</TableHead>
          <TableHead className="max-lg:hidden">Starts with</TableHead>
          <TableHead className="max-xl:hidden">Model</TableHead>
          <TableHead className="text-right">Last 7 days</TableHead>
          <TableHead>State</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((row) => (
          <TableRow key={row.name}>
            <TableCell className="w-full max-w-0">
              <div className="flex items-start gap-3">
                <div className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-muted max-sm:hidden">
                  <BotIcon className="size-4" />
                </div>
                <div className="min-w-0">
                  {row.is_itself ? (
                    <span className="font-medium">{row.name}</span>
                  ) : (
                    <a
                      href={`/agents/${row.name}`}
                      className="font-medium break-words underline-offset-4 hover:underline max-md:inline-block max-md:py-1"
                    >
                      {row.name}
                    </a>
                  )}
                  <p className="line-clamp-2 text-sm break-words text-muted-foreground">
                    {row.does}
                  </p>
                  <p className="mt-1 text-xs text-muted-foreground md:hidden">
                    {row.owner}. {count(row.runs, "run")} in 7 days
                    {row.failed > 0 && (
                      <span className="text-destructive">, {row.failed} failed</span>
                    )}
                  </p>
                  {row.trouble && (
                    <p className="mt-1 text-sm break-words text-destructive">{row.trouble}</p>
                  )}
                </div>
              </div>
            </TableCell>
            <TableCell className="max-w-44 truncate max-lg:hidden">{row.owner}</TableCell>
            <TableCell className="max-w-52 text-muted-foreground max-lg:hidden">
              {row.starts}
            </TableCell>
            <TableCell className="font-mono text-xs whitespace-nowrap text-muted-foreground max-xl:hidden">
              {row.model}
            </TableCell>
            <TableCell className="text-right whitespace-nowrap tabular-nums max-md:hidden">
              {count(row.runs, "run")}
              <div
                className={
                  row.failed ? "text-xs text-destructive" : "text-xs text-muted-foreground"
                }
              >
                {row.failed || "None"} failed
              </div>
            </TableCell>
            <TableCell className="whitespace-nowrap max-md:text-right">
              {row.is_itself ? (
                <Badge variant="success">Always on</Badge>
              ) : row.can_change ? (
                <PauseSwitch row={row} />
              ) : (
                <Badge variant={row.paused ? "secondary" : "success"}>
                  {row.paused ? "Paused" : "On"}
                </Badge>
              )}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  )
}

function PauseSwitch({ row }: { row: AgentRow }) {
  const { payload, send, busy } = useRouter()
  return (
    <span className="flex items-center gap-2 text-sm max-md:justify-end">
      <Switch
        checked={!row.paused}
        aria-label={`${row.name} is on`}
        disabled={busy}
        onCheckedChange={(on) =>
          void send(
            `/agents/${row.name}`,
            new URLSearchParams({
              key: payload.visitor?.key ?? "",
              back: "list",
              do: on ? "resume" : "pause",
            }),
            `${row.name} is ${on ? "on again" : "paused"}`
          )
        }
      />
      <span className="w-12 text-muted-foreground max-sm:sr-only">
        {row.paused ? "Paused" : "On"}
      </span>
    </span>
  )
}

/** What an agent does for somebody's email is theirs alone to see, so an admin only suggests. */
function ForEmail({ data }: { data: Agents }) {
  const { busy } = useRouter()
  const [open, setOpen] = React.useState(false)
  // Once it is made, there is another page.
  React.useEffect(() => setOpen(false), [data])
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" className="max-md:w-full">
          <MailIcon />
          Suggest for email
        </Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-xl">
        <DialogHeader>
          <DialogTitle>Suggest a change to someone's email agent</DialogTitle>
          <DialogDescription>
            It is added to what they have, and counts only once they agree. What they have is theirs
            alone to see.
          </DialogDescription>
        </DialogHeader>
        <Form action="/offers" className="grid min-w-0 gap-5">
          <Field label="Whose email">
            {(id) => <Input id={id} name="person" type="email" required autoComplete="off" />}
          </Field>
          <Field label="What should it also do?">
            {(id) => (
              <Textarea
                id={id}
                name="instructions"
                maxLength={4000}
                placeholder="Name the order number in each reply"
              />
            )}
          </Field>
          {[
            { title: "Tools to add", name: "tools", picks: data.tools },
            { title: "Skills to add", name: "skills", picks: data.skills },
          ].map(
            (one) =>
              one.picks.length > 0 && (
                <details key={one.name} className="-mx-6">
                  <summary className="cursor-pointer px-6 py-1 text-sm font-medium">
                    {one.title}
                  </summary>
                  <div className="max-h-64 overflow-auto pt-2">
                    <Picks name={one.name} picks={one.picks} may />
                  </div>
                </details>
              )
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button disabled={busy}>See it in full</Button>
          </DialogFooter>
        </Form>
      </DialogContent>
    </Dialog>
  )
}

function NewAgent({ data }: { data: Agents }) {
  const { busy } = useRouter()
  const [open, setOpen] = React.useState(Boolean(data.problem))
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button className="max-md:w-full">
          <PlusIcon />
          New agent
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>New agent</DialogTitle>
          <DialogDescription>It starts with no tools. You add them on its page.</DialogDescription>
        </DialogHeader>
        <Form action="/agents" done="Agent created" className="grid gap-5">
          {data.problem && <Problem isInCard>{data.problem}</Problem>}
          <Field label="Name">
            {(id) => (
              <Input
                id={id}
                name="name"
                defaultValue={data.name}
                placeholder="late-orders"
                required
                maxLength={30}
                autoComplete="off"
              />
            )}
          </Field>
          <Field label="What should it do?">
            {(id) => (
              <Textarea
                id={id}
                name="instructions"
                defaultValue={data.instructions}
                className="max-h-72 min-h-28"
                required
                maxLength={8000}
                placeholder="List orders that are more than two days late, with the customer of each"
              />
            )}
          </Field>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button disabled={busy}>Create it</Button>
          </DialogFooter>
        </Form>
      </DialogContent>
    </Dialog>
  )
}
