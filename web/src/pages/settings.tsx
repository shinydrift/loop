import { AutoForm } from "@/components/auto-form"
import { ModelChoice } from "@/components/model-choice"
import { Field, Form } from "@/components/form"
import { Keys } from "@/components/keys"
import { Booked, Notes } from "@/components/notes"
import { Picks } from "@/components/picks"
import { PageHead, Said } from "@/components/parts"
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { useRouter } from "@/lib/router"
import type { Settings } from "@/lib/types"

export function SettingsPage({ data, isAdmin }: { data: Settings; isAdmin: boolean }) {
  const { visit } = useRouter()
  return (
    <Tabs
      value={data.tab}
      onValueChange={(tab) =>
        visit(tab === "you" ? "/settings?tab=you" : "/settings", { stay: true })
      }
      className="gap-3 md:gap-4"
    >
      <PageHead
        title="Settings"
        below={
          <TabsList className="max-sm:w-full">
            <TabsTrigger value="team">For everyone</TabsTrigger>
            <TabsTrigger value="you">For you</TabsTrigger>
          </TabsList>
        }
      >
        {data.tab === "you"
          ? "Your notes, booked work and API keys. Nobody else sees them."
          : `What counts for everyone who uses loop. ${isAdmin ? "Changes save by themselves." : "Only admins change it."}`}
      </PageHead>
      <TabsContent
        value="team"
        className="grid items-start gap-3 md:gap-4 lg:grid-cols-[minmax(0,1fr)_22rem]"
      >
        <Itself data={data} may={isAdmin} />
        <div className="grid min-w-0 gap-3 md:gap-4">
          <Limits data={data} may={isAdmin} />
          <Model data={data} />
        </div>
      </TabsContent>
      <TabsContent value="you" className="grid items-start gap-3 md:gap-4 lg:grid-cols-2">
        <Notes data={data} />
        <Booked data={data} />
        <Keys data={data} />
      </TabsContent>
    </Tabs>
  )
}

function Itself({ data, may }: { data: Settings; may: boolean }) {
  const parts = (
    <>
      <Card>
        <CardHeader>
          <CardTitle id="wishes">What loop should always do</CardTitle>
          <CardDescription>
            Goes along with every message to loop itself, for everyone. What is only needed at times
            belongs in a skill.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {may ? (
            <Textarea
              name="wishes"
              aria-labelledby="wishes"
              maxLength={4000}
              className="max-h-[60svh] min-h-40 leading-relaxed"
              defaultValue={data.wishes}
              placeholder="Answer in British English"
            />
          ) : (
            <Said>{data.wishes || "Nothing yet"}</Said>
          )}
        </CardContent>
      </Card>
      {data.skills.length > 0 && (
        <Card className="gap-4 overflow-hidden pb-0">
          <CardHeader>
            <CardTitle>Skills of loop itself</CardTitle>
          </CardHeader>
          <Picks name="skills" picks={data.skills} may={may} />
        </Card>
      )}
    </>
  )
  if (!may) return <div className="grid min-w-0 gap-3 md:gap-4">{parts}</div>
  return (
    <AutoForm
      action="/settings"
      hidden={{ do: "loop", seen: data.seen.loop }}
      className="grid min-w-0 gap-3 md:gap-4"
    >
      {parts}
    </AutoForm>
  )
}

function Limits({ data, may }: { data: Settings; may: boolean }) {
  const { busy } = useRouter()
  const isChanged = data.limits.some((one) => one.now !== one.default)
  return (
    <Card>
      <CardHeader>
        <CardTitle>Spending limits</CardTitle>
        <CardDescription>In US dollars. A day ends at midnight UTC.</CardDescription>
      </CardHeader>
      <CardContent>
        {may ? (
          <AutoForm
            action="/settings"
            hidden={{ do: "limits", seen: data.seen.limits }}
            className="grid grid-cols-2 gap-4"
          >
            {data.limits.map((one) => (
              <Field
                key={one.name}
                label={LABELS[one.name] ?? one.name}
                hint={one.now === one.default ? undefined : `${one.default} in the settings`}
              >
                {(id) => (
                  <Input
                    id={id}
                    name={one.name}
                    title={`For ${one.what}`}
                    inputMode="decimal"
                    required
                    maxLength={10}
                    defaultValue={one.now.slice(1)}
                    autoComplete="off"
                  />
                )}
              </Field>
            ))}
          </AutoForm>
        ) : (
          <dl className="grid grid-cols-2 gap-4 text-sm">
            {data.limits.map((one) => (
              <div key={one.name}>
                <dt className="text-muted-foreground">{LABELS[one.name] ?? one.name}</dt>
                <dd className="font-medium tabular-nums">{one.now}</dd>
              </div>
            ))}
          </dl>
        )}
      </CardContent>
      {may && isChanged && (
        <CardFooter>
          <Form action="/settings" hidden={{ do: "reset" }}>
            <Button variant="outline" size="sm" disabled={busy}>
              Reset them
            </Button>
          </Form>
        </CardFooter>
      )}
    </Card>
  )
}

const LABELS: Record<string, string> = {
  run: "One run",
  day: "All in a day",
  person: "One person a day",
  strangers: "Emails and pull requests a day",
}

function Model({ data }: { data: Settings }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Model of loop itself</CardTitle>
        <CardDescription>
          Agents have the one in the server's settings, or their own on their page.
        </CardDescription>
      </CardHeader>
      <CardContent className="min-w-0">
        {data.models.length ? (
          <AutoForm action="/settings" hidden={{ do: "model", seen: data.seen.model }}>
            <ModelChoice data={data} />
          </AutoForm>
        ) : (
          <span className="font-mono text-xs break-all">{data.model}</span>
        )}
      </CardContent>
    </Card>
  )
}
