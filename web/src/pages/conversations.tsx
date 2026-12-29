import { MessagesSquareIcon } from "lucide-react"

import { Choose } from "@/components/form"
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

const numbers = "text-right whitespace-nowrap tabular-nums"

export function ConversationsPage({ data, isAdmin }: { data: Conversations; isAdmin: boolean }) {
  const { visit, payload } = useRouter()
  const filter = (show: string, agent: string) => {
    const query = new URLSearchParams()
    if (show !== "all") query.set("show", show)
    if (agent) query.set("agent", agent)
    visit(`/conversations${query.size ? `?${query}` : ""}`, { stay: true })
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
              onValueChange={(show) => filter(show, data.agent)}
            >
              <TabsList aria-label="Which conversations">
                {data.shows.map((one) => (
                  <TabsTrigger key={one.value} value={one.value}>
                    {one.label}
                  </TabsTrigger>
                ))}
              </TabsList>
            </Tabs>
            <Choose
              aria-label="Agent"
              className="max-md:w-full md:ml-auto"
              value={data.agent}
              onChange={(agent) => filter(data.show, agent)}
              options={[
                { value: "", label: "All agents" },
                ...data.agents.map((name) => ({ value: name, label: name })),
              ]}
            />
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
                      <span>
                        {turn.agent}
                        {turn.person && turn.person !== me && ` for ${turn.person}`}, {turn.at}
                      </span>
                    </div>
                  </TableCell>
                  <TableCell className="whitespace-nowrap max-md:hidden">{turn.agent}</TableCell>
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
