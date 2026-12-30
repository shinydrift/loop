import * as React from "react"
import {
  ActivityIcon,
  BrainIcon,
  ChevronRightIcon,
  FlaskConicalIcon,
  MessagesSquareIcon,
  PauseIcon,
  PencilIcon,
  PlayIcon,
  PlusIcon,
  Trash2Icon,
} from "lucide-react"

import { AgentIcon, LookPicker, UNCHOSEN } from "@/components/agent"
import { AutoForm, useEdited } from "@/components/auto-form"
import { Choose, Field, Form } from "@/components/form"
import { ModelChoice } from "@/components/model-choice"
import { Picks } from "@/components/picks"
import { Changes, Nothing, PageHead, Problem, Said } from "@/components/parts"
import { SectionBar, SectionPart } from "@/components/sections"
import { Triggers } from "@/components/triggers"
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
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Textarea } from "@/components/ui/textarea"
import { useRouter } from "@/lib/router"
import type { Agent, TestSummary } from "@/lib/types"
import { cn, count } from "@/lib/utils"
import { newTest, RunTests, testsOf } from "@/pages/evals"
import { GOAL_EXAMPLE } from "@/pages/goals"

const pathOf = (one: Agent) => `/agents/${one.name}`

/** Goes with each change, so that the server knows which version they looked at. */
const change = (one: Agent, what: string) => ({ version: one.version, do: what })

/** One part of what makes a version. Each saves by itself, whatever is wrong with another. */
function Part({ data, part, children }: { data: Agent; part: string; children: React.ReactNode }) {
  return (
    <AutoForm action={pathOf(data)} hidden={{ ...change(data, "setup"), part }}>
      {children}
    </AutoForm>
  )
}

