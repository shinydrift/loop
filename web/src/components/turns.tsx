import type * as React from "react"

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

/**
 * A message in a bubble and the answer below it without one, both from the left. An empty message
 * is left out, unless "missing" says why there is none.
 */
export function Turn({
  who,
  at,
  agent,
  asked,
  missing,
  answer,
  children,
  className,
}: {
  who?: string
  at?: string
  agent: string
  asked: Words
  missing?: string
  answer: Words
  children?: React.ReactNode
  className?: string
}) {
  return (
    <article className={cn("grid max-w-3xl min-w-0 gap-4", className)}>
      {(asked.text || missing) && (
        <div className="grid min-w-0 justify-items-start gap-1.5">
          {who ? (
            <div className="flex flex-wrap items-baseline gap-x-2 text-xs text-muted-foreground">
              <span className="font-medium break-all">{who}</span>
              {at && <span>{at}</span>}
            </div>
          ) : (
            <span className="sr-only">The person:</span>
          )}
          <div className="max-w-full min-w-0 rounded-2xl bg-muted px-4 py-2.5 [&_code]:bg-background [&_pre]:bg-background">
            {asked.text ? <Shown {...asked} /> : <Nothing>{missing}</Nothing>}
          </div>
        </div>
      )}
      <div className="min-w-0">
        <span className="sr-only">{agent}:</span>
        {answer.text ? <Shown {...answer} /> : <Nothing>No answer</Nothing>}
      </div>
      {children}
    </article>
  )
}
