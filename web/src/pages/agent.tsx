import * as React from "react"
import {
  ActivityIcon,
  BrainIcon,
  ChevronRightIcon,
  MessagesSquareIcon,
  PauseIcon,
  PlayIcon,
  Trash2Icon,
} from "lucide-react"

import { AgentIcon, LookPicker, UNCHOSEN } from "@/components/agent"
import { Choose, Field, Form } from "@/components/form"
import { Picks } from "@/components/picks"
import { Changes, Nothing, PageHead, Problem, Said } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Input } from "@/components/ui/input"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import { useRouter } from "@/lib/router"
import type { Agent } from "@/lib/types"
import { cn, count } from "@/lib/utils"

const pathOf = (one: Agent) => `/agents/${one.name}`

/** Goes with each change, so that the server knows which version they looked at. */
const change = (one: Agent, what: string) => ({ version: one.version, do: what })

export function AgentPage({ data, isAdmin }: { data: Agent; isAdmin: boolean }) {
  const { visit, busy } = useRouter()
  return (
    <Tabs
      value={data.tab}
      onValueChange={(tab) =>
        visit(tab === "setup" ? pathOf(data) : `${pathOf(data)}?tab=${tab}`, { stay: true })
      }
      className="gap-3 md:gap-4"
    >
      <PageHead
        title={data.name}
        icon={<AgentIcon name={data.name} size="lg" />}
        above={{ title: "Agents", path: "/agents" }}
        below={
          <TabsList className="max-sm:w-full">
            <TabsTrigger value="setup">Setup</TabsTrigger>
            <TabsTrigger value="versions">Versions</TabsTrigger>
            <TabsTrigger value="knows">What it knows</TabsTrigger>
          </TabsList>
        }
        actions={
          <>
            <Button asChild variant="outline" size="sm">
              <a href={`/conversations?${new URLSearchParams({ agent: data.name })}`}>
                <MessagesSquareIcon className="max-sm:hidden" />
                Conversations
              </a>
            </Button>
            <Button asChild variant="outline" size="sm">
              <a href={`/health?${new URLSearchParams({ agent: data.name })}`}>
                <ActivityIcon className="max-sm:hidden" />
                Health
              </a>
            </Button>
            {data.can_change && (
              <Form
                action={pathOf(data)}
                hidden={change(data, data.paused ? "resume" : "pause")}
                done={data.paused ? "It is on again" : "It is paused"}
              >
                <Button variant="outline" size="sm" disabled={busy}>
                  {data.paused ? <PlayIcon /> : <PauseIcon />}
                  {data.paused ? "Resume" : "Pause"}
                </Button>
              </Form>
            )}
          </>
        }
      >
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          <Badge variant={data.paused ? "secondary" : "success"}>
            {data.paused ? "Paused" : "On"}
          </Badge>
          <span>Owned by {data.owner}</span>
          <span>Version {data.versions[0]?.number}</span>
          <span>
            {count(data.runs, "run")}
            {!isAdmin && " for you"} in 7 days,{" "}
            <span className={data.failed ? "text-destructive" : undefined}>
              {data.failed || "none"} failed
            </span>
          </span>
        </span>
      </PageHead>
      {data.trouble && <Problem>{data.trouble}</Problem>}
      {data.problem && <Problem>{data.problem}</Problem>}
      {data.is_for_you && <RunsAsYou data={data} />}
      <TabsContent value={data.tab}>
        {data.tab === "versions" ? (
          <Versions data={data} />
        ) : data.tab === "knows" ? (
          <Knows data={data} />
        ) : (
          <div className="grid items-start gap-3 md:gap-4 lg:grid-cols-[minmax(0,1fr)_18rem] xl:grid-cols-[minmax(0,1fr)_20rem]">
            {/* Another version is another form. Pausing it leaves what they typed as it is. */}
            <Setup
              key={JSON.stringify([
                data.instructions,
                data.tools.map((one) => one.is_on),
                data.skills.map((one) => one.is_on),
                data.days,
                data.time,
                data.timezone,
                data.repositories,
                data.saved_runs_as,
                data.notes,
                data.channel,
              ])}
              data={data}
            />
            <Aside data={data} />
          </div>
        )}
      </TabsContent>
    </Tabs>
  )
}

/** For the person whom somebody else set it to run as. */
function RunsAsYou({ data }: { data: Agent }) {
  const { busy } = useRouter()
  const waits = data.waits_for_you
  return (
    <Card className="flex-row flex-wrap items-center gap-x-6 gap-y-3 px-6 py-4">
      <p className="min-w-0 flex-1 basis-64 text-sm">
        {waits
          ? "Someone wants this agent to run by itself as you, with your access. It does not until you agree."
          : "This agent runs by itself as you, with your access."}
      </p>
      <Form action={pathOf(data)} hidden={{ version: data.version }} className="flex gap-2">
        {waits && (
          <Button name="do" value="agree" size="sm" disabled={busy}>
            See what it does
          </Button>
        )}
        <Button name="do" value="disagree" variant="outline" size="sm" disabled={busy}>
          {waits ? "No" : "Stop that"}
        </Button>
      </Form>
    </Card>
  )
}

