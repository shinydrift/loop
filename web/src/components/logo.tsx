import { cn } from "@/lib/utils"

/** The sign of loop, in the color of the text around it. The same line is in public/icon.svg. */
export function LoopIcon({ className }: { className?: string }) {
  return (
    <svg
      viewBox="16 11 168 168"
      fill="none"
      stroke="currentColor"
      strokeWidth={20}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
      className={className}
    >
      <path d="M36 156C92 156 142 116 142 74C142 46 126 34 110 34C90 34 78 52 78 82C78 126 104 156 164 156" />
    </svg>
  )
}

export function Logo({ className }: { className?: string }) {
  return (
    <div
      className={cn(
        "flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground",
        className
      )}
    >
      <LoopIcon className="size-2/3" />
    </div>
  )
}
