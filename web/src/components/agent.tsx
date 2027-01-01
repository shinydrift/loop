import * as React from "react"
import {
  BellIcon,
  BookOpenIcon,
  BotIcon,
  BrainIcon,
  BugIcon,
  CalendarIcon,
  ChartColumnIcon,
  CodeIcon,
  DatabaseIcon,
  DollarSignIcon,
  FileTextIcon,
  GitPullRequestIcon,
  GlobeIcon,
  HeadsetIcon,
  HeartIcon,
  type LucideIcon,
  MailIcon,
  MegaphoneIcon,
  MessageCircleIcon,
  PackageIcon,
  PenLineIcon,
  PhoneIcon,
  ReceiptIcon,
  ScaleIcon,
  SearchIcon,
  ShieldIcon,
  ShoppingCartIcon,
  SparklesIcon,
  StoreIcon,
  TruckIcon,
  UsersIcon,
  UtensilsIcon,
  WrenchIcon,
} from "lucide-react"

import { LoopIcon } from "@/components/logo"
import { useRouter } from "@/lib/router"
import type { Look } from "@/lib/types"
import { cn } from "@/lib/utils"

/** What there is to choose from. The names are those in src/loop_server/looks.py. */
export const ICONS: Record<string, LucideIcon> = {
  bot: BotIcon,
  sparkles: SparklesIcon,
  brain: BrainIcon,
  message: MessageCircleIcon,
  mail: MailIcon,
  phone: PhoneIcon,
  headset: HeadsetIcon,
  users: UsersIcon,
  cart: ShoppingCartIcon,
  store: StoreIcon,
  package: PackageIcon,
  truck: TruckIcon,
  utensils: UtensilsIcon,
  dollar: DollarSignIcon,
  receipt: ReceiptIcon,
  chart: ChartColumnIcon,
  search: SearchIcon,
  globe: GlobeIcon,
  book: BookOpenIcon,
  file: FileTextIcon,
  pen: PenLineIcon,
  calendar: CalendarIcon,
  bell: BellIcon,
  megaphone: MegaphoneIcon,
  code: CodeIcon,
  "pull-request": GitPullRequestIcon,
  bug: BugIcon,
  database: DatabaseIcon,
  wrench: WrenchIcon,
  shield: ShieldIcon,
  scale: ScaleIcon,
  heart: HeartIcon,
}

export const COLORS: Record<string, string> = {
  gray: "bg-muted-foreground/15 text-foreground",
  red: "bg-red-500/15 text-red-700 dark:text-red-300",
  orange: "bg-orange-500/15 text-orange-700 dark:text-orange-300",
  amber: "bg-amber-500/20 text-amber-700 dark:text-amber-300",
  green: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
  teal: "bg-cyan-500/15 text-cyan-700 dark:text-cyan-300",
  blue: "bg-blue-500/15 text-blue-700 dark:text-blue-300",
  violet: "bg-violet-500/15 text-violet-700 dark:text-violet-300",
  pink: "bg-pink-500/15 text-pink-700 dark:text-pink-300",
}

export const UNCHOSEN: Look = { icon: "bot", color: "gray" }

const SIZES = {
  sm: "size-5 rounded-md [&>svg]:size-3",
  lg: "size-9 rounded-lg [&>svg]:size-4.5",
}

/** The icon in its color. loop itself always has its own. */
export function AgentIcon({
  name,
  look,
  size = "sm",
  className,
}: {
  name: string
  /** To show another one than it has. */
  look?: Look
  size?: keyof typeof SIZES
  className?: string
}) {
  const { payload } = useRouter()
  const isItself = name === "loop"
  const { icon, color } = look ?? payload.visitor?.looks[name] ?? UNCHOSEN
  const Icon = isItself ? LoopIcon : (ICONS[icon] ?? BotIcon)
  return (
    <span
      aria-hidden
      className={cn(
        "flex shrink-0 items-center justify-center",
        SIZES[size],
        isItself ? "bg-primary text-primary-foreground" : (COLORS[color] ?? COLORS.gray),
        className
      )}
    >
      <Icon />
    </span>
  )
}

/** The name of an agent with its icon, in a line of text or a cell of a table. */
export function AgentName({ name, className }: { name: string; className?: string }) {
  return (
    <span className={cn("inline-flex max-w-full items-center gap-1.5 align-middle", className)}>
      <AgentIcon name={name} />
      <span className="min-w-0 break-words">{name}</span>
    </span>
  )
}

/** One of several to choose from, in a form. */
export function LookPicker({ look, onChange }: { look: Look; onChange: (look: Look) => void }) {
  return (
    <>
      <fieldset>
        <legend className="mb-2 text-sm font-medium">Color</legend>
        <div className="flex flex-wrap gap-1.5">
          {Object.entries(COLORS).map(([color, style]) => (
            <Option
              key={color}
              name="color"
              value={color}
              isOn={look.color === color}
              onPick={() => onChange({ ...look, color })}
              className={style}
            >
              <span className="size-3 rounded-full bg-current" />
            </Option>
          ))}
        </div>
      </fieldset>
      <fieldset>
        <legend className="mb-2 text-sm font-medium">Icon</legend>
        <div className="flex flex-wrap gap-1.5">
          {Object.entries(ICONS).map(([icon, Icon]) => (
            <Option
              key={icon}
              name="icon"
              value={icon}
              isOn={look.icon === icon}
              onPick={() => onChange({ ...look, icon })}
              className={look.icon === icon ? COLORS[look.color] : "text-muted-foreground"}
            >
              <Icon className="size-4" />
            </Option>
          ))}
        </div>
      </fieldset>
    </>
  )
}

function Option({
  name,
  value,
  isOn,
  onPick,
  className,
  children,
}: {
  name: string
  value: string
  isOn: boolean
  onPick: () => void
  className?: string
  children: React.ReactNode
}) {
  return (
    <label
      title={value.replace("-", " ")}
      className={cn(
        "relative flex size-8 cursor-pointer items-center justify-center rounded-md transition-shadow hover:ring-1 hover:ring-border has-checked:ring-2 has-checked:ring-foreground has-focus-visible:outline-2 has-focus-visible:outline-offset-4 has-focus-visible:outline-ring max-md:size-10",
        className
      )}
    >
      <input
        type="radio"
        name={name}
        value={value}
        checked={isOn}
        onChange={onPick}
        aria-label={value.replace("-", " ")}
        className="absolute inset-0 cursor-pointer appearance-none rounded-md outline-none"
      />
      {children}
    </label>
  )
}
