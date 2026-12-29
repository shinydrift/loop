import * as React from "react"
import {
  BotIcon,
  ChevronRightIcon,
  CircleAlertIcon,
  HourglassIcon,
  type LucideIcon,
  SparklesIcon,
  SquareIcon,
  ThumbsDownIcon,
  UserIcon,
  WrenchIcon,
} from "lucide-react"

import { Form } from "@/components/form"
import { Markdown } from "@/components/markdown"
import { OutcomeBadge, PageHead, Said } from "@/components/parts"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Textarea } from "@/components/ui/textarea"
import { useRouter } from "@/lib/router"
import type { Conversation, Step } from "@/lib/types"
import { cn } from "@/lib/utils"

const KINDS: Record<Step["kind"], { icon: LucideIcon; bar: string }> = {
  model: { icon: SparklesIcon, bar: "bg-chart-1" },
  tool: { icon: WrenchIcon, bar: "bg-chart-4" },
  agent: { icon: BotIcon, bar: "bg-chart-5" },
  wait: { icon: HourglassIcon, bar: "bg-chart-3/60" },
  problem: { icon: CircleAlertIcon, bar: "bg-chart-2" },
}

export function ConversationPage({ data }: { data: Conversation }) {
  const { turn } = data
  const { busy } = useRouter()
  return (
    <>
      <PageHead
        title={turn.title}
        above={{ title: "Conversations", path: "/conversations" }}
        actions={
          data.is_running && (
            <Form action={`/conversations/${turn.thread}`} hidden={{ run: turn.id }} done="Stopped">
              <Button variant="outline" size="sm" disabled={busy}>
                <SquareIcon />
                Stop
              </Button>
            </Form>
          )
        }
      >
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          <OutcomeBadge outcome={turn.outcome} />
          <span>
            {turn.agent} for {turn.person ?? "the team"}
          </span>
          <span>
            {turn.began}, {turn.at}
          </span>
        </span>
      </PageHead>
      <div className="grid items-start gap-3 md:gap-4 xl:grid-cols-2">
        <Messages data={data} />
        <Steps data={data} />
      </div>
    </>
  )
}

function Messages({ data }: { data: Conversation }) {
  return (
    <section aria-label="What was said" className="grid min-w-0 gap-3 md:gap-4">
      {data.has_more && (
        <p className="px-2 text-sm text-muted-foreground">
          Only the newest {data.turns.length} messages are shown.
        </p>
      )}
      {data.turns.map((one) => {
        const isChosen = one.id === data.turn.id
        return (
          <Card
            key={one.id}
            aria-current={isChosen || undefined}
            className={cn("gap-5 py-5", isChosen && data.turns.length > 1 && "ring-2 ring-ring/60")}
          >
            <Message icon={UserIcon} who={one.person ?? "The team"} at={one.at}>
              {one.asked ? (
                <Words isText={one.asked_is_text} hasLinks={one.has_links} text={one.asked} />
              ) : (
                <Faint>Deleted, as it is old</Faint>
              )}
            </Message>
            <Message icon={BotIcon} who={one.agent} isAgent>
              {one.answer ? (
                <Words isText={one.answer_is_text} hasLinks={one.has_links} text={one.answer} />
              ) : (
                <Faint>No answer</Faint>
              )}
            </Message>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-t px-5 pt-4 text-xs text-muted-foreground">
              <OutcomeBadge outcome={one.outcome} />
              <span className="tabular-nums">
                {one.time && `${one.time}, `}
                {one.cost}
              </span>
              <BadAnswer key={one.bad} turn={one} />
              {!isChosen && (
                <a
                  href={`/conversations/${one.thread}?run=${one.id}`}
                  className="font-medium text-foreground underline-offset-4 hover:underline max-md:py-2"
                >
                  Show its steps
                </a>
              )}
            </div>
          </Card>
        )
      })}
    </section>
  )
}

/** Says what was wrong with an answer, and makes a test of it. */
function BadAnswer({ turn }: { turn: Conversation["turns"][number] }) {
  const { busy } = useRouter()
  const [isOpen, setOpen] = React.useState(false)
  if (!turn.answer || turn.outcome === "In progress" || turn.outcome.startsWith("Waiting")) {
    return <span className="ml-auto" />
  }
  return (
    <>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        className="ml-auto text-xs"
        onClick={() => setOpen(true)}
      >
        <ThumbsDownIcon />
        {turn.bad ? "You marked it as bad" : "Not a good answer"}
      </Button>
      <Dialog open={isOpen} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>What was wrong with it?</DialogTitle>
            <DialogDescription>
              Admins see what you write.
              {turn.can_test &&
                " With a test of it, you see whether a change puts it right, and whether it stays right."}
            </DialogDescription>
          </DialogHeader>
          <Form
            action="/evals/bad"
            hidden={{ thread: turn.thread, run: turn.id }}
            onDone={() => setOpen(false)}
            className="grid gap-4"
          >
            <Textarea
              name="note"
              aria-label="What was wrong"
              required
              maxLength={1000}
              defaultValue={turn.bad}
              placeholder="It promised a delivery date that nobody gave."
            />
            <DialogFooter>
              <Button
                name="do"
                value="mark"
                variant={turn.can_test ? "outline" : "default"}
                disabled={busy}
                data-done="Marked"
              >
                Only mark it
              </Button>
              {turn.can_test && (
                <Button name="do" value="test" disabled={busy}>
                  Make a test
                </Button>
              )}
            </DialogFooter>
          </Form>
        </DialogContent>
      </Dialog>
    </>
  )
}

