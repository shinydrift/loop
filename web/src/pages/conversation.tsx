import * as React from "react"
import { DownloadIcon, SquareIcon, ThumbsDownIcon } from "lucide-react"

import { AgentName } from "@/components/agent"
import { Form } from "@/components/form"
import { OutcomeBadge, PageHead } from "@/components/parts"
import { WhatHappened } from "@/components/steps"
import { AnsweredBy, Turn } from "@/components/turns"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Textarea } from "@/components/ui/textarea"
import { ask, LOST, useRouter } from "@/lib/router"
import type { Conversation, GivenFile } from "@/lib/types"

export function ConversationPage({ data }: { data: Conversation }) {
  const { turn, turns } = data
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
          <span className="flex min-w-0 flex-wrap items-center gap-x-1.5">
            <AgentName name={turn.agent} />
            for {turn.person ?? "the team"}
          </span>
          <span>
            {turn.began}, {turn.at}
          </span>
        </span>
      </PageHead>
      <Card aria-label="What was said" className="gap-10 px-6">
        {data.has_more && (
          <p className="text-sm text-muted-foreground">
            Only the newest {turns.length} messages are shown.
          </p>
        )}
        {turns.map((one) => (
          <Message key={one.id} one={one} data={data} />
        ))}
      </Card>
    </>
  )
}

type One = Conversation["turns"][number]
type Kept = Pick<Conversation, "steps" | "waited">

function Message({ one, data }: { one: One; data: Conversation }) {
  const place = React.useRef<HTMLElement>(null)
  // A link can be about one of many messages. Going back leaves the page where it was.
  React.useEffect(() => {
    const asked = new URLSearchParams(location.search).get("run")
    if (asked === one.id && one.id !== data.turns[0].id && !history.state?.scroll) {
      place.current?.scrollIntoView()
    }
  }, [one.id, data.turns])
  return (
    <Turn
      ref={place}
      className="scroll-mt-20"
      who={one.person ?? "The team"}
      at={one.at}
      asked={{ text: one.asked, isText: one.asked_is_text, hasLinks: one.has_links }}
      missing="Deleted, as it is old"
      answer={{ text: one.answer, isText: one.answer_is_text, hasLinks: one.has_links }}
    >
      <Files files={one.files} isSafe={one.has_links} />
      {/* What was loaded before it went on is out of date. */}
      <StepsOf
        key={one.outcome}
        one={one}
        kept={one.id === data.turn.id ? data : null}
        actions={<BadAnswer key={one.bad} turn={one} />}
      />
    </Turn>
  )
}

/** What came with an answer, to download. */
function Files({ files, isSafe }: { files: GivenFile[]; isSafe: boolean }) {
  if (!files.length) return null
  return (
    <div className="grid gap-1.5 py-1">
      <ul aria-label="Files" className="flex flex-wrap gap-2">
        {files.map((file) => (
          <li key={file.id} className="max-w-full min-w-0">
            <Button variant="outline" size="sm" className="max-w-full" asChild>
              {/* In a tab of its own, as the pages here are loaded without leaving this one. */}
              <a href={`/files/${file.id}`} target="_blank" rel="noreferrer" download={file.name}>
                <DownloadIcon />
                <span className="truncate">{file.name}</span>
                <span className="font-normal text-muted-foreground">{file.size}</span>
              </a>
            </Button>
          </li>
        ))}
      </ul>
      {!isSafe && (
        <p className="text-xs text-muted-foreground">
          The agent read what others wrote, so open files with care.
        </p>
      )}
    </div>
  )
}

/** The page has the steps of one message. Those of the others are loaded once somebody looks. */
function StepsOf({
  one,
  kept,
  actions,
}: {
  one: One
  kept: Kept | null
  actions: React.ReactNode
}) {
  const [loaded, setLoaded] = React.useState<Kept | null>(null)
  const [problem, setProblem] = React.useState("")
  const got = kept ?? loaded
  const load = async () => {
    if (got) return
    setProblem("")
    try {
      const page = await ask(`/conversations/${one.thread}?run=${one.id}`)
      if (page?.payload.page === "conversation") setLoaded(page.payload.data)
      else setProblem(LOST)
    } catch {
      setProblem(LOST)
    }
  }
  const none =
    one.outcome === "In progress"
      ? "It has not begun yet."
      : "The steps were deleted, as it is old."
  return (
    <WhatHappened
      about={[one.time, one.cost].filter(Boolean).join(", ")}
      steps={got?.steps}
      note={
        problem ||
        (got && !got.steps.length ? none : got?.waited && `Waited for a person: ${got.waited}`) ||
        undefined
      }
      actions={actions}
      end={
        <AnsweredBy agent={one.agent} at={one.answered_at}>
          {one.outcome !== "Done" && <OutcomeBadge outcome={one.outcome} />}
        </AnsweredBy>
      }
      onOpen={() => void load()}
    />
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
        className="-mx-2 px-2 text-xs has-[>svg]:px-2"
        onClick={() => setOpen(true)}
      >
        <ThumbsDownIcon />
        <span className={turn.bad ? undefined : "max-sm:sr-only"}>
          {turn.bad ? "You marked it as bad" : "Not a good answer"}
        </span>
      </Button>
      <Dialog open={isOpen} onOpenChange={setOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>What was wrong with it?</DialogTitle>
            <DialogDescription>
              Admins see what you write.
              {turn.can_test &&
                " A test asks the same again and checks that this does not happen any more."}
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
                <Button
                  name="do"
                  value="test"
                  disabled={busy}
                  data-done="Test added. Take out what is private."
                >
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
