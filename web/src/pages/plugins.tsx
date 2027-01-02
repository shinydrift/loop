import { PackageIcon, Trash2Icon, UploadIcon } from "lucide-react"
import { toast } from "sonner"

import { Choose, Field, Form } from "@/components/form"
import { Nothing, PageHead, Said } from "@/components/parts"
import { encoded, MOST, Picker } from "@/components/skill-files"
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
import { Textarea } from "@/components/ui/textarea"
import { useRouter } from "@/lib/router"
import type { Plugin } from "@/lib/types"

/** Only puts it into the list. Nothing of it is in use until an admin installs it. */
function UploadPlugin() {
  const { busy, payload, send } = useRouter()
  const upload = async (picked: File[]) => {
    if (picked.reduce((sum, one) => sum + one.size, 0) > MOST) {
      toast.error("That did not work", { description: "A plugin can have 10 MB of files." })
      return
    }
    const files = Object.fromEntries(
      await Promise.all(
        picked.map(async (one) => [one.webkitRelativePath || one.name, await encoded(one)])
      )
    )
    const key = payload.visitor?.key ?? ""
    await send("/plugins/files", JSON.stringify({ key, do: "new", files }), "Added to the list")
  }
  return (
    <Picker
      label="Upload"
      icon={<UploadIcon />}
      filesLabel="A zip file"
      accept=".zip,.plugin"
      className="max-md:w-full"
      disabled={busy}
      onPick={(files) => void upload(files)}
    />
  )
}

function State({ one }: { one: Plugin }) {
  if (!one.installed_by) return <Badge variant="secondary">Not installed</Badge>
  if (one.steps.length) return <Badge variant="outline">Not finished</Badge>
  return <Badge variant="success">{one.is_newer ? "Update ready" : "Installed"}</Badge>
}

export function PluginsPage({ data, isAdmin }: { data: { plugins: Plugin[] }; isAdmin: boolean }) {
  return (
    <>
      <PageHead title="Plugins" actions={isAdmin && <UploadPlugin />}>
        A plugin adds an agent with all that it needs, or a service that people can connect.{" "}
        {isAdmin
          ? "You see everything that it adds before you install it."
          : "Only admins install them."}
      </PageHead>
      <Card className="gap-0 overflow-hidden py-0">
        {data.plugins.length ? (
          <ul className="divide-y">
            {data.plugins.map((one) => (
              <li key={one.name} className="relative flex items-start gap-3 px-6 py-4">
                <div className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-muted max-sm:hidden">
                  <PackageIcon className="size-4" />
                </div>
                <div className="min-w-0 flex-1 text-sm">
                  <a
                    href={`/plugins/${one.name}`}
                    className="font-medium break-words underline-offset-4 after:absolute after:inset-0 hover:underline"
                  >
                    {one.title}
                  </a>
                  <p className="break-words text-muted-foreground">{one.about}</p>
                  <p className="mt-1 text-xs break-words text-muted-foreground">
                    {one.added_by ? `Uploaded by ${one.added_by}` : "Comes with loop"}
                  </p>
                </div>
                <State one={one} />
              </li>
            ))}
          </ul>
        ) : (
          <Nothing icon={PackageIcon} title="No plugins yet" />
        )}
      </Card>
    </>
  )
}

/** Its questions, and the button that first shows what would change. */
function Begin({
  data,
  update = false,
  title = update ? "There is another version" : "Install it",
}: {
  data: Plugin
  update?: boolean
  title?: string
}) {
  const { busy } = useRouter()
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        <CardDescription>
          {update
            ? "You see what changes first. What somebody changed here stays."
            : "Nothing is added before you have seen all of it once more."}
        </CardDescription>
      </CardHeader>
      <CardContent>
        <Form
          action={`/plugins/${data.name}`}
          hidden={{ do: update ? "update" : "install" }}
          done={update ? "Updated" : "Installed"}
          className="grid gap-5"
        >
          {data.questions.map((one) => (
            <Field key={one.key} label={one.ask}>
              {(id) => (
                <Textarea
                  id={id}
                  name={`answer_${one.key}`}
                  required={!one.optional}
                  maxLength={2000}
                />
              )}
            </Field>
          ))}
          <Button disabled={busy} className="justify-self-start max-sm:w-full">
            {update ? "See what changes" : "Go on"}
          </Button>
        </Form>
      </CardContent>
    </Card>
  )
}

