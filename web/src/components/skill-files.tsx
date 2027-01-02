import * as React from "react"
import { FileIcon, FolderUpIcon, PlusIcon, Trash2Icon, UploadIcon } from "lucide-react"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Input } from "@/components/ui/input"
import { useRouter } from "@/lib/router"
import type { Skill } from "@/lib/types"

/** What the server takes at most, before it is packed for the way. */
export const MOST = 11_000_000

export const encoded = (file: File) =>
  new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result).split(",")[1] ?? "")
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(file)
  })

/** Sends files that somebody picked. */
function useUpload(data?: Skill) {
  const { payload, send, settle } = useRouter()
  // A change that is still being saved makes another version.
  const now = React.useRef(data)
  now.current = data
  return async (
    what: { do: string; files?: File[]; into?: string; remove?: string[] },
    done: string
  ) => {
    const picked = what.files ?? []
    if (picked.reduce((sum, one) => sum + one.size, 0) > MOST) {
      toast.error("That did not work", { description: "A skill can have 10 MB of files." })
      return false
    }
    if (!(await settle())) return false
    const files: Record<string, string> = {}
    try {
      for (const one of picked) {
        files[`${what.into ?? ""}${one.webkitRelativePath || one.name}`] = await encoded(one)
      }
    } catch {
      toast.error("That did not work", { description: "Your browser could not read a file." })
      return false
    }
    const { name = "", seen = "" } = now.current ?? {}
    const { remove = [] } = what
    const key = payload.visitor?.key ?? ""
    return send(
      "/skills/files",
      JSON.stringify({ key, do: what.do, name, seen, files, remove }),
      done
    )
  }
}

/** A button to pick files or a folder with. */
export function Picker({
  label,
  icon,
  filesLabel,
  accept,
  multiple = false,
  onPick,
  ...props
}: Omit<React.ComponentProps<typeof Button>, "children"> & {
  label: string
  icon: React.ReactNode
  filesLabel: string
  accept?: string
  multiple?: boolean
  onPick: (files: File[]) => void
}) {
  const files = React.useRef<HTMLInputElement>(null)
  const folder = React.useRef<HTMLInputElement>(null)
  const field = {
    type: "file",
    className: "hidden",
    tabIndex: -1,
    onChange: (event: React.ChangeEvent<HTMLInputElement>) => {
      const picked = [...(event.target.files ?? [])]
      // So that the same one can be picked again.
      event.target.value = ""
      if (picked.length) onPick(picked)
    },
  }
  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button type="button" variant="outline" {...props}>
            {icon}
            {label}
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={() => files.current?.click()}>
            <FileIcon />
            {filesLabel}
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => folder.current?.click()}>
            <FolderUpIcon />A folder
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <input ref={files} aria-label={filesLabel} accept={accept} multiple={multiple} {...field} />
      <input ref={folder} aria-label="A folder" {...{ webkitdirectory: "" }} {...field} />
    </>
  )
}

/** Adds a whole skill, or puts one in the place of this one. */
export function UploadSkill({ replaces }: { replaces?: Skill }) {
  const { busy } = useRouter()
  const upload = useUpload(replaces)
  const [picked, setPicked] = React.useState<File[] | null>(null)
  const users = replaces?.agents ?? []
  return (
    <>
      <Picker
        label={replaces ? "Replace" : "Upload"}
        icon={<UploadIcon />}
        filesLabel="A zip file or SKILL.md"
        accept=".zip,.skill,.md"
        size={replaces ? "sm" : "default"}
        className={replaces ? "" : "max-md:flex-1"}
        disabled={busy}
        onPick={(files) =>
          replaces ? setPicked(files) : void upload({ do: "new", files }, "Added")
        }
      />
      <Dialog open={picked !== null} onOpenChange={(open) => open || setPicked(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Replace all of {replaces?.name}?</DialogTitle>
            <DialogDescription>
              Its guide and all its files go, and what you picked takes their place.{" "}
              {users.length
                ? `That counts at once for ${users.join(", ")}.`
                : "No agent has it yet."}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPicked(null)}>
              Cancel
            </Button>
            <Button
              disabled={busy}
              onClick={async () => {
                await upload({ do: "replace", files: picked ?? [] }, "Replaced")
                setPicked(null)
              }}
            >
              Replace it
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}

/** The other files of a skill. */
export function SkillFiles({ data, isAdmin }: { data: Skill; isAdmin: boolean }) {
  const { busy } = useRouter()
  const upload = useUpload(data)
  const [folder, setFolder] = React.useState("")
  if (!isAdmin && !data.files.length) return null
  const into = folder.replace(/^\/+|\/+$/g, "")
  return (
    <Card>
      <CardHeader>
        <CardTitle>Files</CardTitle>
        <CardDescription>
          {data.brings_code
            ? "Agents with this skill can read its files and run its scripts, in a sandbox that can only fetch packages."
            : "Scripts, templates and other material that the guide speaks of."}
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-4">
        {data.files.length > 0 && (
          <ul className="max-h-[50svh] divide-y overflow-y-auto rounded-lg border text-sm">
            {data.files.map((one) => (
              <li key={one.path} className="flex items-center gap-3 px-3 py-1.5">
                <a
                  // The router leaves links with a target to the browser.
                  target="_blank"
                  download
                  href={`/skills/${data.name}/files/${one.path.split("/").map(encodeURIComponent).join("/")}`}
                  className="min-w-0 flex-1 break-all underline-offset-4 hover:underline"
                >
                  {one.path}
                </a>
                <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
                  {one.size}
                </span>
                {isAdmin && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    className="size-8 shrink-0"
                    aria-label={`Remove ${one.path}`}
                    disabled={busy}
                    onClick={() => void upload({ do: "files", remove: [one.path] }, "Removed")}
                  >
                    <Trash2Icon />
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )}
        {data.left_out.length > 0 && (
          <p className="text-sm break-words text-muted-foreground">
            Left out, as they are links, too many or too large: {data.left_out.join(", ")}
          </p>
        )}
        {isAdmin && (
          <div className="flex flex-wrap items-center gap-2">
            <Input
              aria-label="Folder for the files that you add"
              placeholder="Folder, such as scripts"
              className="w-56 max-sm:w-full"
              value={folder}
              onChange={(event) => setFolder(event.target.value)}
            />
            <Picker
              label="Add files"
              icon={<PlusIcon />}
              filesLabel="Files"
              multiple
              disabled={busy}
              onPick={(files) =>
                void upload({ do: "files", files, into: into && `${into}/` }, "Added")
              }
            />
          </div>
        )}
      </CardContent>
    </Card>
  )
}
