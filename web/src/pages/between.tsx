import { ArrowRightIcon, WaypointsIcon } from "lucide-react"

import { Choose } from "@/components/form"
import { ListCard, Nothing, OutcomeBadge, PageHead, Pager, Said } from "@/components/parts"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader } from "@/components/ui/card"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { useRouter } from "@/lib/router"
import type { Between } from "@/lib/types"
import { cn } from "@/lib/utils"

const numbers = "text-right tabular-nums"

export function BetweenPage({ data, isAdmin }: { data: Between; isAdmin: boolean }) {
  const { visit } = useRouter()
  return (
    <>
      <PageHead
        title="Between agents"
        actions={
          <Choose
            aria-label="Agent asked"
            className="max-md:w-full"
            value={data.agent}
            onChange={(agent) =>
              visit(agent ? `/between?${new URLSearchParams({ agent })}` : "/between", {
                stay: true,
              })
            }
            options={[
              { value: "", label: "All agents" },
              ...data.agents.map((name) => ({ value: name, label: name })),
            ]}
          />
        }
      >
        What loop passes on to other agents, and what they answer.
        {!isAdmin && " These are the questions that were passed on for you."}
      </PageHead>

      <ListCard
        title="Who asked whom"
        about={`Last ${data.days} days. Times leave out waiting for a person.`}
      >
        {data.pairs.length ? (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Agents</TableHead>
                <TableHead className={numbers}>Times</TableHead>
                <TableHead className={numbers}>Failed</TableHead>
                <TableHead className={cn(numbers, "max-sm:hidden")}>Typical time</TableHead>
                <TableHead className={cn(numbers, "max-sm:hidden")}>Spent</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.pairs.map((pair) => (
                <TableRow key={`${pair.asker} ${pair.agent}`}>
                  <TableCell>
                    <Pair {...pair} />
                  </TableCell>
                  <TableCell className={numbers}>{pair.times.toLocaleString("en-US")}</TableCell>
                  <TableCell className={cn(numbers, pair.failed && "font-medium text-destructive")}>
                    {pair.failed}
                  </TableCell>
                  <TableCell className={cn(numbers, "max-sm:hidden")}>{pair.typical}</TableCell>
                  <TableCell className={cn(numbers, "max-sm:hidden")}>{pair.cost}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        ) : (
          <p className="p-8 text-center text-sm text-muted-foreground">
            No agent asked another one in this time.
          </p>
        )}
      </ListCard>

      <section className="grid gap-3">
        <h2 className="px-2 pt-2 font-semibold">What they passed on</h2>
        {data.asked.map((one, index) => (
          <Card key={index} className="gap-4 py-5">
            <CardHeader className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0 space-y-1 text-sm">
                <Pair {...one} />
                <div className="text-xs break-words text-muted-foreground">
                  {one.person && `For ${one.person}. `}
                  {one.at}. {one.time && `${one.time}, `}
                  {one.cost}
                </div>
              </div>
              <OutcomeBadge outcome={one.outcome} />
            </CardHeader>
            <CardContent className="grid gap-x-8 gap-y-4 lg:grid-cols-2">
              {[
                ["Question", one.question],
                ["Answer", one.answer],
              ].map(([name, text]) => (
                <div key={name} className="min-w-0">
                  <div className="mb-1 text-xs font-medium text-muted-foreground">{name}</div>
                  <Said
                    className={cn(
                      "max-h-64 overflow-auto",
                      name === "Answer" && one.outcome === "Failed" && "text-destructive"
                    )}
                  >
                    {text}
                  </Said>
                </div>
              ))}
              <div>
                <Button asChild variant="outline" size="sm">
                  <a href={one.link}>
                    Open the conversation
                    <ArrowRightIcon />
                  </a>
                </Button>
              </div>
            </CardContent>
          </Card>
        ))}
        {!data.asked.length && (
          <Card className="py-0">
            <Nothing icon={WaypointsIcon} title="Nothing here yet">
              When loop passes a question on to one of your agents, it shows up here with the
              answer.
            </Nothing>
          </Card>
        )}
      </section>
      <Pager newest={data.newest} more={data.more} />
    </>
  )
}

function Pair({ asker, agent }: { asker: string; agent: string }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-x-2">
      <span className="text-muted-foreground">{asker}</span>
      <ArrowRightIcon aria-label="asked" className="size-3.5 text-muted-foreground" />
      <span className="font-medium break-all">{agent}</span>
    </span>
  )
}
