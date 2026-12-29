import * as React from "react"

import { Badge } from "@/components/ui/badge"
import { CardContent } from "@/components/ui/card"
import { Switch } from "@/components/ui/switch"
import type { Pick } from "@/lib/types"

/** Tools or skills to switch on, from edge to edge of a card. */
export function Picks({ name, picks, may }: { name: string; picks: Pick[]; may: boolean }) {
  return (
    <CardContent className="px-0">
      <ul className="divide-y border-t">
        {picks.map((one) => (
          <PickRow key={one.name} name={name} one={one} may={may} />
        ))}
      </ul>
    </CardContent>
  )
}

function PickRow({ name, one, may }: { name: string; one: Pick; may: boolean }) {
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
      {may && <Switch id={id} name={name} value={one.name} defaultChecked={one.is_on} />}
    </li>
  )
}
