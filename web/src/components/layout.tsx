import * as React from "react"
import {
  ActivityIcon,
  BotIcon,
  ChevronsUpDownIcon,
  FlaskConicalIcon,
  GraduationCapIcon,
  InboxIcon,
  InfinityIcon,
  LightbulbIcon,
  LogOutIcon,
  MessagesSquareIcon,
  MonitorIcon,
  MoonIcon,
  PlugIcon,
  SettingsIcon,
  SunIcon,
  TargetIcon,
  UserIcon,
  UsersIcon,
  WaypointsIcon,
} from "lucide-react"

import { Avatar, AvatarFallback } from "@/components/ui/avatar"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarInset,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
  SidebarTrigger,
  useSidebar,
} from "@/components/ui/sidebar"
import { type Theme, useTheme } from "@/hooks/use-theme"
import { useRouter } from "@/lib/router"
import type { Visitor } from "@/lib/types"
import { cn } from "@/lib/utils"

const GROUPS = [
  {
    title: "You",
    pages: [
      { title: "Waiting for you", path: "/waiting", icon: InboxIcon },
      { title: "Accounts and notes", path: "/you", icon: UserIcon },
    ],
  },
  {
    title: "Watch",
    pages: [
      { title: "Health", path: "/health", icon: ActivityIcon },
      { title: "Conversations", path: "/conversations", icon: MessagesSquareIcon },
      { title: "Between agents", path: "/between", icon: WaypointsIcon },
    ],
  },
  {
    title: "Manage",
    pages: [
      { title: "Agents", path: "/agents", icon: BotIcon },
      { title: "Skills", path: "/skills", icon: GraduationCapIcon },
      { title: "Connections", path: "/connections", icon: PlugIcon },
      { title: "Goals", path: "/goals", icon: TargetIcon },
    ],
  },
  {
    title: "Improve",
    pages: [
      { title: "Suggestions", path: "/suggestions", icon: LightbulbIcon },
      { title: "Evals", path: "/evals", icon: FlaskConicalIcon, isForAdmins: true },
    ],
  },
  {
    title: "Team",
    pages: [
      { title: "People", path: "/people", icon: UsersIcon },
      { title: "Settings", path: "/settings", icon: SettingsIcon },
    ],
  },
]

const isIn = (path: string, section: string) => path === section || path.startsWith(`${section}/`)

export function Logo({ className }: { className?: string }) {
  return (
    <div
      className={cn(
        "flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground",
        className
      )}
    >
      <InfinityIcon className="size-5" />
    </div>
  )
}

function Navigation({ visitor }: { visitor: Visitor }) {
  const { path } = useRouter()
  const { setOpenMobile } = useSidebar()
  return (
    <Sidebar>
      <SidebarHeader>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton size="lg" asChild>
              <a href="/health" onClick={() => setOpenMobile(false)}>
                <Logo />
                <span className="grid leading-tight">
                  <span className="truncate font-semibold">loop</span>
                  <span className="truncate text-xs text-muted-foreground">Agents at work</span>
                </span>
              </a>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>
      <SidebarContent>
        <nav aria-label="Main">
          {GROUPS.map((group) => (
            <SidebarGroup key={group.title}>
              <SidebarGroupLabel>{group.title}</SidebarGroupLabel>
              <SidebarMenu>
                {group.pages
                  .filter((page) => !page.isForAdmins || visitor.is_admin)
                  .map((page) => {
                    const isActive = isIn(path, page.path)
                    return (
                      <SidebarMenuItem key={page.path}>
                        <SidebarMenuButton asChild isActive={isActive} tooltip={page.title}>
                          <a
                            href={page.path}
                            aria-current={isActive ? "page" : undefined}
                            onClick={() => setOpenMobile(false)}
                          >
                            <page.icon />
                            <span>{page.title}</span>
                          </a>
                        </SidebarMenuButton>
                      </SidebarMenuItem>
                    )
                  })}
              </SidebarMenu>
            </SidebarGroup>
          ))}
        </nav>
      </SidebarContent>
      <SidebarFooter>
        <SidebarMenu>
          <SidebarMenuItem>
            <UserMenu visitor={visitor} />
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarFooter>
    </Sidebar>
  )
}

