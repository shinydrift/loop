import * as React from "react"
import { CheckIcon, CircleAlertIcon, LoaderCircleIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { ask, LOST, useRouter } from "@/lib/router"
import { inLine, register, saveAll, setState, useSaving } from "@/lib/saving"

/** How long somebody who writes a text has to pause for it to be saved. */
const PAUSE = 3000
/** What a browser still sends while a page closes. */
const MOST_LAST = 60_000

type When = "now" | "soon"

const Edited = React.createContext<((when: When) => void) | null>(null)

/** For fields that are not those of the browser, to say that they were changed. */
export const useEdited = () => React.useContext(Edited)

type Props = Omit<React.ComponentProps<"form">, "action" | "hidden"> & {
  action: string
  hidden: Record<string, string>
  /** Something that goes into a field of the form, but that people change elsewhere. */
  watch?: string
}

/**
 * A form that saves by itself: a choice at once, a text when somebody leaves it or pauses. All that
 * is saved until they go to another page has the same visit. What is shown stays as they left it.
 */
export function AutoForm(props: Props) {
  // After a change that was made elsewhere, such as going back to an earlier version, it begins anew.
  const { epoch } = useRouter()
  return <Fields key={epoch} {...props} />
}

function Fields({ action, hidden, watch, children, ...props }: Props) {
  const { payload, visitId, adopt } = useRouter()
  const id = React.useId()
  const form = React.useRef<HTMLFormElement>(null)
  const saved = React.useRef("")
  const timer = React.useRef<number>(undefined)
  const isSaving = React.useRef(false)
  const isUrgent = React.useRef(false)
  const latest = React.useRef({ action, hidden, adopt, visitId, key: "" })
  latest.current = { action, hidden, adopt, visitId, key: payload.visitor?.key ?? "" }

  const saver = React.useMemo(() => {
    const read = () => {
      if (!form.current) return saved.current
      const fields = [...new FormData(form.current)].map(([name, one]) => [name, String(one)])
      return new URLSearchParams(fields).toString()
    }
    const isDirty = () => read() !== saved.current
    const send = (fields: string, keepalive = false) => {
      const { action, hidden, visitId, key } = latest.current
      const body = new URLSearchParams(fields)
      Object.entries({ ...hidden, key, auto: visitId }).forEach(([name, one]) =>
        body.append(name, one)
      )
      return ask(action, { method: "POST", body, keepalive })
    }

    const attempt = async (): Promise<string> => {
      const fields = read()
      const stop = (text: string, is: "problem" | "missing" = "problem") => {
        setState(id, { is, text })
        return text
      }
      if (fields === saved.current) {
        // They put it back as it was.
        setState(id, { is: "idle", text: "" })
        return ""
      }
      const missing = form.current?.querySelector<HTMLInputElement>(
        "input:invalid, textarea:invalid"
      )
      if (missing) {
        const label = missing.labels?.[0]?.textContent || missing.getAttribute("aria-label")
        return stop(`Fill in: ${label ?? "what is missing"}`, "missing")
      }
      setState(id, { is: "saving", text: "" })
      isSaving.current = true
      const got = await send(fields)
        .catch(() => null)
        .finally(() => (isSaving.current = false))
      if (!got) return stop(LOST)
      if (got.payload.page === "note") return stop(got.payload.data.text)
      if (!got.ok) return stop("You are signed out. Sign in again in another tab, then try again.")
      saved.current = fields
      // Otherwise they went on already.
      if (form.current) latest.current.adopt(got)
      setState(id, { is: "saved", text: "" })
      return ""
    }

    const save = async () => {
      clearTimeout(timer.current)
      isUrgent.current = false
      const problem = await inLine(attempt)
      // What they changed while it was on its way.
      return problem || !isDirty() ? problem : inLine(attempt)
    }

    const saveLast = () => {
      const fields = read()
      if (isSaving.current || fields.length > MOST_LAST || !form.current?.checkValidity()) {
        return false
      }
      void send(fields, true).catch(() => null)
      return true
    }
    return { isDirty, save, saveLast, read }
  }, [id])

  React.useLayoutEffect(() => {
    saved.current = saver.read()
  }, [saver])

  React.useEffect(() => {
    const leave = register(id, saver)
    return () => {
      clearTimeout(timer.current)
      leave()
    }
  }, [id, saver])

  const edited = React.useCallback(
    (when: When) => {
      // A choice changes `watch` too, which must not make it wait like a text.
      if (when === "soon" && isUrgent.current) return
      clearTimeout(timer.current)
      isUrgent.current = when === "now"
      // A field shows its new value only after this.
      timer.current = window.setTimeout(
        () => {
          isUrgent.current = false
          void saver.save()
        },
        when === "now" ? 30 : PAUSE
      )
    },
    [saver]
  )

  React.useEffect(() => {
    if (watch !== undefined && saver.isDirty()) edited("soon")
  }, [watch, saver, edited])

  return (
    <Edited.Provider value={edited}>
      <form
        ref={form}
        noValidate
        onInput={(event) => {
          if (event.target instanceof HTMLTextAreaElement) edited("soon")
        }}
        onBlur={() => {
          if (saver.isDirty()) edited("now")
        }}
        onSubmit={(event) => {
          event.preventDefault()
          edited("now")
        }}
        {...props}
      >
        {children}
      </form>
    </Edited.Provider>
  )
}

/** Says for all pages in the same place whether what somebody edits is saved. */
export function SaveState() {
  const { is, text } = useSaving()
  const { refresh, busy } = useRouter()
  const [isOver, setIsOver] = React.useState(false)
  React.useEffect(() => {
    setIsOver(false)
    if (is !== "saved") return
    const timer = setTimeout(() => setIsOver(true), 2500)
    return () => clearTimeout(timer)
  }, [is])
  const isShown = is !== "idle" && !(is === "saved" && isOver)
  return (
    <div
      role="status"
      className="pointer-events-none fixed inset-x-3 bottom-4 z-40 flex justify-center md:left-(--sidebar-width)"
    >
      {isShown && (
        <Card className="pointer-events-auto max-w-xl flex-row flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2.5 text-sm shadow-lg">
          {is === "saving" && <LoaderCircleIcon className="size-4 animate-spin" />}
          {is === "saved" && <CheckIcon className="size-4 text-emerald-600" />}
          {(is === "problem" || is === "missing") && (
            <CircleAlertIcon
              className={is === "problem" ? "size-4 text-destructive" : "size-4 text-amber-600"}
            />
          )}
          <span className="min-w-0 flex-1 break-words">
            {is === "saving" ? "Saving" : is === "saved" ? "Saved" : `Not saved. ${text}`}
          </span>
          {is === "problem" && (
            <span className="flex gap-2">
              <Button size="sm" variant="outline" disabled={busy} onClick={() => void saveAll()}>
                Try again
              </Button>
              {/* For when somebody else changed it, or to give up. */}
              <Button size="sm" variant="ghost" disabled={busy} onClick={refresh}>
                Undo it
              </Button>
            </span>
          )}
        </Card>
      )}
    </div>
  )
}