function Remove({ data }: { data: Plugin }) {
  const { busy } = useRouter()
  const path = `/plugins/${data.name}`
  const button = (
    <Button variant="outline" size="sm" disabled={busy}>
      <Trash2Icon />
      Remove
    </Button>
  )
  if (!data.installed_by)
    return (
      <Form action={path} hidden={{ do: "drop" }} done="Taken off the list">
        {button}
      </Form>
    )
  if (!data.has_agents)
    return (
      <Form action={path} hidden={{ do: "remove" }} done="Removed">
        {button}
      </Form>
    )
  return (
    <Dialog>
      <DialogTrigger asChild>{button}</DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Remove {data.title}</DialogTitle>
          <DialogDescription>Its connections, skills and sign-ins go.</DialogDescription>
        </DialogHeader>
        <Form action={path} hidden={{ do: "remove" }} done="Removed" className="grid gap-5">
          <Field label="Its agents">
            {(id) => (
              <Choose
                id={id}
                name="agents"
                value="keep"
                options={[
                  { value: "keep", label: "Keep them" },
                  { value: "remove", label: "Remove them too" },
                ]}
              />
            )}
          </Field>
          <DialogFooter>
            <Button disabled={busy}>Go on</Button>
          </DialogFooter>
        </Form>
      </DialogContent>
    </Dialog>
  )
}

function Steps({ data, isAdmin }: { data: Plugin; isAdmin: boolean }) {
  const { busy } = useRouter()
  const shown = data.steps.filter((one) => isAdmin || one.kind !== "finish")
  if (!shown.length) return null
  return (
    <Card>
      <CardHeader>
        <CardTitle>What is left to do</CardTitle>
      </CardHeader>
      <CardContent>
        <ol className="grid gap-4 text-sm">
          {shown.map((one, index) => (
            <li key={index} className="flex flex-wrap items-center gap-x-4 gap-y-2">
              <span className="min-w-0 flex-1 basis-56 break-words">
                {index + 1}. {one.text}
              </span>
              {one.kind === "channel" ? null : one.kind === "finish" ? (
                <Form
                  action={`/plugins/${data.name}`}
                  hidden={{ do: "finish" }}
                  done="Saved"
                  className="max-sm:w-full"
                >
                  <Button
                    size="sm"
                    className="max-sm:w-full"
                    // What comes before it has to be done first.
                    disabled={busy || index > 0}
                  >
                    Finish it
                  </Button>
                </Form>
              ) : (
                <Form
                  action="/accounts"
                  hidden={{ service: one.service, do: "connect" }}
                  className="max-sm:w-full"
                >
                  <Button size="sm" variant="outline" className="max-sm:w-full" disabled={busy}>
                    Connect
                  </Button>
                </Form>
              )}
            </li>
          ))}
        </ol>
      </CardContent>
    </Card>
  )
}

export function PluginPage({ data, isAdmin }: { data: Plugin; isAdmin: boolean }) {
  return (
    <>
      <PageHead
        title={data.title}
        above={{ title: "Plugins", path: "/plugins" }}
        actions={isAdmin && (data.installed_by || data.added_by) && <Remove data={data} />}
      >
        {data.about}{" "}
        {data.installed_by === "loop"
          ? "On since before loop had plugins."
          : data.installed_by && `Installed by ${data.installed_by}, ${data.installed_at}.`}
      </PageHead>
      <div className="grid gap-3 md:gap-4">
        <Steps data={data} isAdmin={isAdmin} />
        {isAdmin && !data.installed_by && <Begin data={data} />}
        {isAdmin && data.is_newer && <Begin data={data} update />}
        {isAdmin && data.installed_by && !data.is_newer && data.questions.length > 0 && (
          <Begin data={data} update title="What you can still add" />
        )}
        <Card>
          <CardHeader>
            <CardTitle>All that it adds</CardTitle>
            <CardDescription>
              {data.added_by ? `Uploaded by ${data.added_by}.` : "It comes with loop."}
              {!isAdmin && !data.installed_by && " Ask an admin to install it."}
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Said>{data.text}</Said>
          </CardContent>
        </Card>
      </div>
    </>
  )
}