function UserMenu({ visitor }: { visitor: Visitor }) {
  const { isMobile } = useSidebar()
  const signOut = React.useRef<HTMLFormElement>(null)
  return (
    <>
      <form ref={signOut} method="post" action="/sign-out" />
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <SidebarMenuButton size="lg" aria-label="Your account">
            <Avatar className="rounded-lg">
              <AvatarFallback className="rounded-lg border bg-background">
                {visitor.person.slice(0, 2).toUpperCase()}
              </AvatarFallback>
            </Avatar>
            <span className="grid min-w-0 flex-1 text-left leading-tight">
              <span className="truncate font-medium">{visitor.person}</span>
              <span className="truncate text-xs text-muted-foreground">
                {visitor.is_admin ? "Admin" : "Member"}
              </span>
            </span>
            <ChevronsUpDownIcon className="ml-auto" />
          </SidebarMenuButton>
        </DropdownMenuTrigger>
        <DropdownMenuContent
          side={isMobile ? "top" : "right"}
          align="end"
          className="w-(--radix-dropdown-menu-trigger-width) min-w-56"
        >
          <DropdownMenuLabel>
            <div className="truncate">{visitor.person}</div>
            <div className="text-xs font-normal text-muted-foreground">
              Times are in {visitor.timezone}
            </div>
          </DropdownMenuLabel>
          <DropdownMenuSeparator />
          <DropdownMenuItem onSelect={() => signOut.current?.requestSubmit()}>
            <LogOutIcon />
            Sign out
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </>
  )
}

const THEMES: { value: Theme; title: string; icon: typeof SunIcon }[] = [
  { value: "light", title: "Light", icon: SunIcon },
  { value: "dark", title: "Dark", icon: MoonIcon },
  { value: "system", title: "As this device", icon: MonitorIcon },
]

export function ThemeMenu() {
  const { theme, setTheme } = useTheme()
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon" className="size-8 max-md:size-11">
          <SunIcon className="dark:hidden" />
          <MoonIcon className="hidden dark:block" />
          <span className="sr-only">Light or dark</span>
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {THEMES.map((one) => (
          <DropdownMenuItem
            key={one.value}
            onSelect={() => setTheme(one.value)}
            className={cn(theme === one.value && "font-medium")}
            aria-current={theme === one.value || undefined}
          >
            <one.icon />
            {one.title}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/** Something is on its way, once that takes longer than a moment. */
export function Progress() {
  const { busy } = useRouter()
  if (!busy) return null
  return (
    <div
      role="progressbar"
      aria-label="Loading"
      className="fixed inset-x-0 top-0 z-[60] h-0.5 animate-in overflow-hidden delay-200 duration-300 fill-mode-both fade-in-0"
    >
      <div className="h-full w-full animate-pulse bg-primary" />
    </div>
  )
}

/** Navigation, header and each part of a page are cards next to each other, never in each other. */
export function Layout({ visitor, children }: { visitor: Visitor; children: React.ReactNode }) {
  return (
    <SidebarProvider>
      <Navigation visitor={visitor} />
      <SidebarInset>
        <div className="mx-auto flex w-full max-w-7xl min-w-0 flex-1 flex-col gap-3 p-3 pb-10 md:gap-4 md:pb-6">
          <Card className="sticky top-3 z-20 flex-row items-center gap-2 px-2 py-1 md:hidden">
            <SidebarTrigger />
            <span className="font-semibold">loop</span>
            <div className="ml-auto">
              <ThemeMenu />
            </div>
          </Card>
          {children}
        </div>
      </SidebarInset>
    </SidebarProvider>
  )
}
