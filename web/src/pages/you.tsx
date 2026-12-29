import * as React from "react"
import { CalendarClockIcon, StickyNoteIcon, Trash2Icon } from "lucide-react"

import { Field, Form } from "@/components/form"
import { ListCard, Nothing, PageHead, Problem } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { useRouter } from "@/lib/router"
import type { Account, You } from "@/lib/types"

export function YouPage({ data }: { data: You }) {
  return (
    <>
      <PageHead title="Accounts and notes">
        Only you see this page. Agents use your accounts only when they work for you.
      </PageHead>
      {data.code && <Code code={data.code} />}
      <ListCard title="Your accounts">
        <ul className="divide-y">
          {data.accounts.map((one) => (
            <AccountRow key={one.service} one={one} />
          ))}
        </ul>
      </ListCard>
      <div className="grid items-start gap-3 md:gap-4 lg:grid-cols-2">
        <Notes data={data} />
        <Booked data={data} />
      </div>
    </>
  )
}

/** What to type in at GitHub. loop asks there meanwhile, so this asks loop. */
function Code({ code }: { code: NonNullable<You["code"]> }) {
  const { refresh } = useRouter()
  React.useEffect(() => {
    if (code.problem) return
    const timer = setInterval(refresh, 4000)
    return () => clearInterval(timer)
  }, [code.problem, refresh])
  if (code.problem) return <Problem>{code.problem}</Problem>
  return (
    <Card>
      <CardHeader>
        <CardTitle>Enter this code at GitHub</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-wrap items-center gap-x-6 gap-y-3">
        <span className="font-mono text-2xl font-semibold tracking-widest select-all">
          {code.code}
        </span>
        <Button asChild>
          <a href={code.url} target="_blank" rel="noreferrer">
            Open GitHub
          </a>
        </Button>
        <p className="basis-full text-sm text-muted-foreground">
          It works for {code.minutes} minutes. Do not share it. This page notices once you are done.
        </p>
      </CardContent>
    </Card>
  )
}

function AccountRow({ one }: { one: Account }) {
  const { busy } = useRouter()
  const asksKey = one.how === "key" && !one.connected_at
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-3 px-6 py-4 text-sm">
      <div className="min-w-0 flex-1 basis-56 break-words">
        <span className="font-medium">{one.name}</span>
        <div className="break-words text-muted-foreground">{one.about}</div>
        {one.connected_at && (
          <div className="text-xs text-muted-foreground">
            {one.account && `${one.account}, `}since {one.connected_at}
          </div>
        )}
        {one.problem && <div className="text-xs text-muted-foreground">{one.problem}</div>}
      </div>
      {one.connected_at && <Badge variant="success">Connected</Badge>}
      {!one.problem && (
        <Form
          key={one.connected_at}
          action="/you"
          hidden={{ service: one.service }}
          className="flex gap-2 max-sm:w-full"
        >
          {asksKey && (
            <Input
              name="secret"
              type="password"
              aria-label={`Your key for ${one.name}`}
              placeholder="Your key"
              required
              autoComplete="off"
              className="w-48 max-sm:flex-1"
            />
          )}
          <Button
            name="do"
            value={one.connected_at ? "disconnect" : asksKey ? "key" : "connect"}
            data-done={one.connected_at ? "Disconnected" : asksKey ? "Connected" : undefined}
            variant="outline"
            size="sm"
            className="h-9"
            aria-label={`${one.connected_at ? "Disconnect" : "Connect"} ${one.name}`}
            disabled={busy}
          >
            {one.connected_at ? "Disconnect" : "Connect"}
          </Button>
        </Form>
      )}
    </li>
  )
}

function Notes({ data }: { data: You }) {
  const { busy } = useRouter()
  return (
    <Card className="gap-4 overflow-hidden pb-0">
      <CardHeader>
        <CardTitle>What loop remembers about you</CardTitle>
      </CardHeader>
      <CardContent className="border-t px-0">
        {data.notes.length ? (
          <ul className="divide-y">
            {data.notes.map((one) => (
              <li key={one.id} className="flex items-center gap-4 px-6 py-3 text-sm">
                <div className="min-w-0 flex-1 break-words">
                  {one.text}
                  <div className="text-xs text-muted-foreground">
                    {one.is_learned ? "Learned from your emails" : "You said so"}, {one.at}
                  </div>
                </div>
                <Form action="/you" hidden={{ do: "forget", id: one.id }} done="Forgotten">
                  <Button
                    variant="ghost"
                    size="icon"
                    disabled={busy}
                    aria-label={`Forget: ${one.text}`}
                  >
                    <Trash2Icon />
                  </Button>
                </Form>
              </li>
            ))}
          </ul>
        ) : (
          <Nothing icon={StickyNoteIcon} title="No notes yet" />
        )}
      </CardContent>
      <CardFooter className="border-t bg-muted/40 py-4 [.border-t]:pt-4">
        <Form
          key={data.notes.length}
          action="/you"
          hidden={{ do: "note" }}
          done="Noted"
          className="flex w-full flex-wrap items-end gap-3"
        >
          <Field label="One thing to remember" className="flex-1 basis-56">
            {(id) => (
              <Input
                id={id}
                name="text"
                required
                maxLength={500}
                className="bg-background"
                autoComplete="off"
              />
            )}
          </Field>
          <Button disabled={busy}>Add it</Button>
        </Form>
      </CardFooter>
    </Card>
  )
}

function Booked({ data }: { data: You }) {
  const { busy } = useRouter()
  return (
    <ListCard
      title="Work you booked"
      about="Reminders and follow-ups that you asked loop for in Slack. New ones are booked there, as the answer comes in the same conversation."
    >
      {data.booked.length ? (
        <ul className="divide-y">
          {data.booked.map((one) => (
            <li key={one.id} className="flex items-center gap-4 px-6 py-3 text-sm">
              <div className="min-w-0 flex-1 break-words">
                {one.task}
                <div className="text-xs text-muted-foreground">
                  Next: {one.next_at}
                  {one.repeats && `. ${one.repeats}`}
                </div>
              </div>
              <Form action="/you" hidden={{ do: "cancel", id: one.id }} done="Cancelled">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  aria-label={`Cancel: ${one.task}`}
                >
                  Cancel
                </Button>
              </Form>
            </li>
          ))}
        </ul>
      ) : (
        <Nothing icon={CalendarClockIcon} title="Nothing is booked" />
      )}
    </ListCard>
  )
}