function Faint({ children }: { children: React.ReactNode }) {
  return <Said className="text-muted-foreground italic">{children}</Said>
}

function Words({ text, isText, hasLinks }: { text: string; isText: boolean; hasLinks: boolean }) {
  return isText ? <Said>{text}</Said> : <Markdown text={text} hasLinks={hasLinks} />
}

function Message({
  icon: Icon,
  who,
  at,
  isAgent = false,
  children,
}: {
  icon: LucideIcon
  who: string
  at?: string
  isAgent?: boolean
  children: React.ReactNode
}) {
  return (
    <div className="flex min-w-0 gap-3 px-5">
      <div
        className={cn(
          "flex size-7 shrink-0 items-center justify-center rounded-full",
          isAgent ? "bg-primary text-primary-foreground" : "bg-muted"
        )}
      >
        <Icon className="size-4" />
      </div>
      <div className="min-w-0 flex-1 space-y-1 pt-0.5">
        <div className="flex flex-wrap items-baseline gap-x-2 text-sm">
          <span className="font-medium break-all">{who}</span>
          {at && <span className="text-xs text-muted-foreground">{at}</span>}
        </div>
        {children}
      </div>
    </div>
  )
}

function Steps({ data }: { data: Conversation }) {
  const { turn, steps } = data
  const [chosen, setChosen] = React.useState<number | null>(data.chosen)
  return (
    <Card className="gap-4 overflow-hidden pb-0 xl:sticky xl:top-3" aria-label="What happened">
      <CardHeader>
        <CardTitle>What happened</CardTitle>
        <CardDescription>
          {steps.length
            ? `${turn.time || "0.0 s"} of work, ${turn.cost}` +
              (data.waited && `. Waiting for a person: ${data.waited}`)
            : turn.outcome === "In progress"
              ? "It has not begun yet."
              : "Its steps were deleted, as it is old."}
        </CardDescription>
        {steps.length > 0 && (
          <div className="flex flex-wrap gap-4 pt-1 text-xs">
            {(["model", "tool", "agent"] as const).map((kind) => (
              <span key={kind} className="flex items-center gap-1.5 capitalize">
                <span className={cn("size-2 rounded-[2px]", KINDS[kind].bar)} />
                {kind}
              </span>
            ))}
          </div>
        )}
      </CardHeader>
      {steps.length > 0 && (
        <CardContent className="divide-y border-t px-0 xl:max-h-[calc(100svh-9rem)] xl:overflow-y-auto">
          {steps.map((step, index) => (
            <StepRow
              key={index}
              step={step}
              isOpen={index === chosen}
              onToggle={() => setChosen(index === chosen ? null : index)}
            />
          ))}
        </CardContent>
      )}
    </Card>
  )
}

function StepRow({
  step,
  isOpen,
  onToggle,
}: {
  step: Step
  isOpen: boolean
  onToggle: () => void
}) {
  const id = React.useId()
  const { icon: Icon, bar } = KINDS[step.kind]
  const isBad = step.failed || step.kind === "problem"
  return (
    <div className={cn(isOpen && "bg-muted/50")}>
      <button
        type="button"
        aria-expanded={isOpen}
        aria-controls={id}
        onClick={onToggle}
        className="flex min-h-11 w-full items-center gap-2 px-4 py-2 text-left text-sm transition-colors outline-none hover:bg-muted/50 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
      >
        <ChevronRightIcon
          className={cn(
            "size-4 shrink-0 text-muted-foreground transition-transform",
            isOpen && "rotate-90"
          )}
        />
        <span
          className="flex min-w-0 flex-1 items-center gap-2"
          style={{ paddingLeft: `${step.depth * 16}px` }}
        >
          <Icon
            className={cn("size-4 shrink-0 text-muted-foreground", isBad && "text-destructive")}
          />
          <span
            className={cn(
              "truncate",
              step.kind === "agent" && "font-medium",
              isBad && "text-destructive"
            )}
          >
            {step.kind === "agent" ? `Asked ${step.name}` : step.name}
          </span>
        </span>
        <span aria-hidden className="relative h-2 w-14 shrink-0 rounded-full bg-muted sm:w-40">
          {step.kind !== "problem" && (
            <span
              className={cn("absolute inset-y-0 min-w-1 rounded-full", bar)}
              style={{ left: `${step.left}%`, width: `${step.width}%` }}
            />
          )}
        </span>
        <span className="w-16 shrink-0 text-right text-xs whitespace-nowrap text-muted-foreground tabular-nums">
          {step.kind !== "problem" && step.time}
        </span>
      </button>
      {isOpen && (
        <dl id={id} className="grid gap-3 px-4 pt-1 pb-4 sm:pl-10">
          {step.facts.map((fact, index) => (
            <div key={index} className="min-w-0">
              <dt className="mb-1 text-xs font-medium text-muted-foreground">{fact.what}</dt>
              <dd
                tabIndex={fact.text.length > 600 ? 0 : undefined}
                className="max-h-72 overflow-auto border-l-2 pl-3 font-mono text-xs leading-relaxed break-words whitespace-pre-wrap"
              >
                {fact.text}
              </dd>
            </div>
          ))}
          {step.kind !== "problem" && (
            <div className="text-xs text-muted-foreground">
              <dt className="inline">{step.kind === "wait" ? "Waited " : "Took "}</dt>
              <dd className="inline text-foreground tabular-nums">
                {step.time}
                {step.is_open && " so far"}
              </dd>
            </div>
          )}
        </dl>
      )}
    </div>
  )
}
