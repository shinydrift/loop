import { MessagesSquareIcon } from "lucide-react"

import { AgentIcon, AgentName } from "@/components/agent"
import { Nothing, OutcomeBadge, PageHead, Pager } from "@/components/parts"
import { Card } from "@/components/ui/card"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useRouter } from "@/lib/router"
import type { Conversations } from "@/lib/types"
import { cn } from "@/lib/utils"

const numbers = "text-right whitespace-nowrap tabular-nums"

export function ConversationsPage({ data, isAdmin }: { data: Conversations; isAdmin: boolean }) {
  const { visit, payload } = useRouter()
  const linkTo = (show: string, agent: string) => {
    const query = new URLSearchParams()
    if (show !== "all") query.set("show", show)
    if (agent) query.set("agent", agent)
    return `/conversations${query.size ? `?${query}` : ""}`
  }
  const me = payload.visitor?.person
  return (
    <>
      <PageHead
        title="Conversations"
        below={
          <>
            <Tabs
              className="max-w-full overflow-x-auto"
              value={data.show}
              onValueChange={(show) => visit(linkTo(show, data.agent), { stay: true })}
            >
              <TabsList aria-label="Which conversations">
                {data.shows.map((one) => (
                  <TabsTrigger key={one.value} value={one.value}>
                    {one.label}
                  </TabsTrigger>
                ))}
              </TabsList>
            </Tabs>
            {data.agents.length > 1 && <Agents data={data} linkTo={linkTo} />}
          </>
        }
      >
        {isAdmin
          ? "Admins can read every conversation and email draft. Everyone else sees only their own."
          : "What you asked loop and its agents, and what they did."}
        {data.keep_days > 0 && ` What was written is deleted after ${data.keep_days} days.`}
      </PageHead>
      <Card className="gap-0 overflow-hidden py-0">
        {data.turns.length ? (
          <Table>
            <TableHeader className="bg-muted/50 max-md:hidden">
              <TableRow>
                <TableHead>Conversation</TableHead>
                <TableHead>Agent</TableHead>
                <TableHead className="max-lg:hidden">For</TableHead>
                <TableHead>Outcome</TableHead>
                <TableHead className={`${numbers} max-xl:hidden`}>Time</TableHead>
                <TableHead className={`${numbers} max-lg:hidden`}>Spent</TableHead>
                <TableHead className={numbers}>Last</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.turns.map((turn) => (
                <TableRow key={turn.id} className="relative">
                  <TableCell className="w-full max-w-0 py-3.5">
                    <a
                      href={`/conversations/${turn.thread}`}
                      className="line-clamp-2 font-medium break-words underline-offset-4 outline-none after:absolute after:inset-0 hover:underline focus-visible:after:ring-2 focus-visible:after:ring-ring focus-visible:after:ring-inset md:line-clamp-1"
                    >
                      {turn.title}
                    </a>
                    <div className="mt-0.5 truncate text-xs text-muted-foreground max-md:hidden">
                      {turn.began}
                    </div>
                    <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground md:hidden">
                      <OutcomeBadge outcome={turn.outcome} />
                      <AgentName name={turn.agent} />
                      <span>
                        {turn.person && turn.person !== me && `for ${turn.person}, `}
                        {turn.at}
                      </span>
                    </div>
                  </TableCell>
                  <TableCell className="whitespace-nowrap max-md:hidden">
                    <AgentName name={turn.agent} />
                  </TableCell>
                  <TableCell className="max-w-48 truncate text-muted-foreground max-lg:hidden">
                    {turn.person ?? "The team"}
                  </TableCell>
                  <TableCell className="max-md:hidden">
                    <OutcomeBadge outcome={turn.outcome} />
                  </TableCell>
                  <TableCell className={`${numbers} max-xl:hidden`}>{turn.time}</TableCell>
                  <TableCell className={`${numbers} max-lg:hidden`}>{turn.cost}</TableCell>
                  <TableCell className={`${numbers} text-muted-foreground max-md:hidden`}>
                    {turn.at}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        ) : (
          <Nothing icon={MessagesSquareIcon} title="No conversations fit this">
            Try all agents, or all outcomes.
          </Nothing>
        )}
      </Card>
      <div className="flex flex-wrap items-center justify-between gap-3 px-2">
        <p className="text-xs text-muted-foreground">
          Outcome, time and cost are those of the last message in each.
        </p>
        <Pager newest={data.newest} more={data.more} />
      </div>
    </>
  )
}

/** All at first, and then each agent. On a phone they stay in one line that can be swiped. */
function Agents({
  data,
  linkTo,
}: {
  data: Conversations
  linkTo: (show: string, agent: string) => string
}) {
  // One that was removed can still be in a link.
  const names = data.agents.includes(data.agent) ? data.agents : [...data.agents, data.agent]
  return (
    <nav
      aria-label="Agent"
      className="-mx-5 flex w-[calc(100%+2.5rem)] gap-2 overflow-x-auto px-5 py-0.5 md:mx-0 md:w-full md:flex-wrap md:px-0"
    >
      {["", ...names.filter(Boolean)].map((name) => {
        const isOn = name === data.agent
        return (
          <a
            key={name}
            href={linkTo(data.show, name)}
            data-stay
            aria-current={isOn ? "true" : undefined}
            className={cn(
              "flex h-8 shrink-0 items-center gap-1.5 rounded-full border px-3 text-xs font-medium whitespace-nowrap transition-colors outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring max-md:h-10",
              name && "pl-1.5",
              isOn && "border-foreground bg-accent"
            )}
          >
            {name && <AgentIcon name={name} className="rounded-full" />}
            {name || "All"}
          </a>
        )
      })}
    </nav>
  )
}
