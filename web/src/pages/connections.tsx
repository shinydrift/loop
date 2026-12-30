import * as React from "react"
import { PlugIcon, PlusIcon, Trash2Icon, WrenchIcon } from "lucide-react"

import { Accounts } from "@/components/accounts"
import { AutoForm } from "@/components/auto-form"
import { Choose, Field, Form } from "@/components/form"
import { ListCard, Nothing, PageHead, Problem, Said, useFound } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { useRouter } from "@/lib/router"
import type { Connection, Connections } from "@/lib/types"
import { cn, count } from "@/lib/utils"

export function ConnectionsPage({ data, isAdmin }: { data: Connections; isAdmin: boolean }) {
  return (
    <>
      <PageHead title="Tools" actions={isAdmin && <NewConnection />}>
        Everything that agents can use, and your own accounts in other systems.
      </PageHead>
      <Accounts data={data} />
      <ListCard
        title="All tools"
        about="Admins choose how agents may use each one, and can connect more systems, such as Linear."
      >
        {data.connections.length ? (
          <ul className="divide-y">
            {data.connections.map((one) => (
              <li key={one.name} className="relative flex items-start gap-3 px-6 py-4">
                <div className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-muted max-sm:hidden">
                  {one.is_own ? <WrenchIcon className="size-4" /> : <PlugIcon className="size-4" />}
                </div>
                <div className="min-w-0 flex-1 text-sm">
                  <a
                    href={`/connections/${one.name}`}
                    className="font-medium underline-offset-4 after:absolute after:inset-0 hover:underline"
                  >
                    {one.title}
                  </a>
                  {one.group !== one.title && (
                    <span className="text-muted-foreground"> · {one.group}</span>
                  )}
                  <p className="break-words text-muted-foreground">{one.about}</p>
                  <p className="mt-1 text-xs break-words text-muted-foreground">
                    {one.agents.length ? `Used by ${one.agents.join(", ")}` : "No agent has it yet"}
                  </p>
                  {one.changed.length > 0 && (
                    <p className="mt-1 text-xs text-destructive">
                      The service changed {count(one.changed.length, "tool")}, so they are off
                    </p>
                  )}
                </div>
                <Badge variant={one.on && one.is_ready ? "success" : "secondary"}>
                  {!one.is_ready
                    ? "Not set up"
                    : one.on
                      ? `${count(one.on, "tool")} on`
                      : "All tools off"}
                </Badge>
              </li>
            ))}
          </ul>
        ) : (
          <Nothing icon={PlugIcon} title="Nothing is connected yet">
            {isAdmin
              ? "Any system with an MCP server can be connected."
              : "Once an admin connects one, it is here."}
          </Nothing>
        )}
      </ListCard>
    </>
  )
}

function NewConnection() {
  const { busy } = useRouter()
  const [open, setOpen] = React.useState(false)
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button className="max-md:w-full">
          <PlusIcon />
          New connection
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>New connection</DialogTitle>
          <DialogDescription>
            All its tools are off at first. You choose which ones agents may use.
          </DialogDescription>
        </DialogHeader>
        <Form action="/connections" className="grid gap-5">
          <Field label="Name" hint="Lower-case letters and digits.">
            {(id) => (
              <Input
                id={id}
                name="name"
                required
                maxLength={20}
                placeholder="linear"
                autoComplete="off"
              />
            )}
          </Field>
          <Field label="Address of its MCP server" hint="The service's documentation has it.">
            {(id) => (
              <Input
                id={id}
                name="url"
                required
                maxLength={500}
                placeholder="https://mcp.linear.app/mcp"
                autoComplete="off"
              />
            )}
          </Field>
          <Field
            label="Site that its links lead to, if any"
            hint="Links to other sites are taken out of answers. For a search service, * keeps those that it finds."
          >
            {(id) => <Input id={id} name="links_to" placeholder="linear.app" autoComplete="off" />}
          </Field>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setOpen(false)}>
              Cancel
            </Button>
            <Button disabled={busy}>Go on</Button>
          </DialogFooter>
        </Form>
      </DialogContent>
    </Dialog>
  )
}