function Setup({ data }: { data: Agent }) {
  const { busy } = useRouter()
  const may = data.can_change
  const parts = (
    <>
      <Card>
        <CardHeader>
          <CardTitle id="instructions">Instructions</CardTitle>
        </CardHeader>
        <CardContent>
          {may ? (
            <Textarea
              name="instructions"
              aria-labelledby="instructions"
              className="max-h-[60svh] min-h-52 leading-relaxed"
              maxLength={8000}
              defaultValue={data.instructions}
            />
          ) : (
            <Said>{data.instructions || "None"}</Said>
          )}
        </CardContent>
      </Card>
      <Card className={cn("gap-4 overflow-hidden", data.tools.length > 0 && "pb-0")}>
        <CardHeader>
          <CardTitle>Tools</CardTitle>
          <CardDescription>
            {data.reads_strangers
              ? "Text that strangers wrote starts this agent, so only an admin can give it tools."
              : data.tools.length
                ? "“Others” are all but the person who saved the agent last."
                : "None"}
          </CardDescription>
        </CardHeader>
        {data.tools.length > 0 && <Picks name="tools" picks={data.tools} may={may} />}
      </Card>
      {data.skills.length > 0 && (
        <Card className="gap-4 overflow-hidden pb-0">
          <CardHeader>
            <CardTitle>Skills</CardTitle>
            <CardDescription>Written guides that it reads when it needs them.</CardDescription>
          </CardHeader>
          <Picks name="skills" picks={data.skills} may={may} />
        </Card>
      )}
      {may && <Starts data={data} />}
      {may && <Notes data={data} />}
    </>
  )
  if (!may) return <div className="grid min-w-0 gap-3 md:gap-4">{parts}</div>
  return (
    <Form
      action={pathOf(data)}
      hidden={change(data, "setup")}
      className="grid min-w-0 gap-3 md:gap-4"
    >
      {parts}
      <div className="sticky bottom-4 z-10 flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-card/95 px-4 py-3 shadow-md backdrop-blur">
        <span className="text-sm text-muted-foreground">Nothing is saved yet.</span>
        <Button disabled={busy}>Look at the changes</Button>
      </div>
    </Form>
  )
}

/** What starts it, besides a question, and where its answers then go. */
function Starts({ data }: { data: Agent }) {
  const [days, setDays] = React.useState(data.days)
  const isTimed = !["", "watch", "inbox", "as-it-is"].includes(days)
  return (
    <Card>
      <CardHeader>
        <CardTitle>Runs by itself</CardTitle>
        <CardDescription>
          {days === "watch"
            ? "Each new pull request in these repositories starts it, and it posts its answer in Slack."
            : days === "inbox"
              ? "Each new email to you starts it. It can save a draft reply in Gmail, and never sends one. Only you see this agent."
              : "Everyone can also ask it at any time."}
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-4 sm:grid-cols-3">
        <Field label="When">
          {(id) => (
            <Choose
              id={id}
              name="days"
              className="w-full"
              value={data.days}
              onChange={setDays}
              options={data.all_days}
            />
          )}
        </Field>
        {isTimed && (
          <>
            <Field label="At">
              {(id) => <Input id={id} name="time" type="time" required defaultValue={data.time} />}
            </Field>
            <Field label="Timezone">
              {(id) => (
                <Input id={id} name="timezone" defaultValue={data.timezone} autoComplete="off" />
              )}
            </Field>
          </>
        )}
        {days === "watch" && (
          <Field
            label="Repositories"
            hint="One on each line, as owner/name. It reads them with the GitHub access of whoever it runs as."
            className="sm:col-span-2"
          >
            {(id) => (
              <Textarea
                id={id}
                name="repositories"
                required
                defaultValue={data.repositories}
                placeholder="acme/shop"
              />
            )}
          </Field>
        )}
        {days !== "" && days !== "inbox" && (
          <div className="grid gap-4 sm:col-span-3 sm:grid-cols-2">
            <Field
              label="Answers go to"
              hint={
                data.places.length
                  ? "These are the places in Slack where you wrote to loop."
                  : "Write to loop in Slack once, so that it knows where answers can go."
              }
            >
              {(id) =>
                data.places.length ? (
                  <Choose
                    id={id}
                    name="channel"
                    className="w-full"
                    value={data.channel || data.places[0].value}
                    options={data.places}
                  />
                ) : (
                  <Input id={id} disabled placeholder="No place yet" />
                )
              }
            </Field>
            <Field
              label="Runs as"
              hint="It uses this person's access. Anyone but you has to agree first."
            >
              {(id) => (
                <Input
                  id={id}
                  name="runs_as"
                  type="email"
                  defaultValue={data.saved_runs_as}
                  autoComplete="off"
                />
              )}
            </Field>
          </div>
        )}
      </CardContent>
    </Card>
  )
}

