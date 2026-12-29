// Sets light or dark before the page is drawn. As chosen, or else as the computer is set.
;(() => {
  let chosen = null
  try {
    chosen = localStorage.getItem("theme")
  } catch {}
  const dark = chosen ? chosen === "dark" : matchMedia("(prefers-color-scheme: dark)").matches
  document.documentElement.classList.toggle("dark", dark)
})()