export function AgentPage({ data, isAdmin }: { data: Agent; isAdmin: boolean }) {
  const { busy } = useRouter()
  const may = data.can_change
  const sections = [
    { id: "settings", title: "Settings" },
    { id: "instructions", title: "Instructions" },
    { id: "tools", title: "Tools" },
    ...(data.skills.length ? [{ id: "skills", title: "Skills" }] : []),
    ...(data.tests
      ? [
          { id: "goals", title: "Goals" },
          { id: "tests", title: "Tests" },
        ]
      : []),
    { id: "versions", title: "Versions" },
    { id: "knows", title: "What it knows" },
  ]
  // Next to what it is about, as the page is long.
  const problem = (tab: string) =>
    data.problem && data.tab === tab ? <InView text={data.problem} /> : null
  return (
    <>
      <PageHead
        title={data.name}
        edit={may && <Name data={data} />}
        icon={may ? <LookButton data={data} /> : <AgentIcon name={data.name} size="lg" />}
        above={{ title: "Agents", path: "/agents" }}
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
            {may && (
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
          {may && <span>Changes save by themselves</span>}
        </span>
      </PageHead>
      <SectionBar sections={sections} first={data.tab === "setup" ? undefined : data.tab} />
      {data.trouble && <Problem>{data.trouble}</Problem>}
      {problem("setup")}
      {data.is_for_you && <RunsAsYou data={data} />}
      <SectionPart id="settings">
        <Settings data={data} isAdmin={isAdmin} />
      </SectionPart>
      <SectionPart id="instructions">
        <Card>
          <CardHeader>
            <CardTitle id="instructions-title">Instructions</CardTitle>
          </CardHeader>
          <CardContent>
            {may ? (
              <Part data={data} part="instructions">
                <Textarea
                  name="instructions"
                  aria-labelledby="instructions-title"
                  className="max-h-[60svh] min-h-52 leading-relaxed"
                  maxLength={8000}
                  defaultValue={data.instructions}
                />
              </Part>
            ) : (
              <Said>{data.instructions || "None"}</Said>
            )}
          </CardContent>
        </Card>
      </SectionPart>
      <SectionPart id="tools">
        <Card className={cn("gap-4 overflow-hidden", data.tools.length > 0 && "pb-0")}>
          <CardHeader>
            <CardTitle>Tools</CardTitle>
            <CardDescription>
              {data.reads_strangers
                ? "Text that strangers wrote starts this agent, so only an admin can give it tools."
                : data.tools.length
                  ? "When someone else uses this agent, it asks them before it uses their accounts or notes."
                  : "None"}
            </CardDescription>
            {data.warning && (
              <Said className="text-amber-700 dark:text-amber-400">{data.warning}</Said>
            )}
          </CardHeader>
          {data.tools.length > 0 && (
            <Part data={data} part="tools">
              <Picks name="tools" picks={data.tools} may={may} />
            </Part>
          )}
        </Card>
      </SectionPart>
      {data.skills.length > 0 && (
        <SectionPart id="skills">
          <Card className="gap-4 overflow-hidden pb-0">
            <CardHeader>
              <CardTitle>Skills</CardTitle>
              <CardDescription>Written guides that it reads when it needs them.</CardDescription>
            </CardHeader>
            <Part data={data} part="skills">
              <Picks name="skills" picks={data.skills} may={may} />
            </Part>
          </Card>
        </SectionPart>
      )}
      {data.tests && (
        <>
          <SectionPart id="goals" className="grid gap-3 md:gap-4">
            {problem("goals")}
            <Goals data={data} />
          </SectionPart>
          <SectionPart id="tests">
            <Tests agent={data.name} one={data.tests} isOn={data.can_test} />
          </SectionPart>
        </>
      )}
      <SectionPart id="versions" className="grid gap-3 md:gap-4">
        {problem("versions")}
        <Versions data={data} />
      </SectionPart>
      <SectionPart id="knows" className="grid gap-3 md:gap-4">
        {problem("knows")}
        <Knows data={data} />
      </SectionPart>
    </>
  )
}

/** What went wrong with something that they did further down on the page. */
function InView({ text }: { text: string }) {
  const place = React.useRef<HTMLDivElement>(null)
  React.useEffect(() => place.current?.scrollIntoView({ block: "center" }), [text])
  return (
    <div ref={place}>
      <Problem>{text}</Problem>
    </div>
  )
}

/** Its name, to change right where it is. */
function Name({ data }: { data: Agent }) {
  const [name, setName] = React.useState(data.name)
  return (
    <AutoForm action={pathOf(data)} hidden={change(data, "rename")} className="min-w-0">
      <span className="relative -ml-1.5 grid max-w-full items-center text-xl font-semibold tracking-tight">
        {/* As wide as the name in it. */}
        <span
          aria-hidden
          className="invisible col-start-1 row-start-1 min-w-24 overflow-hidden border border-transparent py-0.5 pr-8 pl-1.5 whitespace-pre"
        >
          {name}
        </span>
        <input
          name="name"
          size={1}
          aria-label="Name of the agent"
          title="Change the name"
          required
          maxLength={30}
          value={name}
          onChange={(event) => setName(event.target.value)}
          autoComplete="off"
          spellCheck={false}
          onKeyDown={(event) => {
            if (event.key === "Enter") event.currentTarget.blur()
          }}
          className="col-start-1 row-start-1 w-full min-w-0 rounded-md border border-transparent bg-transparent py-0.5 pr-7 pl-1.5 tracking-tight transition-colors outline-none hover:border-input focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50"
        />
        <PencilIcon className="pointer-events-none absolute right-2 size-3.5 text-muted-foreground" />
      </span>
    </AutoForm>
  )
}

/** Only for the pages. It changes nothing that the agent does. */
function LookButton({ data }: { data: Agent }) {
  const { payload } = useRouter()
  const [look, setLook] = React.useState(payload.visitor?.looks[data.name] ?? UNCHOSEN)
  return (
    <AutoForm action={pathOf(data)} hidden={change(data, "look")} className="flex">
      <input type="hidden" name="icon" value={look.icon} />
      <input type="hidden" name="color" value={look.color} />
      <Popover>
        <PopoverTrigger
          type="button"
          aria-label="Change icon and color"
          title="Change icon and color"
          className="cursor-pointer rounded-lg transition-shadow outline-none hover:ring-2 hover:ring-border focus-visible:ring-[3px] focus-visible:ring-ring/50 data-[state=open]:ring-2 data-[state=open]:ring-border"
        >
          <AgentIcon name={data.name} look={look} size="lg" />
        </PopoverTrigger>
        <PopoverContent align="start" className="grid w-80 max-w-[calc(100vw-1.5rem)] gap-4">
          <Looks look={look} onChange={setLook} />
        </PopoverContent>
      </Popover>
    </AutoForm>
  )
}

function Looks({ look, onChange }: React.ComponentProps<typeof LookPicker>) {
  const edited = useEdited()
  return (
    <LookPicker
      look={look}
      onChange={(next) => {
        onChange(next)
        edited?.("now")
      }}
    />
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

function Settings({ data, isAdmin }: { data: Agent; isAdmin: boolean }) {
  const { busy } = useRouter()
  const may = data.can_change
  const toEmail = {
    action: pathOf(data),
    hidden: { ...change(data, "setup"), part: "starts", triggers: "inbox" },
  }
  const triggers = <Triggers data={data} isAdmin={isAdmin} toEmail={toEmail} />
  return (
    <Card className="gap-0 overflow-hidden py-0">
      <CardHeader className="py-5">
        <CardTitle>Settings</CardTitle>
      </CardHeader>
      <CardContent className="divide-y border-t px-0">
        {may ? (
          <Part data={data} part="starts">
            {triggers}
          </Part>
        ) : (
          triggers
        )}
        <Row
          title="Model"
          about={
            data.models.length ? "What you choose counts at once." : "Only admins can change it."
          }
        >
          {data.models.length ? (
            <AutoForm
              action={pathOf(data)}
              hidden={{ ...change(data, "model"), seen: data.full_model }}
              className="max-w-xl"
            >
              <ModelChoice data={data} />
            </AutoForm>
          ) : (
            <span className="font-mono text-xs break-all">{data.full_model}</span>
          )}
        </Row>
        <Row
          title="Notes about a person"
          about="What loop remembers about whoever it works for. Keep them from an agent that searches the web."
        >
          {may ? (
            <Part data={data} part="notes">
              <Choose
                name="notes"
                aria-label="Notes about a person"
                className="w-full max-w-xl"
                value={data.notes}
                options={NOTES}
              />
            </Part>
          ) : (
            <p className="text-sm">{NOTES.find((one) => one.value === data.notes)?.label}</p>
          )}
        </Row>
        {may && !data.watches_inbox && (
          <Row title="Owner" about="Only the owner and admins can change it.">
            <Form
              action={pathOf(data)}
              hidden={change(data, "owner")}
              className="flex max-w-xl gap-2"
            >
              <Input
                name="owner"
                aria-label="Owner"
                type="email"
                required
                defaultValue={data.owner}
                autoComplete="off"
              />
              <Button variant="outline" disabled={busy}>
                Hand over
              </Button>
            </Form>
          </Row>
        )}
        {may && (
          <Row title="Remove" about="It is then gone for everyone.">
            <Form action={pathOf(data)} hidden={change(data, "remove")}>
              <Button
                variant="outline"
                className="text-destructive hover:text-destructive"
                disabled={busy}
              >
                <Trash2Icon />
                Remove this agent
              </Button>
            </Form>
          </Row>
        )}
      </CardContent>
    </Card>
  )
}

const NOTES = [
  { value: "yes", label: "It can see them" },
  { value: "no", label: "It never sees them" },
]

function Row({
  title,
  about,
  children,
}: {
  title: string
  about?: React.ReactNode
  children: React.ReactNode
}) {
  return (
    <div className="grid gap-x-8 gap-y-3 px-6 py-5 lg:grid-cols-[18rem_minmax(0,1fr)]">
      <div className="space-y-1">
        <h3 className="text-sm font-medium">{title}</h3>
        {about && <p className="text-sm text-muted-foreground">{about}</p>}
      </div>
      <div className="min-w-0">{children}</div>
    </div>
  )
}

const stateOf = (rule: string) =>
  rule === "Met" ? "success" : rule === "Missed" ? "destructive" : "secondary"

function Goals({ data }: { data: Agent }) {
  const { busy } = useRouter()
  return (
    <Card className="gap-4 overflow-hidden pb-0">
      <CardHeader>
        <CardTitle>Goals</CardTitle>
        <CardDescription>
          What should be true of its answers. Its tests check them
          {data.reads_answers && ", and once a week a model checks them in real answers"}. The same
          goal can be on for{" "}
          <a href="/goals" className="underline underline-offset-4 hover:text-foreground">
            several agents
          </a>
          .
        </CardDescription>
      </CardHeader>
      {data.goals.length > 0 && (
        <AutoForm
          action={pathOf(data)}
          hidden={{ ...change(data, "goals"), shown: data.goals.map((one) => one.name).join(" ") }}
        >
          <Picks name="goals" picks={data.goals} may badge={stateOf} />
        </AutoForm>
      )}
      <CardFooter className="border-t bg-muted/40 py-4 [.border-t]:pt-4">
        <Form
          // Empty again once it is added, and as it was after a problem.
          key={`${data.goals.length} ${data.text}`}
          action={pathOf(data)}
          hidden={change(data, "goal")}
          done="Goal added"
          className="flex w-full flex-wrap items-end gap-3"
        >
          <Field label="New goal" className="flex-1 basis-64">
            {(id) => (
              <Input
                id={id}
                name="text"
                className="bg-background"
                defaultValue={data.tab === "goals" ? data.text : ""}
                placeholder={GOAL_EXAMPLE}
                maxLength={300}
                required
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

function Tests({ agent, one, isOn }: { agent: string; one: TestSummary; isOn: boolean }) {
  const ran = one.passed + one.failed.length
  return (
    <Card className="flex-row flex-wrap items-center gap-x-6 gap-y-3 px-6 py-5">
      <div className="min-w-0 flex-1 basis-64 space-y-1">
        <CardTitle>Tests</CardTitle>
        <p className="text-sm break-words text-muted-foreground">
          {one.tests ? (
            <>
              <a
                href={testsOf(agent)}
                className="text-foreground underline underline-offset-4 hover:no-underline"
              >
                {count(one.tests, "test")}
              </a>
              {ran > 0
                ? `, ${one.passed} of ${ran} passed the last time, ${one.ran_at}`
                : ", not run yet"}
            </>
          ) : (
            "None yet. A test sends the agent a message and checks its goals in the answer."
          )}
        </p>
        {one.failed.length > 0 && (
          <p className="text-sm break-words">
            <span className="text-destructive">Failed:</span> {one.failed.slice(0, 5).join(", ")}
            {one.failed.length > 5 && ` and ${one.failed.length - 5} more`}
          </p>
        )}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button asChild variant="outline" size="sm">
          <a href={newTest(agent)}>
            <PlusIcon />
            New test
          </a>
        </Button>
        <RunTests agent={agent} one={one} isOn={isOn} />
      </div>
    </Card>
  )
}

function Versions({ data }: { data: Agent }) {
  const { busy } = useRouter()
  const [most, setMost] = React.useState(5)
  const left = data.versions.length - most
  return (
    <Card className="gap-0 overflow-hidden py-0">
      <CardHeader className="border-b py-5 [.border-b]:pb-5">
        <CardTitle>Versions</CardTitle>
        <CardDescription>
          All that one person changes before they leave this page is one version.
        </CardDescription>
      </CardHeader>
      <ol className="divide-y">
        {data.versions.slice(0, most).map((version, index) => (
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
                hidden={{ version: data.version, number: String(version.number) }}
                className="flex flex-wrap gap-2"
              >
                <Button
                  name="try"
                  value="yes"
                  variant="ghost"
                  size="sm"
                  disabled={busy}
                  title="Runs the agent's tests as it is now and as it was then"
                  aria-label={`Test version ${version.number} against the one in use`}
                >
                  <FlaskConicalIcon />
                  Test against now
                </Button>
                <Button
                  name="do"
                  value="restore"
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
      {left > 0 && (
        <div className="border-t px-6 py-3">
          <Button variant="ghost" size="sm" onClick={() => setMost(most + 20)}>
            Show {left > 20 ? "20 older ones" : `${count(left, "older one")}`}
          </Button>
        </div>
      )}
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
          It does not use this now. For that, it needs the tool “Keep knowledge”.
        </CardFooter>
      )}
      {canTeach && (
        <CardFooter className="border-t bg-muted/40 py-4 [.border-t]:pt-4">
          <Form
            // Empty again once it is added, and as it was after a problem.
            key={`${data.knows.length} ${data.tab === "knows" ? data.text : ""}`}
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
                  defaultValue={data.tab === "knows" ? data.text : ""}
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
