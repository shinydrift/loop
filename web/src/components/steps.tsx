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

import { AgentIcon } from "@/components/agent"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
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
function StepKinds() {
  return (
    <div className="flex flex-wrap gap-4 text-xs text-muted-foreground">
      {(["model", "tool", "agent"] as const).map((kind) => (
        <span key={kind} className="flex items-center gap-1.5 capitalize">
          <span className={cn("size-2 rounded-[2px]", KINDS[kind].bar)} />
          {kind}
        </span>
      ))}
    </div>
  )
}

/** What was done for one answer, below it and closed at first. */
export function WhatHappened({
  about,
  steps,
  note,
  actions,
  end,
  onOpen,
}: {
  /** How long it took and what it cost. It also shows while this is closed, but not on a phone. */
  about?: string
  /** Undefined until they are there. */
  steps?: Step[]
  /** What else there is to say, or why there are no steps. */
  note?: string
  /** Stand in the same row. */
  actions?: React.ReactNode
  /** The right end of that row. */
  end?: React.ReactNode
  onOpen?: () => void
}) {
  return (
    <Collapsible className="min-w-0" onOpenChange={(isOpen) => isOpen && onOpen?.()}>
      <div className="flex min-h-8 flex-wrap items-center gap-x-4 gap-y-1 text-xs">
        <CollapsibleTrigger className="group flex items-center gap-1 rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring max-md:py-2">
          <ChevronRightIcon className="size-3.5 transition-transform group-data-[state=open]:rotate-90" />
          <span className="font-medium underline-offset-4 group-hover:underline">
            What happened
          </span>
          {about && (
            <span className="ml-1 text-muted-foreground tabular-nums max-sm:hidden">{about}</span>
          )}
        </CollapsibleTrigger>
        {actions}
        {end}
      </div>
      <CollapsibleContent className="grid min-w-0 gap-3 pt-2">
        {/* On a phone, the row above has no room for it. */}
        {about && <p className="text-xs text-muted-foreground tabular-nums sm:hidden">{about}</p>}
        {note && <p className="text-xs text-muted-foreground">{note}</p>}
        {steps === undefined && !note && (
          <p role="status" className="text-xs text-muted-foreground">
            Loading the steps
          </p>
        )}
        {steps && steps.length > 0 && (
          <>
            <StepKinds />
            <Steps steps={steps} className="min-w-0 border-y" />
          </>
        )}
      </CollapsibleContent>
    </Collapsible>
  )
}

/** Each step in a line of its own, closed until somebody wants to know more. */
function Steps({ steps, className }: { steps: Step[]; className?: string }) {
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
          {step.kind === "agent" ? (
            <AgentIcon name={step.name} />
          ) : (
            <Icon
              className={cn("size-4 shrink-0 text-muted-foreground", isBad && "text-destructive")}
            />
          )}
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
        <span
          aria-hidden
          className="relative h-2 w-40 shrink-0 rounded-full bg-muted max-sm:hidden"
        >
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
