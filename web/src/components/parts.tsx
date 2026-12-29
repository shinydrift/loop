import * as React from "react"
import { ChevronLeftIcon, ChevronRightIcon, CircleAlertIcon, type LucideIcon } from "lucide-react"

import { Alert, AlertDescription } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { SidebarTrigger } from "@/components/ui/sidebar"
import { Empty, EmptyDescription, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import type { Change } from "@/lib/types"
import { cn } from "@/lib/utils"

/** The parts that several pages have in common. */

/** The card on top of a page: where they are, what they can choose there, and its tabs. */
export function PageHead({
  title,
  icon,
  above,
  children,
  actions,
  below,
}: {
  title: string
  icon?: React.ReactNode
  /** The list that this page belongs to. */
  above?: { title: string; path: string }
  children?: React.ReactNode
  actions?: React.ReactNode
  below?: React.ReactNode
}) {
  return (
    <Card className="gap-4 px-5 py-4 md:px-4">
      <title>{`${title} · loop`}</title>
      <div className="flex flex-wrap items-start gap-x-4 gap-y-3">
        <SidebarTrigger className="mt-0.5 -mr-1 max-md:hidden" />
        <div className="min-w-0 flex-1 basis-72 space-y-1">
          {above && (
            <a
              href={above.path}
              className="flex w-fit items-center gap-1 text-sm text-muted-foreground transition-colors hover:text-foreground max-md:py-1"
            >
              <ChevronLeftIcon className="size-4" />
              {above.title}
            </a>
          )}
          <h1
            tabIndex={-1}
            className={cn(
              "text-xl font-semibold tracking-tight break-words outline-none",
              icon && "flex items-center gap-2.5 py-1"
            )}
          >
            {icon}
            {title}
          </h1>
          {children && (
            <div className="max-w-3xl text-sm text-pretty text-muted-foreground">{children}</div>
          )}
        </div>
        <div className="flex min-w-0 flex-wrap items-center gap-2 max-md:w-full empty:max-md:hidden">
          {actions}
        </div>
      </div>
      {below && <div className="flex flex-wrap items-center gap-3 border-t pt-4">{below}</div>}
    </Card>
  )
}

export function OutcomeBadge({ outcome, className }: { outcome: string; className?: string }) {
  const variant =
    outcome === "Failed"
      ? "destructive"
      : outcome.startsWith("Waiting")
        ? "warning"
        : outcome === "In progress"
          ? "info"
          : outcome === "Done"
            ? "success"
            : "secondary"
  return (
    <Badge variant={variant} className={className}>
      {outcome}
    </Badge>
  )
}

export function Nothing({
  icon: Icon,
  title,
  children,
}: {
  icon: LucideIcon
  title: string
  children?: React.ReactNode
}) {
  return (
    <Empty>
      <EmptyMedia>
        <Icon />
      </EmptyMedia>
      <div className="space-y-1">
        <EmptyTitle>{title}</EmptyTitle>
        {children && <EmptyDescription>{children}</EmptyDescription>}
      </div>
    </Empty>
  )
}

/** What went wrong. It is a card, but not where it is in one already. */
export function Problem({
  children,
  isInCard = false,
}: {
  children: React.ReactNode
  isInCard?: boolean
}) {
  return (
    <Alert
      variant="destructive"
      className={cn(isInCard && "rounded-none border-0 bg-transparent p-0")}
    >
      <CircleAlertIcon />
      <AlertDescription>{children}</AlertDescription>
    </Alert>
  )
}

export function Pager({ newest, more }: { newest: string | null; more: string | null }) {
  if (!newest && !more) return null
  return (
    <nav aria-label="More of the list" className="flex items-center justify-end gap-2">
      {newest && (
        <Button asChild variant="outline" size="sm">
          <a href={newest}>
            <ChevronLeftIcon />
            Newest
          </a>
        </Button>
      )}
      {more && (
        <Button asChild variant="outline" size="sm">
          <a href={more}>
            Older
            <ChevronRightIcon />
          </a>
        </Button>
      )}
    </nav>
  )
}

/** A card with a table or a list from edge to edge. */
export function ListCard({
  title,
  about,
  children,
  className,
}: {
  title: string
  about?: React.ReactNode
  children: React.ReactNode
  className?: string
}) {
  return (
    <Card className={cn("gap-4 overflow-hidden pt-5 pb-0", className)}>
      <CardHeader className="flex flex-col gap-1.5">
        <CardTitle>{title}</CardTitle>
        {about && <CardDescription>{about}</CardDescription>}
      </CardHeader>
      <CardContent className="border-t px-0">{children}</CardContent>
    </Card>
  )
}

export function Stat({
  title,
  value,
  about,
  icon: Icon,
  tone,
}: {
  title: string
  value: string
  about: React.ReactNode
  icon?: LucideIcon
  tone?: "bad" | "wait"
}) {
  return (
    <Card className="gap-2 py-5 max-sm:py-4">
      <CardHeader className="flex items-center justify-between gap-2 px-5 max-sm:px-4">
        <CardDescription className="truncate font-medium">{title}</CardDescription>
        {Icon && (
          <Icon
            className={cn(
              "size-4 shrink-0 text-muted-foreground",
              tone === "bad" && "text-destructive",
              tone === "wait" && "text-amber-600 dark:text-amber-400"
            )}
          />
        )}
      </CardHeader>
      <CardContent className="px-5 max-sm:px-4">
        <div className="text-2xl font-semibold tracking-tight tabular-nums">{value}</div>
        <div className="mt-1 text-xs break-words text-muted-foreground">{about}</div>
      </CardContent>
    </Card>
  )
}

/** Text as somebody wrote it, never as markup. For what is Markdown, there is Markdown. */
export function Said({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      className={cn("text-sm leading-relaxed break-words whitespace-pre-wrap", className)}
      {...props}
    />
  )
}

export function Changes({ changes }: { changes: Change[] }) {
  return (
    <div className="grid min-w-0 gap-4">
      {changes.map((change, index) => (
        <div key={index} className="grid min-w-0 gap-2">
          <div className="text-sm font-medium">{change.what}</div>
          {change.lines.length ? (
            <div className="max-h-80 overflow-auto font-mono text-xs leading-relaxed">
              {change.lines.map((line, number) => {
                const goes = line.startsWith("-")
                return (
                  <div
                    key={number}
                    className={cn(
                      "flex gap-2 px-3 py-1",
                      goes
                        ? "bg-red-500/10 text-red-900 dark:text-red-300"
                        : "bg-emerald-500/10 text-emerald-900 dark:text-emerald-300"
                    )}
                  >
                    <span className="select-none">{line[0]}</span>
                    <span className="min-w-0 break-words whitespace-pre-wrap">{line.slice(1)}</span>
                  </div>
                )
              })}
            </div>
          ) : (
            <div className="grid gap-4 sm:grid-cols-2">
              {[
                ["Before", change.now],
                ["After", change.then],
              ].map(([name, text]) => (
                <div key={name} className="min-w-0 border-l-2 pl-3">
                  <div className="text-xs text-muted-foreground">{name}</div>
                  <Said>{text}</Said>
                </div>
              ))}
            </div>
          )}
        </div>
      ))}
    </div>
  )
}
