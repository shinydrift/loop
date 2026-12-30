import * as React from "react"

import { useEdited } from "@/components/auto-form"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Label } from "@/components/ui/label"
import { useRouter } from "@/lib/router"
import type { Option } from "@/lib/types"
import { cn } from "@/lib/utils"

/** A form that the server answers with the next page. Its data has the key of this visit. */
export function Form({
  action,
  hidden = {},
  done,
  onDone,
  children,
  ...props
}: Omit<React.ComponentProps<"form">, "action" | "hidden"> & {
  action: string
  hidden?: Record<string, string>
  /** What to say once it is made. */
  done?: string
  onDone?: () => void
}) {
  const { payload, send, busy, settle } = useRouter()
  return (
    <form
      method="post"
      action={action}
      onSubmit={async (event) => {
        event.preventDefault()
        if (busy) return
        const { submitter } = event.nativeEvent as SubmitEvent
        const said = submitter?.dataset.done ?? done
        const form = event.currentTarget
        // What else they edited may make another version, which this one then has to name.
        if (!(await settle())) return
        const data = new FormData(form, submitter)
        const fields = [...data].map(([name, value]) => [name, String(value)])
        if (await send(action, new URLSearchParams(fields), said)) onDone?.()
      }}
      {...props}
    >
      <input type="hidden" name="key" value={payload.visitor?.key ?? ""} />
      {Object.entries(hidden).map(([name, value]) => (
        <input key={name} type="hidden" name={name} value={value} />
      ))}
      {children}
    </form>
  )
}

// The select of Radix cannot have an empty value.
const NONE = "\u0000"

export function Choose({
  name,
  value,
  onChange,
  options,
  className,
  ...props
}: {
  name?: string
  value: string
  onChange?: (value: string) => void
  options: Option[]
  className?: string
  id?: string
  "aria-label"?: string
}) {
  const edited = useEdited()
  const [now, setNow] = React.useState(value)
  const [before, setBefore] = React.useState(value)
  if (value !== before) {
    setBefore(value)
    // In a form that saves by itself, this is what they chose before.
    if (!edited) setNow(value)
  }
  return (
    <>
      {name && <input type="hidden" name={name} value={now} />}
      <Select
        value={now || NONE}
        onValueChange={(picked) => {
          const next = picked === NONE ? "" : picked
          setNow(next)
          onChange?.(next)
          edited?.("now")
        }}
      >
        <SelectTrigger className={cn("max-w-full min-w-0", className)} {...props}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {options.map((one) => (
            <SelectItem key={one.value} value={one.value || NONE}>
              {one.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </>
  )
}

export function Field({
  label,
  hint,
  children,
  className,
}: {
  label: string
  hint?: React.ReactNode
  children: (id: string) => React.ReactNode
  className?: string
}) {
  const id = React.useId()
  return (
    <div className={cn("grid min-w-0 content-start gap-2", className)}>
      <Label htmlFor={id}>{label}</Label>
      {children(id)}
      {hint && <p className="text-sm text-muted-foreground">{hint}</p>}
    </div>
  )
}
