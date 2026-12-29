import * as React from "react"
import {
  BotIcon,
  ChevronRightIcon,
  CircleAlertIcon,
  HourglassIcon,
  type LucideIcon,
  SparklesIcon,
  WrenchIcon,
} from "lucide-react"

import type { Step } from "@/lib/types"
import { cn } from "@/lib/utils"

const KINDS: Record<Step["kind"], { icon: LucideIcon; bar: string }> = {
  model: { icon: SparklesIcon, bar: "bg-chart-1" },
  tool: { icon: WrenchIcon, bar: "bg-chart-4" },
  agent: { icon: BotIcon, bar: "bg-chart-5" },
  wait: { icon: HourglassIcon, bar: "bg-chart-3/60" },
  problem: { icon: CircleAlertIcon, bar: "bg-chart-2" },
}

/** What the colors of the steps mean. */
export function StepKinds() {
  return (
    <div className="flex flex-wrap gap-4 pt-1 text-xs">
      {(["model", "tool", "agent"] as const).map((kind) => (
        <span key={kind} className="flex items-center gap-1.5 capitalize">
          <span className={cn("size-2 rounded-[2px]", KINDS[kind].bar)} />
          {kind}
        </span>
      ))}
    </div>
  )
}

/** Each step in a line of its own, closed until somebody wants to know more. */
export function Steps({ steps, className }: { steps: Step[]; className?: string }) {
  const [chosen, setChosen] = React.useState<number | null>(null)
  return (
    <div className={cn("divide-y", className)}>
      {steps.map((step, index) => (
        <StepRow
          key={index}
          step={step}
          isOpen={index === chosen}
          onToggle={() => setChosen(index === chosen ? null : index)}
        />
      ))}
    </div>
  )
}

function StepRow({
  step,
  isOpen,
  onToggle,
}: {
  step: Step
  isOpen: boolean
  onToggle: () => void
}) {
  const id = React.useId()
  const { icon: Icon, bar } = KINDS[step.kind]
  const isBad = step.failed || step.kind === "problem"
  return (
    <div className={cn(isOpen && "bg-muted/50")}>
      <button
        type="button"
        aria-expanded={isOpen}
        aria-controls={id}
        onClick={onToggle}
        className="flex min-h-11 w-full items-center gap-2 px-4 py-2 text-left text-sm transition-colors outline-none hover:bg-muted/50 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
      >
        <ChevronRightIcon
          className={cn(
            "size-4 shrink-0 text-muted-foreground transition-transform",
            isOpen && "rotate-90"
          )}
        />
        <span
          className="flex min-w-0 flex-1 items-center gap-2"
          style={{ paddingLeft: `${step.depth * 16}px` }}
        >
          <Icon
            className={cn("size-4 shrink-0 text-muted-foreground", isBad && "text-destructive")}
          />
          <span
            className={cn(
              "truncate",
              step.kind === "agent" && "font-medium",
              isBad && "text-destructive"
            )}
          >
            {step.kind === "agent" ? `Asked ${step.name}` : step.name}
          </span>
        </span>
        <span aria-hidden className="relative h-2 w-14 shrink-0 rounded-full bg-muted sm:w-40">
          {step.kind !== "problem" && (
            <span
              className={cn("absolute inset-y-0 min-w-1 rounded-full", bar)}
              style={{ left: `${step.left}%`, width: `${step.width}%` }}
            />
          )}
        </span>
        <span className="w-16 shrink-0 text-right text-xs whitespace-nowrap text-muted-foreground tabular-nums">
          {step.kind !== "problem" && step.time}
        </span>
      </button>
      {isOpen && (
        <dl id={id} className="grid gap-3 px-4 pt-1 pb-4 sm:pl-10">
          {step.facts.map((fact, index) => (
            <div key={index} className="min-w-0">
              <dt className="mb-1 text-xs font-medium text-muted-foreground">{fact.what}</dt>
              <dd
                tabIndex={fact.text.length > 600 ? 0 : undefined}
                className="max-h-72 overflow-auto border-l-2 pl-3 font-mono text-xs leading-relaxed break-words whitespace-pre-wrap"
              >
                {fact.text}
              </dd>
            </div>
          ))}
          {step.kind !== "problem" && (
            <div className="text-xs text-muted-foreground">
              <dt className="inline">{step.kind === "wait" ? "Waited " : "Took "}</dt>
              <dd className="inline text-foreground tabular-nums">
                {step.time}
                {step.is_open && " so far"}
              </dd>
            </div>
          )}
        </dl>
      )}
    </div>
  )
}