/** Whether it is told what loop remembers about a person. */
function Notes({ data }: { data: Agent }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle id="notes">Notes about a person</CardTitle>
        <CardDescription>
          What loop remembers about whoever it works for. Keep them from an agent that searches the
          web.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <Choose
          name="notes"
          aria-labelledby="notes"
          value={data.notes}
          options={[
            { value: "yes", label: "It can see them" },
            { value: "no", label: "It never sees them" },
          ]}
        />
      </CardContent>
    </Card>
  )
}

function Aside({ data }: { data: Agent }) {
  const { busy } = useRouter()
  const facts = [
    ["Starts with", data.starts],
    ...(data.runs_as ? [["Works as", data.runs_as]] : []),
  ]
  return (
    <div className="grid min-w-0 gap-3 md:gap-4">
      <Card className="gap-4">
        <CardHeader>
          <CardTitle>How it works</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-4 text-sm">
          <dl className="grid gap-4">
            {facts.map(([name, text]) => (
              <div key={name} className="min-w-0">
                <dt className="text-muted-foreground">{name}</dt>
                <dd className="break-words">{text}</dd>
              </div>
            ))}
          </dl>
          {!data.runs_as && !data.watches_inbox && (
            <p className="text-muted-foreground">
              It works for whoever asks, with that person's own access.
            </p>
          )}
        </CardContent>
      </Card>
      {data.can_change && <LookCard data={data} />}
      <Card className="gap-4">
        <CardHeader>
          <CardTitle>Model</CardTitle>
          {!data.models.length && <CardDescription>Only admins can change it.</CardDescription>}
        </CardHeader>
        <CardContent className="min-w-0">
          {data.models.length ? (
            <Form action={pathOf(data)} hidden={change(data, "model")} className="grid gap-3">
              <Choose
                name="model"
                aria-label="Model"
                className="w-full"
                value={data.own_model}
                options={[
                  { value: "", label: `As in the settings: ${data.default_model}` },
                  ...data.models.map((model) => ({ value: model, label: model })),
                ]}
              />
              <Button variant="outline" disabled={busy}>
                See what it costs
              </Button>
            </Form>
          ) : (
            <span className="font-mono text-xs break-all">{data.full_model}</span>
          )}
        </CardContent>
      </Card>
      {data.can_change && (
        <Card className="gap-4">
          <CardHeader>
            <CardTitle>{data.watches_inbox ? "Name" : "Name and owner"}</CardTitle>
          </CardHeader>
          <CardContent className="grid gap-4">
            <Form
              action={pathOf(data)}
              hidden={change(data, "rename")}
              done="Renamed"
              className="flex items-end gap-2"
            >
              <Field label="Name" className="flex-1">
                {(id) => (
                  <Input
                    id={id}
                    name="name"
                    required
                    maxLength={30}
                    defaultValue={data.name}
                    autoComplete="off"
                  />
                )}
              </Field>
              <Button variant="outline" disabled={busy}>
                Rename
              </Button>
            </Form>
            {!data.watches_inbox && (
              <Form
                action={pathOf(data)}
                hidden={change(data, "owner")}
                className="flex items-end gap-2"
              >
                <Field label="Owner" className="flex-1">
                  {(id) => (
                    <Input
                      id={id}
                      name="owner"
                      type="email"
                      required
                      defaultValue={data.owner}
                      autoComplete="off"
                    />
                  )}
                </Field>
                <Button variant="outline" disabled={busy}>
                  Hand over
                </Button>
              </Form>
            )}
          </CardContent>
        </Card>
      )}
      {data.can_change && (
        <Form action={pathOf(data)} hidden={change(data, "remove")}>
          <Button
            variant="ghost"
            className="w-full text-destructive hover:bg-destructive/10 hover:text-destructive"
            disabled={busy}
          >
            <Trash2Icon />
            Remove this agent
          </Button>
        </Form>
      )}
    </div>
  )
}

/** Only for the pages. It changes nothing that the agent does. */
function LookCard({ data }: { data: Agent }) {
  const { payload, busy } = useRouter()
  const now = payload.visitor?.looks[data.name] ?? UNCHOSEN
  const [look, setLook] = React.useState(now)
  const isSame = look.icon === now.icon && look.color === now.color
  return (
    <Card className="gap-4">
      <CardHeader className="flex items-center justify-between gap-3">
        <CardTitle>Icon and color</CardTitle>
        <AgentIcon name={data.name} look={look} size="lg" className="-my-2" />
      </CardHeader>
      <CardContent>
        <Form
          action={pathOf(data)}
          hidden={change(data, "look")}
          done="Icon and color saved"
          className="grid gap-4"
        >
          <LookPicker look={look} onChange={setLook} />
          <Button variant="outline" disabled={busy || isSame}>
            Save icon and color
          </Button>
        </Form>
      </CardContent>
    </Card>
  )
}

