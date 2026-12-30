import * as React from "react"
import {
  ChevronLeftIcon,
  ChevronRightIcon,
  CircleAlertIcon,
  type LucideIcon,
  SearchIcon,
} from "lucide-react"

import { Alert, AlertDescription } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { SidebarTrigger } from "@/components/ui/sidebar"
import { Empty, EmptyDescription, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import type { Change } from "@/lib/types"
import { cn } from "@/lib/utils"

/** The parts that several pages have in common. */

/** The card on top of a page: where they are, what they can choose there, and its tabs. */
export function PageHead({
  title,
  edit,
  icon,
  above,
  children,
  actions,
  below,
}: {
  title: string
  /** To change the title right where it is. */
  edit?: React.ReactNode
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
            {edit || title}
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

/** Which part of a long list to show, by what somebody looks for. For more than a few entries. */
export function useFound<T>(all: T[], words: (one: T) => string, size = 10) {
  const [text, setText] = React.useState("")
  const [page, setPage] = React.useState(0)
  const wanted = text.toLowerCase().split(/\s+/).filter(Boolean)
  const found = all.filter((one) => {
    const said = words(one).toLowerCase()
    return wanted.every((word) => said.includes(word))
  })
  const last = Math.max(0, Math.ceil(found.length / size) - 1)
  const now = Math.min(page, last)
  return {
    shown: found.slice(now * size, (now + 1) * size),
    search: (what: string, isAlways = false) =>
      (isAlways || all.length > 5) && (
        <div className="relative w-full sm:max-w-xs">
          <SearchIcon className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            type="search"
            value={text}
            onChange={(event) => {
              setText(event.target.value)
              setPage(0)
            }}
            placeholder={what}
            aria-label={what}
            className="pl-9"
          />
        </div>
      ),
    pager: found.length > size && (
      <nav
        aria-label="Pages of the list"
        className="flex items-center justify-between gap-2 border-t px-6 py-3 text-sm text-muted-foreground"
      >
        <span className="tabular-nums" role="status">
          {now * size + 1} to {Math.min((now + 1) * size, found.length)} of {found.length}
        </span>
        <span className="flex gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={now === 0}
            onClick={() => setPage(now - 1)}
          >
            <ChevronLeftIcon />
            Back
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={now === last}
            onClick={() => setPage(now + 1)}
          >
            Next
            <ChevronRightIcon />
          </Button>
        </span>
      </nav>
    ),
  }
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
