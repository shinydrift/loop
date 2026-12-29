import * as React from "react"
import { toast } from "sonner"

import type { Payload, Review } from "@/lib/types"

/**
 * The server decides what each address shows. This asks it for the data of the next page in place
 * of loading a whole one, and sends forms the same way. Links are ordinary links.
 */

type Router = {
  payload: Payload
  path: string
  busy: boolean
  /** A change to look at before it is made. */
  review: Review | null
  closeReview: () => void
  visit: (url: string, options?: { stay?: boolean }) => void
  /** Ask again for what is shown now. */
  refresh: () => void
  send: (url: string, form: URLSearchParams, done?: string) => Promise<boolean>
}

const RouterContext = React.createContext<Router | null>(null)

export function useRouter() {
  const router = React.useContext(RouterContext)
  if (!router) throw new Error("useRouter must be used within a RouterProvider.")
  return router
}

export const LOST = "The server did not answer. Try again in a moment."

/** The data of a page, without going there. */
export async function ask(url: string, options: RequestInit = {}) {
  const answer = await fetch(url, { ...options, headers: { "X-Loop-Data": "1" } })
  if (!answer.headers.get("content-type")?.startsWith("application/json")) return null
  const payload = (await answer.json()) as Partial<Payload>
  if (!payload.page) return null
  const went = new URL(answer.url)
  return { payload: payload as Payload, url: went.pathname + went.search, ok: answer.ok }
}

/** Where the page was, for when somebody comes back to it. */
function keepScroll() {
  history.replaceState({ scroll: window.scrollY }, "")
}

export function RouterProvider({ first, children }: { first: Payload; children: React.ReactNode }) {
  const [payload, setPayload] = React.useState(first)
  const [path, setPath] = React.useState(location.pathname)
  const [busy, setBusy] = React.useState(false)
  const [review, setReview] = React.useState<Review | null>(null)
  const latest = React.useRef(0)
  const scrollTo = React.useRef<number | null>(null)

  const show = React.useCallback((next: Payload, scroll: number | null) => {
    scrollTo.current = scroll
    setPayload(next)
    setPath(location.pathname)
    setReview(null)
  }, [])

  React.useLayoutEffect(() => {
    if (scrollTo.current === null) return
    window.scrollTo(0, scrollTo.current)
    scrollTo.current = null
    // For those who listen to the page, who would not notice otherwise.
    document.querySelector<HTMLElement>("h1")?.focus({ preventScroll: true })
  }, [payload])

  const load = React.useCallback(
    async (url: string, isBack: boolean, stay = false) => {
      const mine = ++latest.current
      setBusy(true)
      try {
        const got = await ask(url)
        if (mine !== latest.current) return
        if (!got) return location.assign(url)
        if (!isBack) {
          keepScroll()
          history.pushState({}, "", got.url)
        }
        show(got.payload, stay ? null : isBack ? (history.state?.scroll ?? 0) : 0)
      } catch {
        if (mine === latest.current) toast.error(LOST)
      } finally {
        if (mine === latest.current) setBusy(false)
      }
    },
    [show]
  )

  const visit = React.useCallback(
    (url: string, options: { stay?: boolean } = {}) => void load(url, false, options.stay),
    [load]
  )

  const refresh = React.useCallback(async () => {
    const mine = ++latest.current
    try {
      const got = await ask(location.pathname + location.search)
      if (got && mine === latest.current) show(got.payload, null)
    } catch {
      // There is another try soon.
    }
  }, [show])

  const send = React.useCallback(
    async (url: string, form: URLSearchParams, done?: string) => {
      const mine = ++latest.current
      setBusy(true)
      try {
        const got = await ask(url, { method: "POST", body: form })
        if (mine !== latest.current) return false
        if (!got) {
          toast.error(LOST)
          return false
        }
        const { payload: next, ok } = got
        if (next.page === "review") {
          setReview(next.data)
          return false
        }
        if (next.page === "leave") {
          // To sign in at another service, which then leads back to loop.
          if (/^https?:/.test(next.data.link)) location.assign(next.data.link)
          return false
        }
        if (next.page === "note") {
          setReview(null)
          toast.error(next.data.title, { description: next.data.text })
          return false
        }
        if (ok && got.url !== location.pathname + location.search) {
          keepScroll()
          history.pushState({}, "", got.url)
        }
        const isSame = location.pathname === path
        show(next, isSame ? null : 0)
        if (ok && done) toast.success(done)
        return ok
      } catch {
        if (mine === latest.current) toast.error(LOST)
        return false
      } finally {
        if (mine === latest.current) setBusy(false)
      }
    },
    [show, path]
  )

  React.useEffect(() => {
    history.scrollRestoration = "manual"
    const onBack = () => void load(location.pathname + location.search, true)
    const onClick = (event: MouseEvent) => {
      if (event.defaultPrevented || event.button !== 0) return
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
      const link = (event.target as Element).closest?.<HTMLAnchorElement>("a[href]")
      if (!link || link.target || link.origin !== location.origin) return
      // That one leads to Google.
      if (link.pathname === "/sign-in" || (link.hash && link.pathname === location.pathname)) return
      event.preventDefault()
      void load(link.pathname + link.search, false, link.dataset.stay !== undefined)
    }
    window.addEventListener("popstate", onBack)
    document.addEventListener("click", onClick)
    return () => {
      window.removeEventListener("popstate", onBack)
      document.removeEventListener("click", onClick)
    }
  }, [load])

  const closeReview = React.useCallback(() => setReview(null), [])
  const value = React.useMemo(
    () => ({ payload, path, busy, review, closeReview, visit, refresh, send }),
    [payload, path, busy, review, closeReview, visit, refresh, send]
  )
  return <RouterContext.Provider value={value}>{children}</RouterContext.Provider>
}