function Versions({ data }: { data: Agent }) {
  const { busy } = useRouter()
  return (
    <Card className="gap-0 overflow-hidden py-0">
      <ol className="divide-y">
        {data.versions.map((version, index) => (
          <li key={version.number} className="flex flex-wrap items-start gap-x-6 gap-y-3 px-6 py-4">
            <div className="min-w-0 flex-1 basis-64 space-y-1 text-sm">
              <div className="flex items-center gap-2 font-medium">
                Version {version.number}
                {index === 0 && <Badge variant="info">In use</Badge>}
              </div>
              <div className="break-words">{version.what}</div>
              <div className="text-xs break-words text-muted-foreground">
                {version.saved_by}, {version.at}
              </div>
              {version.changes.length > 0 && (
                <Collapsible>
                  <CollapsibleTrigger className="group flex items-center gap-1 py-1 text-xs font-medium underline-offset-4 hover:underline max-md:py-3">
                    <ChevronRightIcon className="size-3.5 transition-transform group-data-[state=open]:rotate-90" />
                    What changed
                  </CollapsibleTrigger>
                  <CollapsibleContent className="pt-2">
                    <Changes changes={version.changes} />
                  </CollapsibleContent>
                </Collapsible>
              )}
            </div>
            {index > 0 && data.can_change && (
              <Form
                action={pathOf(data)}
                hidden={{ ...change(data, "restore"), number: String(version.number) }}
              >
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  aria-label={`Go back to version ${version.number}`}
                >
                  Go back to this
                </Button>
              </Form>
            )}
          </li>
        ))}
      </ol>
    </Card>
  )
}

function Knows({ data }: { data: Agent }) {
  const { busy } = useRouter()
  if (!data.keeps_knowledge) {
    return (
      <Card className="py-0">
        <Nothing icon={BrainIcon} title="Agents cannot keep knowledge on this server" />
      </Card>
    )
  }
  if (!data.knows) {
    return <Problem>What it knows could not be loaded right now. Try again later.</Problem>
  }
  const canTeach = data.uses_knowledge && data.can_change
  return (
    <Card className="gap-4 overflow-hidden pb-0">
      <CardHeader>
        <CardTitle>What it knows</CardTitle>
        <CardDescription>Everyone who asks this agent gets answers based on these.</CardDescription>
      </CardHeader>
      <CardContent className="border-t px-0">
        {data.knows.length ? (
          <ul className="divide-y">
            {data.knows.map((entry) => (
              <li key={entry.text} className="flex items-center gap-4 px-6 py-3 text-sm">
                <div className="min-w-0 flex-1 break-words">
                  {entry.text}
                  <div className="text-xs text-muted-foreground">
                    Told by {entry.added_by}, {entry.added_at}
                  </div>
                </div>
                {data.can_change && (
                  <Form
                    action={pathOf(data)}
                    hidden={{ ...change(data, "unteach"), text: entry.text }}
                    done="Removed"
                  >
                    <Button
                      variant="ghost"
                      size="icon"
                      disabled={busy}
                      aria-label={`Remove: ${entry.text}`}
                    >
                      <Trash2Icon />
                    </Button>
                  </Form>
                )}
              </li>
            ))}
          </ul>
        ) : (
          <Nothing icon={BrainIcon} title="It has learned nothing yet" />
        )}
      </CardContent>
      {!data.uses_knowledge && (
        <CardFooter className="border-t py-4 text-sm text-muted-foreground [.border-t]:pt-4">
          It does not use this now. For that, it needs the tool “Keep knowledge”, under Setup.
        </CardFooter>
      )}
      {canTeach && (
        <CardFooter className="border-t bg-muted/40 py-4 [.border-t]:pt-4">
          <Form
            // Empty again once it is added, and as it was after a problem.
            key={`${data.knows.length} ${data.text}`}
            action={pathOf(data)}
            hidden={change(data, "teach")}
            done="Added"
            className="flex w-full flex-wrap items-end gap-3"
          >
            <Field label="One fact or rule" className="flex-1 basis-64">
              {(id) => (
                <Input
                  id={id}
                  name="text"
                  className="bg-background"
                  defaultValue={data.text}
                  maxLength={500}
                  required
                  autoComplete="off"
                />
              )}
            </Field>
            <Button disabled={busy}>Add it</Button>
          </Form>
        </CardFooter>
      )}
    </Card>
  )
}
