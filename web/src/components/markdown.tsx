import ReactMarkdown, { type Components } from "react-markdown"
import remarkBreaks from "remark-breaks"
import remarkGfm from "remark-gfm"

import { cn } from "@/lib/utils"

/** Says where a link leads if its text does not, and opens it only if it may be opened. */
function link(hasLinks: boolean): Components["a"] {
  return function Link({ href, children }) {
    // Footnotes lead to a place on this page.
    if (!href || href.startsWith("#")) return <>{children}</>
    const isNamed = children !== href && children !== href.replace(/^(mailto:|https?:\/\/)/, "")
    if (!hasLinks) {
      return (
        <>
          {children}
          {isNamed && ` (${href})`}
        </>
      )
    }
    return (
      <a
        href={href}
        title={isNamed ? href : undefined}
        target="_blank"
        rel="noopener noreferrer"
        className="font-medium underline underline-offset-4"
      >
        {children}
      </a>
    )
  }
}

const PARTS: Components = {
  // A picture would tell its server that somebody reads this.
  img: ({ src, alt }) => <span>{[alt, src && `(${src})`].filter(Boolean).join(" ")}</span>,
  // Smaller than the titles of the page, and not among its headings.
  h1: ({ children }) => <p className="text-[1.15em] font-semibold">{children}</p>,
  h2: ({ children }) => <p className="text-[1.08em] font-semibold">{children}</p>,
  h3: ({ children }) => <p className="font-semibold">{children}</p>,
  h4: ({ children }) => <p className="font-semibold">{children}</p>,
  h5: ({ children }) => <p className="font-semibold">{children}</p>,
  h6: ({ children }) => <p className="font-semibold">{children}</p>,
  ul: ({ children }) => <ul className="list-disc space-y-1 pl-5">{children}</ul>,
  ol: ({ children, start }) => (
    <ol start={start} className="list-decimal space-y-1 pl-6">
      {children}
    </ol>
  ),
  li: ({ children }) => <li className="[&>ol]:mt-1 [&>p+p]:mt-2 [&>ul]:mt-1">{children}</li>,
  blockquote: ({ children }) => (
    <blockquote className="space-y-2 border-l-2 pl-3 text-muted-foreground">{children}</blockquote>
  ),
  hr: () => <hr className="border-border" />,
  code: ({ children }) => (
    <code className="rounded bg-muted px-1 py-0.5 font-mono text-[0.875em]">{children}</code>
  ),
  pre: ({ children }) => (
    <pre
      tabIndex={0}
      className="overflow-x-auto rounded-md bg-muted px-3 py-2 leading-relaxed [&>code]:bg-transparent [&>code]:p-0"
    >
      {children}
    </pre>
  ),
  table: ({ children }) => (
    <div tabIndex={0} className="overflow-x-auto">
      <table className="w-full border-collapse text-left">{children}</table>
    </div>
  ),
  th: ({ children, style }) => (
    <th style={style} className="border-b px-2 py-1.5 font-medium first:pl-0">
      {children}
    </th>
  ),
  td: ({ children, style }) => (
    <td style={style} className="border-b px-2 py-1.5 align-top first:pl-0">
      {children}
    </td>
  ),
}
const WITH_LINKS: Components = { ...PARTS, a: link(true) }
const WITHOUT_LINKS: Components = { ...PARTS, a: link(false) }
const PLUGINS = [remarkGfm, remarkBreaks]

/**
 * What an agent or a person wrote in Markdown. HTML in it is shown as text. hasLinks: only for what
 * no stranger had a hand in, as they could have an agent put something private into an address.
 */
export function Markdown({
  text,
  hasLinks = false,
  className,
}: {
  text: string
  hasLinks?: boolean
  className?: string
}) {
  return (
    <div className={cn("min-w-0 space-y-3 text-sm leading-relaxed break-words", className)}>
      <ReactMarkdown remarkPlugins={PLUGINS} components={hasLinks ? WITH_LINKS : WITHOUT_LINKS}>
        {text}
      </ReactMarkdown>
    </div>
  )
}
