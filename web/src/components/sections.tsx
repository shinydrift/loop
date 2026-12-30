import * as React from "react"

import { Card } from "@/components/ui/card"
import { cn } from "@/lib/utils"

export type Section = { id: string; title: string }

/** What is above it has to stay free: this bar, and on phones also the one with the menu. */
const MARGIN = "scroll-mt-32 md:scroll-mt-20"

/** Stays on top of a long page and leads to each of its parts. What goes by above it stays hidden. */
export function SectionBar({ sections, first }: { sections: Section[]; first?: string }) {
  const [now, setNow] = React.useState(first ?? sections[0].id)
  const bar = React.useRef<HTMLDivElement>(null)
  // While it goes to what they chose, that is the one, also if the page ends before.
  const until = React.useRef(0)
  const ids = sections.map((one) => one.id).join()

  const go = (id: string, behavior: ScrollBehavior) => {
    until.current = Date.now() + 900
    setNow(id)
    document.getElementById(id)?.scrollIntoView({ behavior })
  }

  React.useEffect(() => {
    // Whoever comes for one part of it.
    const wanted = location.hash.slice(1) || first
    if (wanted && ids.split(",").includes(wanted)) go(wanted, "instant")
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  React.useEffect(() => {
    const look = () => {
      if (Date.now() < until.current) return
      const line = (bar.current?.getBoundingClientRect().bottom ?? 0) + 40
      const all = ids.split(",")
      const passed = all.filter(
        (id) => (document.getElementById(id)?.getBoundingClientRect().top ?? Infinity) <= line
      )
      setNow(passed.at(-1) ?? all[0])
    }
    window.addEventListener("scroll", look, { passive: true })
    return () => window.removeEventListener("scroll", look)
  }, [ids])

  React.useEffect(() => {
    // On a phone, the bar itself is too long. Never moves the page.
    const list = bar.current?.querySelector<HTMLElement>("nav")
    const link = list?.querySelector<HTMLElement>("[aria-current]")
    if (list && link) list.scrollTo({ left: link.offsetLeft - 48, behavior: "smooth" })
  }, [now])

  return (
    <div
      ref={bar}
      className="sticky top-[4.125rem] z-10 -mt-3 bg-muted pt-3 dark:bg-background md:top-0"
    >
      <Card className="overflow-hidden p-1.5 shadow-sm">
        <nav
          aria-label="On this page"
          className="relative flex gap-1 overflow-x-auto [scrollbar-width:none]"
        >
          {sections.map((one) => (
            <a
              key={one.id}
              href={`#${one.id}`}
              aria-current={now === one.id || undefined}
              onClick={(event) => {
                event.preventDefault()
                history.replaceState(history.state, "", `#${one.id}`)
                const still = matchMedia("(prefers-reduced-motion: reduce)").matches
                go(one.id, still ? "instant" : "smooth")
              }}
              className={cn(
                "rounded-md px-3 py-1.5 text-sm font-medium whitespace-nowrap text-muted-foreground transition-colors outline-none hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring/50 max-md:py-2.5",
                now === one.id && "bg-muted text-foreground"
              )}
            >
              {one.title}
            </a>
          ))}
        </nav>
      </Card>
    </div>
  )
}

export function SectionPart({ id, className, ...props }: React.ComponentProps<"section">) {
  return <section id={id} className={cn("min-w-0", MARGIN, className)} {...props} />
}