/** Each tool saves by itself, with what tells the server which text about it was shown here. */
function ToolRow({
  one,
  data,
  isAdmin,
}: {
  one: Connection["tools"][number]
  data: Connection
  isAdmin: boolean
}) {
  const [mode, setMode] = React.useState(one.mode)
  // Nobody chose how it came with loop, so there is nothing to think over yet.
  const isUsual = mode === one.mode && ["", "loop"].includes(one.set_by)
  const warnings = [
    ["at_once", "always"].includes(mode) &&
      !one.only_reads &&
      !data.is_own &&
      data.warnings.at_once,
    mode === "always" && !(data.is_own && one.only_reads) && data.warnings.always,
  ].filter(Boolean)
  return (
    <li className="flex flex-wrap items-start gap-x-4 gap-y-2 px-6 py-3 text-sm">
      <div className="min-w-0 flex-1 basis-64 space-y-1 break-words">
        <span className="font-medium break-all">{one.title}</span>{" "}
        <span className="text-xs break-all text-muted-foreground">{one.name}</span>
        <Said className="text-muted-foreground">{one.about}</Said>
        {isAdmin && one.takes && (
          <details>
            <summary className="cursor-pointer text-xs text-muted-foreground max-md:py-2">
              What it takes
            </summary>
            <pre className="mt-2 max-h-60 overflow-auto font-mono text-xs whitespace-pre-wrap">
              {one.takes}
            </pre>
          </details>
        )}
        <p className="text-xs text-muted-foreground">
          {[
            one.only_reads &&
              (data.is_own ? "It only reads" : "The service says that it only reads"),
            one.set_by && one.set_by !== "loop" && `Set by ${one.set_by}`,
          ]
            .filter(Boolean)
            .join(". ")}
        </p>
        {one.has_changed && (
          <p className="text-xs text-destructive">
            The service changed this tool, so it is off until an admin looks at it again.
          </p>
        )}
        {!one.is_there && (
          <p className="text-xs text-destructive">The service no longer has this tool.</p>
        )}
        {isAdmin && !isUsual && warnings.length > 0 && (
          <p className="text-xs text-amber-700 dark:text-amber-400">{warnings.join(" ")}</p>
        )}
      </div>
      {isAdmin ? (
        <AutoForm
          action={`/connections/${data.name}`}
          hidden={{ do: "tool", tool: one.name, seen: one.seen }}
          className="max-sm:w-full"
        >
          <Choose
            name="mode"
            aria-label={`How agents may use ${one.name}`}
            className="w-60 max-sm:w-full"
            value={one.mode}
            onChange={setMode}
            options={data.modes}
          />
        </AutoForm>
      ) : (
        <Badge variant="outline" className="font-normal">
          {data.modes.find((each) => each.value === one.mode)?.label}
        </Badge>
      )}
    </li>
  )
}

export function ConnectionPage({ data, isAdmin }: { data: Connection; isAdmin: boolean }) {
  const { busy } = useRouter()
  const path = `/connections/${data.name}`
  const { shown, search, pager } = useFound(data.tools, (one) => `${one.name} ${one.about}`)
  const searching = search("Search tools")
  const tools = (
    <ListCard
      title="Tools"
      about={
        data.modes.length === 2
          ? "These ask each time, whoever uses them. An admin can only switch them off."
          : isAdmin && data.is_own
            ? "“Runs at once” asks after the agent read what others wrote. A change counts from the next message on."
            : isAdmin
              ? "“Asks each time” is right for tools that change something. Read what agents are told about a tool before you switch it on, as that counts at once."
              : "Those that an admin switched on."
      }
    >
      {searching && <div className="border-b px-6 py-3">{searching}</div>}
      {data.tools.length ? (
        <ul className="divide-y">
          {shown.map((one) => (
            <ToolRow key={one.name} one={one} data={data} isAdmin={isAdmin} />
          ))}
        </ul>
      ) : (
        <Nothing
          icon={PlugIcon}
          title={data.is_ready ? "No tools are on" : "Not set up on this server"}
        />
      )}
      {pager}
    </ListCard>
  )
  return (
    <>
      <PageHead
        title={data.title}
        above={{ title: "Tools", path: "/connections" }}
        actions={
          isAdmin &&
          data.can_go && (
            <Form action={path} hidden={{ do: "remove" }}>
              <Button variant="outline" size="sm" disabled={busy}>
                <Trash2Icon />
                Remove
              </Button>
            </Form>
          )
        }
      >
        <span className="break-words">{data.about}</span>.{" "}
        {data.can_go ? `Added by ${data.added_by}.` : "It comes with loop."}{" "}
        {data.agents.length ? `Used by ${data.agents.join(", ")}.` : "No agent has it yet."}
      </PageHead>
      {data.problem && <Problem>The tools that are off cannot be shown. {data.problem}</Problem>}
      <div
        className={cn(
          "grid items-start gap-3 md:gap-4",
          !data.is_own && "lg:grid-cols-[minmax(0,1fr)_20rem]"
        )}
      >
        {tools}
        {!data.is_own && (
          <div className="grid min-w-0 gap-3 md:gap-4">
            <Card className="gap-4">
              <CardHeader>
                <CardTitle>Your account there</CardTitle>
              </CardHeader>
              <CardContent className="grid gap-3 text-sm">
                {data.mine ? (
                  <>
                    <p>
                      {data.mine.connected_at
                        ? `Connected: ${data.mine.connected_at}`
                        : "Not connected yet."}
                    </p>
                    <Button asChild variant="outline">
                      <a href="/connections">
                        {data.mine.connected_at ? "Change it" : "Connect your account"}
                      </a>
                    </Button>
                  </>
                ) : (
                  <p className="text-muted-foreground">This system needs no sign-in.</p>
                )}
              </CardContent>
            </Card>
            {isAdmin && data.how === "account" && (
              <Card className="gap-4">
                <CardHeader>
                  <CardTitle>App set up by hand</CardTitle>
                  <CardDescription>
                    Only if the service does not let loop introduce itself. Give the app there this
                    return address: <span className="font-mono break-all">{data.redirect}</span>
                  </CardDescription>
                </CardHeader>
                <CardContent>
                  <Form action={path} hidden={{ do: "app" }} done="Saved" className="grid gap-4">
                    <Field label="Client ID">
                      {(id) => <Input id={id} name="id" required autoComplete="off" />}
                    </Field>
                    <Field label="Client secret, if there is one">
                      {(id) => <Input id={id} name="secret" type="password" autoComplete="off" />}
                    </Field>
                    <Button variant="outline" disabled={busy}>
                      Save it
                    </Button>
                  </Form>
                </CardContent>
              </Card>
            )}
          </div>
        )}
      </div>
    </>
  )
}
