import { CalendarClockIcon, StickyNoteIcon, Trash2Icon } from "lucide-react"

import { Field, Form } from "@/components/form"
import { ListCard, Nothing } from "@/components/parts"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { useRouter } from "@/lib/router"
import type { Settings } from "@/lib/types"

export function Notes({ data }: { data: Settings }) {
  const { busy } = useRouter()
  return (
    <Card className="gap-4 overflow-hidden pb-0">
      <CardHeader>
        <CardTitle>What loop remembers about you</CardTitle>
        <CardDescription>Only you see this.</CardDescription>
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
                <Form action="/notes" hidden={{ do: "forget", id: one.id }} done="Forgotten">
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
          action="/notes"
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

export function Booked({ data }: { data: Settings }) {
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
              <Form action="/notes" hidden={{ do: "cancel", id: one.id }} done="Cancelled">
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
