import { GraduationCapIcon, PlusIcon, Trash2Icon } from "lucide-react"

import { Field, Form } from "@/components/form"
import { Nothing, PageHead, Problem, Said } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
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
            <Button asChild className="max-md:w-full">
              <a href={NEW}>
                <PlusIcon />
                New skill
              </a>
            </Button>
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
  return (
    <Form
      action="/skills"
      hidden={data ? { do: "save", name: data.name } : { do: "add" }}
      className="grid min-w-0 gap-3 md:gap-4"
    >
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
                maxLength={20000}
                className="max-h-[60svh] min-h-64 leading-relaxed"
                defaultValue={data?.text}
              />
            )}
          </Field>
        </CardContent>
      </Card>
      <div className="sticky bottom-4 z-10 flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-card/95 px-4 py-3 shadow-md backdrop-blur">
        <span className="text-sm text-muted-foreground">Nothing is saved yet.</span>
        <Button disabled={busy}>Look at the changes</Button>
      </div>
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
          isAdmin &&
          data.saved_by && (
            <Form action="/skills" hidden={{ do: "remove", name: data.name }}>
              <Button variant="outline" size="sm" disabled={busy}>
                <Trash2Icon />
                Remove
              </Button>
            </Form>
          )
        }
      >
        {data.saved_by
          ? `Written here by ${data.saved_by}, ${data.saved_at}.`
          : "From the server's folder of skills. What an admin saves here takes its place."}{" "}
        {data.agents.length ? `Used by ${data.agents.join(", ")}.` : "No agent has it yet."}
        {data.files.length > 0 && ` It also has these files: ${data.files.join(", ")}.`}
      </PageHead>
      {data.problem && <Problem>{data.problem}</Problem>}
      {isAdmin ? (
        <Fields key={data.text + data.description} data={data} />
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
    </>
  )
}
