import { ArrowRightIcon, CheckIcon, InboxIcon, XIcon } from "lucide-react"

import { AgentName } from "@/components/agent"
import { Form } from "@/components/form"
import { Nothing, PageHead, Said } from "@/components/parts"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { useRouter } from "@/lib/router"
import type { Waiting } from "@/lib/types"

export function WaitingPage({ data }: { data: Waiting }) {
  const { busy } = useRouter()
  const isEmpty = !data.asked.length && !data.wants.length && !data.offer
  return (
    <>
      <PageHead title="Waiting for you">
        What agents may do only once you say yes. You can answer here or in Slack, and the first
        answer counts.
      </PageHead>
      {isEmpty && (
        <Card className="py-0">
          <Nothing icon={InboxIcon} title="Nothing is waiting for an answer" />
        </Card>
      )}
      {data.asked.map((one) => (
        <Card key={one.id} className="gap-4">
          <CardHeader>
            <CardTitle className="leading-snug break-words">
              <AgentName name={one.agent} />: {one.question}
            </CardTitle>
            <CardDescription>{one.at}</CardDescription>
          </CardHeader>
          <CardContent className="grid gap-3">
            <Said className="max-h-[50svh] overflow-auto border-l-2 pl-4">{one.text}</Said>
            <a
              href={one.link}
              className="inline-flex w-fit items-center gap-1 text-sm font-medium underline-offset-4 hover:underline max-md:py-2"
            >
              Open the conversation
              <ArrowRightIcon className="size-4" />
            </a>
          </CardContent>
          <CardFooter>
            <Answer hidden={{ run: one.run, id: one.id }} busy={busy} />
          </CardFooter>
        </Card>
      ))}
      {data.offer && (
        <Card className="gap-4">
          <CardHeader>
            <CardTitle>An admin suggests a change to the agent for your email</CardTitle>
          </CardHeader>
          <CardContent>
            <Said className="max-h-[50svh] overflow-auto border-l-2 pl-4">{data.offer.text}</Said>
          </CardContent>
          <CardFooter>
            <Answer hidden={{ do: "offer", seen: data.offer.seen }} busy={busy} />
          </CardFooter>
        </Card>
      )}
      {data.wants.map((one) => (
        <Card key={one.name} className="gap-4">
          <CardHeader>
            <CardTitle>{one.name} would like to run as you</CardTitle>
            <CardDescription>
              {one.saved_by} set it up. It would run by itself with your access.
            </CardDescription>
          </CardHeader>
          <CardFooter>
            <Form
              action={`/agents/${one.name}`}
              hidden={{ version: one.version }}
              className="flex flex-wrap gap-2"
            >
              <Button name="do" value="agree" disabled={busy}>
                See what it does
              </Button>
              <Button name="do" value="disagree" variant="outline" disabled={busy}>
                No
              </Button>
            </Form>
          </CardFooter>
        </Card>
      ))}
    </>
  )
}

function Answer({ hidden, busy }: { hidden: Record<string, string>; busy: boolean }) {
  return (
    <Form action="/waiting" hidden={hidden} className="flex flex-wrap gap-2">
      <Button name="answer" value="approve" disabled={busy} data-done="Approved">
        <CheckIcon />
        Approve
      </Button>
      <Button name="answer" value="decline" variant="outline" disabled={busy} data-done="Declined">
        <XIcon />
        Decline
      </Button>
    </Form>
  )
}
