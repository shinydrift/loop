import type { ComponentType } from "react"
import {
  ArrowRightIcon,
  BotIcon,
  BrainIcon,
  CheckIcon,
  GraduationCapIcon,
  InboxIcon,
  StickyNoteIcon,
  XIcon,
} from "lucide-react"

import { Form } from "@/components/form"
import { LoopIcon } from "@/components/logo"
import { ListCard, Nothing, PageHead, Problem, Said } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "@/components/ui/card"
import { useRouter } from "@/lib/router"
import type { Suggestion, Suggestions } from "@/lib/types"

const BECAME: Record<string, { text: string; variant: "success" | "secondary" | "destructive" }> = {
  declined: { text: "Declined", variant: "secondary" },
  expired: { text: "No answer, so nothing changed", variant: "secondary" },
  approved: { text: "Approved, being saved", variant: "success" },
  saving: { text: "Approved, being saved", variant: "success" },
  saved: { text: "Approved and saved", variant: "success" },
  failed: { text: "Approved, but not saved", variant: "destructive" },
}

const ICONS: Record<string, ComponentType<{ className?: string }>> = {
  note: StickyNoteIcon,
  agent: BotIcon,
  skill: GraduationCapIcon,
  loop: LoopIcon,
  knowledge: BrainIcon,
}

export function SuggestionsPage({ data, isAdmin }: { data: Suggestions; isAdmin: boolean }) {
  const { busy } = useRouter()
  return (
    <>
      <PageHead title="Suggestions">
        At night, loop reads what you wrote to it that day and suggests what could be better.
        Nothing changes until you approve it, here or in Slack. After {data.days} days without an
        answer, a suggestion is dropped.
      </PageHead>
      <section className="grid gap-3">
        <h2 className="flex items-center gap-2 px-2 pt-2 font-semibold">
          Waiting for you
          {data.waiting.length > 0 && <Badge variant="warning">{data.waiting.length}</Badge>}
        </h2>
        {data.waiting.map((one) => (
          <Card key={one.id} className="gap-4">
            <About one={one} />
            <CardFooter>
              <Form action="/suggestions" hidden={{ id: one.id }} className="flex flex-wrap gap-2">
                <Button name="answer" value="approve" disabled={busy} data-done="Approved">
                  <CheckIcon />
                  Approve
                </Button>
                <Button
                  name="answer"
                  value="decline"
                  variant="outline"
                  disabled={busy}
                  data-done="Declined"
                >
                  <XIcon />
                  Decline
                </Button>
              </Form>
            </CardFooter>
          </Card>
        ))}
        {!data.waiting.length && (
          <Card className="py-0">
            <Nothing icon={InboxIcon} title="Nothing is waiting for an answer" />
          </Card>
        )}
      </section>
      <section className="grid gap-3">
        <h2 className="px-2 pt-2 font-semibold">Decided</h2>
        {data.decided.map((one) => (
          <Card key={one.id} className="gap-4">
            <About one={one} />
          </Card>
        ))}
        {!data.decided.length && <p className="px-2 text-sm text-muted-foreground">None yet.</p>}
      </section>
      {isAdmin && (
        <ListCard
          title="What people ran into"
          about="When something shared does not work well for someone, loop notes it here without their name, and suggests a change to admins."
        >
          {data.findings.length ? (
            <ul className="divide-y">
              {data.findings.map((one, index) => (
                <li key={index} className="px-6 py-4 text-sm">
                  <div className="flex flex-wrap items-baseline gap-x-2">
                    <span className="font-medium">{one.about}</span>
                    <span className="text-xs text-muted-foreground">{one.at}</span>
                  </div>
                  <Said>{one.text}</Said>
                </li>
              ))}
            </ul>
          ) : (
            <p className="p-8 text-center text-sm text-muted-foreground">Nothing yet.</p>
          )}
        </ListCard>
      )}
    </>
  )
}

function About({ one }: { one: Suggestion }) {
  const Icon = ICONS[one.kind] ?? LoopIcon
  const became = BECAME[one.status]
  return (
    <>
      <CardHeader className="flex items-start gap-3">
        <div className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-muted">
          <Icon className="size-4" />
        </div>
        <div className="flex min-w-0 flex-1 flex-wrap items-start justify-between gap-2">
          <div className="min-w-0 space-y-1.5">
            <CardTitle className="leading-snug break-words">{one.title}</CardTitle>
            <div className="text-xs text-muted-foreground">
              Suggested: {one.at}
              {one.decided_at && `. Decided: ${one.decided_at}`}
            </div>
          </div>
          {became && <Badge variant={became.variant}>{became.text}</Badge>}
        </div>
      </CardHeader>
      <CardContent className="grid gap-3 text-sm">
        <Said className="max-h-96 overflow-auto border-l-2 pl-4">{one.shown}</Said>
        <p className="break-words">
          <span className="font-medium">Why:</span> {one.why}
        </p>
        {one.link ? (
          <a
            href={one.link}
            className="inline-flex w-fit items-center gap-1 font-medium underline-offset-4 hover:underline max-md:py-2"
          >
            Open the message behind it
            <ArrowRightIcon className="size-4" />
          </a>
        ) : (
          one.is_from_team && (
            <p className="text-muted-foreground">It comes from what people ran into.</p>
          )
        )}
        {one.result && <Problem isInCard>{one.result}</Problem>}
      </CardContent>
    </>
  )
}
