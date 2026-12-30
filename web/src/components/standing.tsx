import { Badge } from "@/components/ui/badge"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import type { Standing } from "@/lib/types"

const STATES: Record<string, "success" | "destructive"> = { Met: "success", Missed: "destructive" }

export function StateBadge({ state, className }: { state: string; className?: string }) {
  return (
    <Badge variant={STATES[state] ?? "secondary"} className={className}>
      {state}
    </Badge>
  )
}

/** Which answers did not do what a goal says. Only admins get any. */
export function Misses({ misses }: { misses: Standing["misses"] }) {
  if (!misses.length) return null
  return (
    <Collapsible>
      <CollapsibleTrigger className="py-1 text-xs font-medium underline-offset-4 hover:underline max-md:py-3">
        What was missed ({misses.length})
      </CollapsibleTrigger>
      <CollapsibleContent>
        <ul className="mt-1 divide-y text-sm">
          {misses.map((miss, index) => (
            <li key={index} className="flex items-start gap-3 py-2">
              <span className="min-w-0 flex-1 break-words">
                {miss.reason || "No reason was given."}
              </span>
              <a href={miss.link} className="shrink-0 font-medium underline underline-offset-4">
                Open
              </a>
            </li>
          ))}
        </ul>
      </CollapsibleContent>
    </Collapsible>
  )
}
