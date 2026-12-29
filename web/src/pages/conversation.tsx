import * as React from "react"
import { SquareIcon, ThumbsDownIcon } from "lucide-react"

import { Form } from "@/components/form"
import { OutcomeBadge, PageHead } from "@/components/parts"
import { StepKinds, Steps } from "@/components/steps"
import { Turn } from "@/components/turns"
import { Button } from "@/components/ui/button"
import { Card, CardDescription, CardHeader } from "@/components/ui/card"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { useRouter } from "@/lib/router"
import type { Conversation } from "@/lib/types"

export function ConversationPage({ data }: { data: Conversation }) {
  const { turn, steps } = data
  const { busy } = useRouter()
  const [tab, setTab] = React.useState("said")
  return (
    <Tabs value={tab} onValueChange={setTab} className="gap-3 md:gap-4">
      <PageHead
        title={turn.title}
        above={{ title: "Conversations", path: "/conversations" }}
        below={
          <TabsList className="max-sm:w-full">
            <TabsTrigger value="said">Conversation</TabsTrigger>
            <TabsTrigger value="steps">What happened</TabsTrigger>
          </TabsList>
        }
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
      <TabsContent value="said">
        <Messages data={data} onSteps={() => setTab("steps")} />
      </TabsContent>
      <TabsContent value="steps">
        <Card className="gap-4 overflow-hidden pb-0">
          <CardHeader>
            <CardDescription>
              {steps.length
                ? `${turn.time || "0.0 s"} of work, ${turn.cost}` +
                  (data.waited && `. Waiting for a person: ${data.waited}`)
                : turn.outcome === "In progress"
                  ? "It has not begun yet."
                  : "Its steps were deleted, as it is old."}
              {data.turns.length > 1 &&
                ". This is about one message. Choose another in the conversation."}
            </CardDescription>
            {steps.length > 0 && <StepKinds />}
          </CardHeader>
          {steps.length > 0 ? (
            <Steps key={turn.id} steps={steps} className="border-t" />
          ) : (
            <div className="pb-2" />
          )}
        </Card>
      </TabsContent>
    </Tabs>
  )
}

function Messages({ data, onSteps }: { data: Conversation; onSteps: () => void }) {
  return (
    <Card aria-label="What was said" className="gap-8 px-6">
      {data.has_more && (
        <p className="text-sm text-muted-foreground">
          Only the newest {data.turns.length} messages are shown.
        </p>
      )}
      {data.turns.map((one) => (
        <Turn
          key={one.id}
          who={one.person ?? "The team"}
          at={one.at}
          agent={one.agent}
          asked={{ text: one.asked, isText: one.asked_is_text, hasLinks: one.has_links }}
          missing="Deleted, as it is old"
          answer={{ text: one.answer, isText: one.answer_is_text, hasLinks: one.has_links }}
        >
          <div className="flex min-h-8 flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
            <OutcomeBadge outcome={one.outcome} />
            <span className="tabular-nums">
              {one.time && `${one.time}, `}
              {one.cost}
            </span>
            {/* The page of another message is asked for, and then shows its steps. */}
            <a
              href={`/conversations/${one.thread}?run=${one.id}`}
              onClick={onSteps}
              className="font-medium text-foreground underline-offset-4 hover:underline max-md:py-2"
            >
              What happened
            </a>
            <BadAnswer key={one.bad} turn={one} />
          </div>
        </Turn>
      ))}
    </Card>
  )
}

/** Says what was wrong with an answer, and makes a test of it. */
function BadAnswer({ turn }: { turn: Conversation["turns"][number] }) {
  const { busy } = useRouter()
  const [isOpen, setOpen] = React.useState(false)
  if (!turn.answer || turn.outcome === "In progress" || turn.outcome.startsWith("Waiting")) {
    return null
  }
  return (
    <>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        className="-ml-3 text-xs"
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
