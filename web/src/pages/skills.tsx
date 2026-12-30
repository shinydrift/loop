import { GraduationCapIcon, PlusIcon, Trash2Icon } from "lucide-react"

import { AutoForm } from "@/components/auto-form"
import { Field, Form } from "@/components/form"
import { Nothing, PageHead, Problem, Said } from "@/components/parts"
import { SkillFiles, UploadSkill } from "@/components/skill-files"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { useRouter } from "@/lib/router"
import type { Skill } from "@/lib/types"

const NEW = "/skills?new=1"

export function SkillsPage({ data, isAdmin }: { data: { skills: Skill[] }; isAdmin: boolean }) {
  // The list and the form for a new one are the same page to the server.
  if (isAdmin && location.search === "?new=1") return <NewSkill />
  return (
    <>
      <PageHead
        title="Skills"
        actions={
          isAdmin && (
            <>
              <UploadSkill />
              <Button asChild className="max-md:flex-1">
                <a href={NEW}>
                  <PlusIcon />
                  New skill
                </a>
              </Button>
            </>
          )
        }
      >
        A skill is a written guide for one kind of work, which several agents can share. They open
        it when the work calls for it.
        {!isAdmin && " Only admins write and change them."}
      </PageHead>
      <Card className="gap-0 overflow-hidden py-0">
        {data.skills.length ? (
          <ul className="divide-y">
            {data.skills.map((one) => (
              <li key={one.name} className="relative flex items-start gap-3 px-6 py-4">
                <div className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-muted max-sm:hidden">
                  <GraduationCapIcon className="size-4" />
                </div>
                <div className="min-w-0 flex-1 text-sm">
                  <a
                    href={`/skills/${one.name}`}
                    className="font-medium break-words underline-offset-4 after:absolute after:inset-0 hover:underline"
                  >
                    {one.name}
                  </a>
                  <p className="line-clamp-2 break-words text-muted-foreground">
                    {one.description}
                  </p>
                  {one.problem && <p className="break-words text-destructive">{one.problem}</p>}
                  <p className="mt-1 text-xs break-words text-muted-foreground">
                    {one.agents.length ? `Used by ${one.agents.join(", ")}` : "No agent has it yet"}
                  </p>
                </div>
                <Badge
                  variant="outline"
                  className="font-normal text-muted-foreground max-sm:hidden"
                >
                  {one.saved_by ? "Written here" : "On the server"}
                </Badge>
              </li>
            ))}
          </ul>
        ) : (
          <Nothing icon={GraduationCapIcon} title="No skills yet" />
        )}
      </Card>
    </>
  )
}

function Fields({ data, isNew = false }: { data?: Skill; isNew?: boolean }) {
  const { busy } = useRouter()
  const fields = (
    <Card>
      <CardContent className="grid gap-5">
        {isNew && (
          <Field label="Name" hint="Lower-case letters, digits and dashes.">
            {(id) => (
              <Input
                id={id}
                name="name"
                required
                maxLength={64}
                placeholder="status-update"
                autoComplete="off"
              />
            )}
          </Field>
        )}
        <Field
          label="What it is for, and when to use it"
          hint="Agents see only this until they open the skill."
        >
          {(id) => (
            <Textarea
              id={id}
              name="description"
              required
              maxLength={1024}
              defaultValue={data?.description}
            />
          )}
        </Field>
        <Field label="The guide">
          {(id) => (
            <Textarea
              id={id}
              name="text"
              required
              maxLength={40000}
              className="max-h-[60svh] min-h-64 leading-relaxed"
              defaultValue={data?.text}
            />
          )}
        </Field>
      </CardContent>
      {isNew && (
        <CardFooter>
          <Button disabled={busy}>Look at it and add it</Button>
        </CardFooter>
      )}
    </Card>
  )
  return data ? (
    <AutoForm action="/skills" hidden={{ do: "save", name: data.name, seen: data.seen }}>
      {fields}
    </AutoForm>
  ) : (
    <Form action="/skills" hidden={{ do: "add" }}>
      {fields}
    </Form>
  )
}

function NewSkill() {
  return (
    <>
      <PageHead title="New skill" above={{ title: "Skills", path: "/skills" }}>
        Once it is saved, switch it on for the agents that should have it.
      </PageHead>
      <Fields isNew />
    </>
  )
}

export function SkillPage({ data, isAdmin }: { data: Skill; isAdmin: boolean }) {
  const { busy } = useRouter()
  return (
    <>
      <PageHead
        title={data.name}
        above={{ title: "Skills", path: "/skills" }}
        actions={
          isAdmin && (
            <>
              <UploadSkill replaces={data} />
              {data.saved_by && (
                <Form action="/skills" hidden={{ do: "remove", name: data.name }}>
                  <Button variant="outline" size="sm" disabled={busy}>
                    <Trash2Icon />
                    Remove
                  </Button>
                </Form>
              )}
            </>
          )
        }
      >
        {data.saved_by
          ? `Written here by ${data.saved_by}, ${data.saved_at}.`
          : "From the server's folder of skills. What an admin saves here takes its place."}{" "}
        {data.agents.length ? `Used by ${data.agents.join(", ")}.` : "No agent has it yet."}
        {isAdmin && " Changes save by themselves."}
      </PageHead>
      {data.problem && <Problem>{data.problem}</Problem>}
      <div className="grid gap-6">
        {isAdmin ? (
          <Fields data={data} />
        ) : (
          <Card>
            <CardHeader>
              <CardTitle>{data.description}</CardTitle>
            </CardHeader>
            <CardContent>
              <Said>{data.text}</Said>
            </CardContent>
          </Card>
        )}
        {!data.problem && <SkillFiles data={data} isAdmin={isAdmin} />}
        <About data={data} />
      </div>
    </>
  )
}

/** What else the header of its SKILL.md says. */
function About({ data }: { data: Skill }) {
  const said = [
    { name: "What it needs", value: data.compatibility },
    { name: "License", value: data.license },
    { name: "Tools that it names", value: data.allowed_tools.join(" ") },
    ...data.metadata,
  ].filter((one) => one.value)
  if (!said.length) return null
  return (
    <Card>
      <CardHeader>
        <CardTitle>What its author says</CardTitle>
      </CardHeader>
      <CardContent className="grid gap-3 text-sm">
        <dl className="grid gap-x-6 gap-y-2 sm:grid-cols-[12rem_1fr]">
          {said.map((one) => (
            <div key={one.name} className="contents">
              <dt className="text-muted-foreground">{one.name}</dt>
              <dd className="min-w-0 break-words max-sm:mb-2">{one.value}</dd>
            </div>
          ))}
        </dl>
        {data.allowed_tools.length > 0 && (
          <p className="text-muted-foreground">
            Naming a tool gives no access to it. What needs a yes in loop still does.
          </p>
        )}
      </CardContent>
    </Card>
  )
}
