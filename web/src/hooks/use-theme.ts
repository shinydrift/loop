import * as React from "react"

export type Theme = "light" | "dark" | "system"

const listeners = new Set<() => void>()

function chosen(): Theme {
  try {
    const stored = localStorage.getItem("theme")
    return stored === "light" || stored === "dark" ? stored : "system"
  } catch {
    return "system"
  }
}

const system = window.matchMedia("(prefers-color-scheme: dark)")

function apply() {
  const theme = chosen()
  const dark = theme === "system" ? system.matches : theme === "dark"
  document.documentElement.classList.toggle("dark", dark)
}

system.addEventListener("change", apply)

/** Light, dark, or as the computer is set. public/theme.js does the same before the first draw. */
export function useTheme() {
  const theme = React.useSyncExternalStore((onChange) => {
    listeners.add(onChange)
    return () => listeners.delete(onChange)
  }, chosen)
  const setTheme = (next: Theme) => {
    try {
      if (next === "system") localStorage.removeItem("theme")
      else localStorage.setItem("theme", next)
    } catch {
      return
    }
    apply()
    listeners.forEach((one) => one())
  }
  return { theme, setTheme }
}
