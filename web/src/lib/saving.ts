import * as React from "react"

/**
 * What people edit saves by itself. Each form that does so registers here, so that the page can
 * say how it stands, and nothing is left behind when somebody goes on to another page.
 */

type Saver = {
  isDirty: () => boolean
  /** Resolves to what is in the way, or to nothing once all is saved. */
  save: () => Promise<string>
  /** While the page closes. Whether it could still be sent. */
  saveLast: () => boolean
}

export type State = { is: "idle" | "saving" | "saved" | "missing" | "problem"; text: string }

const IDLE: State = { is: "idle", text: "" }
// What people should see first, if several forms have something to say.
const ORDER: State["is"][] = ["problem", "missing", "saving", "saved", "idle"]

const savers = new Map<string, Saver>()
const states = new Map<string, State>()
const listeners = new Set<() => void>()
let shown = IDLE

function changed() {
  shown = [...states.values()].sort((a, b) => ORDER.indexOf(a.is) - ORDER.indexOf(b.is))[0] ?? IDLE
  listeners.forEach((listener) => listener())
}

export function setState(id: string, state: State) {
  states.set(id, state)
  changed()
}

export function register(id: string, saver: Saver) {
  savers.set(id, saver)
  return () => {
    savers.delete(id)
    states.delete(id)
    changed()
  }
}

/** How it stands with all that somebody edited on this page. */
export function useSaving() {
  return React.useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    () => shown
  )
}

export async function saveAll() {
  for (const saver of [...savers.values()]) {
    const problem = saver.isDirty() ? await saver.save() : ""
    if (problem) return problem
  }
  return ""
}

let line: Promise<unknown> = Promise.resolve()

/** One after the other, as each has to know the version that the one before it made. */
export function inLine<T>(work: () => Promise<T>): Promise<T> {
  const mine = line.then(work, work)
  line = mine.catch(() => undefined)
  return mine
}

window.addEventListener("beforeunload", (event) => {
  const dirty = [...savers.values()].filter((one) => one.isDirty())
  // What cannot be sent any more, the browser asks about.
  if (dirty.some((one) => !one.saveLast())) event.preventDefault()
})
