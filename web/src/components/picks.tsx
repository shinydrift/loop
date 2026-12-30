import * as React from "react"

import { useEdited } from "@/components/auto-form"
import { useFound } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { CardContent } from "@/components/ui/card"
import { Switch } from "@/components/ui/switch"
import type { Pick } from "@/lib/types"

/** Tools or skills to switch on, from edge to edge of a card, in a form that saves by itself. */
export function Picks({ name, picks, may }: { name: string; picks: Pick[]; may: boolean }) {
  const edited = useEdited()
  const [on, setOn] = React.useState(() => picks.filter((one) => one.is_on).map((one) => one.name))
  const [onlyOn, setOnlyOn] = React.useState(false)
  // Those that were on when they asked, so that one stays in its place when they switch it off.
  const [kept, setKept] = React.useState<string[]>([])
  const { shown, search, pager } = useFound(
    onlyOn ? picks.filter((one) => kept.includes(one.name)) : picks,
    (one) => `${one.title} ${one.name} ${one.about}`
  )
  const choose = (isOnly: boolean) => {
    setKept(on)
    setOnlyOn(isOnly)
  }
  return (
    <CardContent className="px-0">
      {/* Also those that are on another page of the list. */}
      {may &&
        picks
          .filter((one) => on.includes(one.name))
          .map((one) => <input key={one.name} type="hidden" name={name} value={one.name} />)}
      {may && picks.length > 5 && (
        <div className="flex flex-wrap items-center gap-2 px-6 pb-4">
          {search(`Search ${name}`, true)}
          <span className="flex gap-1.5" role="group" aria-label={`Which ${name} to show`}>
            {[false, true].map((isOnly) => (
              <Button
                key={String(isOnly)}
                type="button"
                size="sm"
                variant={onlyOn === isOnly ? "secondary" : "ghost"}
                aria-pressed={onlyOn === isOnly}
                onClick={() => choose(isOnly)}
              >
                {isOnly ? `On ${on.length}` : `All ${picks.length}`}
              </Button>
            ))}
          </span>
        </div>
      )}
      <ul className="divide-y border-t">
        {shown.map((one) => (
          <PickRow
            key={one.name}
            one={one}
            may={may}
            isOn={on.includes(one.name)}
            onChange={(isOn) => {
              setOn((now) => [
                ...now.filter((each) => each !== one.name),
                ...(isOn ? [one.name] : []),
              ])
              edited?.("now")
            }}
          />
        ))}
        {!shown.length && (
          <li className="px-6 py-8 text-center text-sm text-muted-foreground">Nothing found</li>
        )}
      </ul>
      {pager}
    </CardContent>
  )
}

function PickRow({
  one,
  may,
  isOn,
  onChange,
}: {
  one: Pick
  may: boolean
  isOn: boolean
  onChange: (isOn: boolean) => void
}) {
  const id = React.useId()
  return (
    <li className="relative flex items-center gap-4 px-6 py-3 text-sm">
      <div className="min-w-0 flex-1 break-words">
        <label
          htmlFor={may ? id : undefined}
          className={may ? "font-medium after:absolute after:inset-0" : "font-medium"}
        >
          {one.title}
        </label>
        {one.about && <div className="text-muted-foreground">{one.about}</div>}
        {one.rule && <div className="text-xs text-muted-foreground sm:hidden">{one.rule}</div>}
      </div>
      {one.rule && (
        <Badge variant="outline" className="font-normal text-muted-foreground max-sm:hidden">
          {one.rule}
        </Badge>
      )}
      {may && <Switch id={id} checked={isOn} onCheckedChange={onChange} />}
    </li>
  )
}
