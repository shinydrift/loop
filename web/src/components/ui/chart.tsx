import * as React from "react"
import * as RechartsPrimitive from "recharts"

import { cn } from "@/lib/utils"

export type ChartConfig = Record<string, { label: React.ReactNode; color: string }>

/** The colors of the config are there for the chart as --color-<key>. */
function ChartContainer({
  className,
  children,
  config,
  style,
  ...props
}: React.ComponentProps<"div"> & {
  config: ChartConfig
  children: React.ComponentProps<typeof RechartsPrimitive.ResponsiveContainer>["children"]
}) {
  const colors = Object.fromEntries(
    Object.entries(config).map(([key, { color }]) => [`--color-${key}`, color])
  )
  return (
    <div
      data-slot="chart"
      className={cn(
        "flex aspect-video justify-center text-xs [&_.recharts-cartesian-axis-tick_text]:fill-muted-foreground [&_.recharts-cartesian-grid_line]:stroke-border/60 [&_.recharts-rectangle.recharts-tooltip-cursor]:fill-muted [&_.recharts-reference-line_line]:stroke-muted-foreground [&_.recharts-sector]:outline-hidden [&_.recharts-surface]:outline-hidden",
        className
      )}
      style={{ ...colors, ...style } as React.CSSProperties}
      {...props}
    >
      <RechartsPrimitive.ResponsiveContainer>{children}</RechartsPrimitive.ResponsiveContainer>
    </div>
  )
}

const ChartTooltip = RechartsPrimitive.Tooltip

function ChartTooltipBox({
  title,
  rows,
}: {
  title: React.ReactNode
  rows: { key: string; label: React.ReactNode; value: React.ReactNode; color?: string }[]
}) {
  return (
    <div className="grid min-w-[8rem] items-start gap-1.5 rounded-lg border border-border/50 bg-background px-2.5 py-1.5 text-xs shadow-xl">
      <div className="font-medium">{title}</div>
      <div className="grid gap-1.5">
        {rows.map((row) => (
          <div key={row.key} className="flex w-full items-center gap-2">
            {row.color && (
              <div
                className="size-2.5 shrink-0 rounded-[2px]"
                style={{ backgroundColor: row.color }}
              />
            )}
            <span className="flex-1 text-muted-foreground">{row.label}</span>
            <span className="font-mono font-medium text-foreground tabular-nums">{row.value}</span>
          </div>
        ))}
      </div>
    </div>
  )
}

function ChartLegend({ config }: { config: ChartConfig }) {
  return (
    <div className="flex flex-wrap items-center gap-4 text-xs">
      {Object.entries(config).map(([key, { label, color }]) => (
        <div key={key} className="flex items-center gap-1.5">
          <div className="size-2 shrink-0 rounded-[2px]" style={{ backgroundColor: color }} />
          {label}
        </div>
      ))}
    </div>
  )
}

export { ChartContainer, ChartTooltip, ChartTooltipBox, ChartLegend }
