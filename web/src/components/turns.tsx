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
function By({ children, className }: { children: React.ReactNode; className?: string }) {
  return (
    <div
      className={cn(
        "flex min-h-5 flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground",
        className
      )}
    >
      {children}
    </div>
  )
}

/** For the right end of the row below an answer. */
export function AnsweredBy({
  agent,
  at,
  children,
}: {
  agent: string
  at?: string
  /** Such as that it is not done yet. */
  children?: React.ReactNode
}) {
  return (
    <By className="ml-auto justify-end">
      {children}
      <AgentName name={agent} className="font-medium" />
      {at && <span>{at}</span>}
    </By>
  )
}

/**
 * A message in a bubble and the answer below it without one, both from the left. An empty message
 * is left out, unless "missing" says why there is none.
 */
export function Turn({
  who,
  at,
  asked,
  missing,
  answer,
  children,
  className,
  ...props
}: Omit<React.ComponentProps<"article">, "children"> & {
  who: string
  at?: string
  asked: Words
  missing?: string
  answer: Words
  /** The row below the answer. */
  children?: React.ReactNode
}) {
  return (
    <article className={cn("grid max-w-3xl min-w-0 gap-5", className)} {...props}>
      {(asked.text || missing) && (
        <div className="grid min-w-0 justify-items-start gap-1.5">
          <div className="max-w-full min-w-0 rounded-2xl bg-muted px-4 py-2.5 [&_code]:bg-background [&_pre]:bg-background">
            {asked.text ? <Shown {...asked} /> : <Nothing>{missing}</Nothing>}
          </div>
          {/* In line with the text in the bubble. */}
          <By className="px-4">
            <span className="font-medium break-all">{who}</span>
            {at && <span>{at}</span>}
          </By>
        </div>
      )}
      <div className="grid min-w-0 gap-2">
        {answer.text ? <Shown {...answer} /> : <Nothing>No answer</Nothing>}
        {children}
      </div>
    </article>
  )
}
