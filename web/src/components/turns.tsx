import type * as React from "react"

import { AgentName } from "@/components/agent"
import { Markdown } from "@/components/markdown"
import { Said } from "@/components/parts"
import { cn } from "@/lib/utils"

export type Words = { text: string; isText?: boolean; hasLinks?: boolean }

function Shown({ text, isText, hasLinks }: Words) {
  return isText ? <Said>{text}</Said> : <Markdown text={text} hasLinks={hasLinks} />
}

function Nothing({ children }: { children: React.ReactNode }) {
  return <p className="text-sm text-muted-foreground italic">{children}</p>
}

/** Who said it and when, below what they said. */
function By({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-5 flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
      {children}
    </div>
  )
}

/**
 * A message in a bubble and the answer below it without one, both from the left. An empty message
 * is left out, unless "missing" says why there is none.
 */
export function Turn({
  who,
  at,
  agent,
  answeredAt,
  asked,
  missing,
  answer,
  state,
  children,
  className,
  ...props
}: Omit<React.ComponentProps<"article">, "children"> & {
  who: string
  at?: string
  agent: string
  answeredAt?: string
  asked: Words
  missing?: string
  answer: Words
  /** Goes behind the name of the agent, such as that it is not done yet. */
  state?: React.ReactNode
  children?: React.ReactNode
}) {
  return (
    <article className={cn("grid max-w-3xl min-w-0 gap-5", className)} {...props}>
      {(asked.text || missing) && (
        <div className="grid min-w-0 justify-items-start gap-1.5">
          <div className="max-w-full min-w-0 rounded-2xl bg-muted px-4 py-2.5 [&_code]:bg-background [&_pre]:bg-background">
            {asked.text ? <Shown {...asked} /> : <Nothing>{missing}</Nothing>}
          </div>
          <By>
            <span className="font-medium break-all">{who}</span>
            {at && <span>{at}</span>}
          </By>
        </div>
      )}
      <div className="grid min-w-0 gap-2">
        {answer.text ? <Shown {...answer} /> : <Nothing>No answer</Nothing>}
        <By>
          <AgentName name={agent} className="font-medium" />
          {answeredAt && <span>{answeredAt}</span>}
          {state}
        </By>
        {children}
      </div>
    </article>
  )
}
