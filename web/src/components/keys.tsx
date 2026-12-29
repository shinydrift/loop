import { KeyRoundIcon, Trash2Icon } from "lucide-react"

import { Choose, Field, Form } from "@/components/form"
import { Nothing } from "@/components/parts"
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

const HERE = "/settings?tab=you"

export function Keys({ data }: { data: Settings }) {
  const { busy } = useRouter()
  return (
    <Card className="gap-4 overflow-hidden pb-0 lg:col-span-2">
      <CardHeader>
        <CardTitle>API keys</CardTitle>
        <CardDescription>
          For scripts and other apps that work with loop as you. Remove a key and it stops at once.
        </CardDescription>
      </CardHeader>
      {data.new_key && (
        <CardContent>
          <Field
            label="Your new key"
            hint="Copy it now. loop does not keep it, so nobody can show it to you again."
          >
            {(id) => (
              <Input
                id={id}
                readOnly
                value={data.new_key}
                className="font-mono"
                onFocus={(event) => event.target.select()}
              />
            )}
          </Field>
        </CardContent>
      )}
      <CardContent className="border-t px-0">
        {data.keys.length ? (
          <ul className="divide-y">
            {data.keys.map((one) => (
              <li key={one.id} className="flex items-center gap-4 px-6 py-3 text-sm">
                <div className="min-w-0 flex-1 break-words">
                  {one.name}
                  <div className="text-xs text-muted-foreground">
                    {one.read_only ? "Only reads" : "Does all that you may do"}. Works until{" "}
                    {one.expires_at}.{" "}
                    {one.last_used_at ? `Last used: ${one.last_used_at}` : "Not used yet"}
                  </div>
                </div>
                <Form action={HERE} hidden={{ do: "remove_key", id: one.id }} done="Removed">
                  <Button
                    variant="ghost"
                    size="icon"
                    disabled={busy}
                    aria-label={`Remove the key: ${one.name}`}
                  >
                    <Trash2Icon />
                  </Button>
                </Form>
              </li>
            ))}
          </ul>
        ) : (
          <Nothing icon={KeyRoundIcon} title="No keys yet" />
        )}
      </CardContent>
      <CardFooter className="border-t bg-muted/40 py-4 [.border-t]:pt-4">
        <Form
          key={data.new_key}
          action={HERE}
          hidden={{ do: "add_key" }}
          done="Made. Copy it now"
          className="flex w-full flex-wrap items-end gap-3"
        >
          <Field label="What it is for" className="flex-1 basis-56">
            {(id) => (
              <Input
                id={id}
                name="name"
                required
                maxLength={60}
                className="bg-background"
                autoComplete="off"
              />
            )}
          </Field>
          <Field label="It may">
            {(id) => (
              <Choose
                id={id}
                name="may"
                value="read"
                className="bg-background"
                options={[
                  { value: "read", label: "Only read" },
                  { value: "all", label: "Do all that you may do" },
                ]}
              />
            )}
          </Field>
          <Field label="It works for">
            {(id) => (
              <Choose
                id={id}
                name="days"
                value="90"
                className="bg-background"
                options={data.key_days.map((days) => ({
                  value: String(days),
                  label: days === 365 ? "A year" : `${days} days`,
                }))}
              />
            )}
          </Field>
          <Button disabled={busy}>Make a key</Button>
        </Form>
      </CardFooter>
    </Card>
  )
}
