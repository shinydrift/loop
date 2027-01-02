import * as React from "react"
import { createRoot } from "react-dom/client"

import { SaveState } from "@/components/auto-form"
import { Layout, Progress } from "@/components/layout"
import { ReviewDialog } from "@/components/review"
import { Toaster } from "@/components/ui/sonner"
import { RouterProvider, useRouter } from "@/lib/router"
import type { Payload } from "@/lib/types"
import { AgentPage } from "@/pages/agent"
import { AgentsPage } from "@/pages/agents"
import { ConversationPage } from "@/pages/conversation"
import { ConversationsPage } from "@/pages/conversations"
import { EvalPage } from "@/pages/eval"
import { EvalRunPage } from "@/pages/eval-run"
import { AgentEvalsPage, EvalsPage } from "@/pages/evals"
import { GoalPage, GoalsPage } from "@/pages/goals"
import { HealthPage } from "@/pages/health"
import { NotePage, SignInPage } from "@/pages/simple"
import { ConnectionPage, ConnectionsPage } from "@/pages/connections"
import { PeoplePage } from "@/pages/people"
import { PluginPage, PluginsPage } from "@/pages/plugins"
import { SettingsPage } from "@/pages/settings"
import { SkillPage, SkillsPage } from "@/pages/skills"
import { SuggestionsPage } from "@/pages/suggestions"
import { WaitingPage } from "@/pages/waiting"
import { WorkItemPage, WorkPage } from "@/pages/work"
import "@/index.css"

function Page({ payload }: { payload: Payload }) {
  const isAdmin = payload.visitor?.is_admin ?? false
  // A name can change while somebody edits, which is no reason to begin anew.
  const { visitId } = useRouter()
  switch (payload.page) {
    case "health":
      return <HealthPage data={payload.data} isAdmin={isAdmin} />
    case "conversations":
      return <ConversationsPage data={payload.data} isAdmin={isAdmin} />
    case "conversation":
      return <ConversationPage key={payload.data.turn.thread} data={payload.data} />
    case "agents":
      return <AgentsPage data={payload.data} isAdmin={isAdmin} />
    case "agent":
      return <AgentPage key={visitId} data={payload.data} isAdmin={isAdmin} />
    case "goals":
      return <GoalsPage data={payload.data} />
    case "goal":
      return <GoalPage key={visitId} data={payload.data} isAdmin={isAdmin} />
    case "evals":
      return <EvalsPage data={payload.data} />
    case "agent_evals":
      return <AgentEvalsPage key={payload.data.agent} data={payload.data} isAdmin={isAdmin} />
    case "eval":
      return <EvalPage key={visitId} data={payload.data} />
    case "eval_run":
      return <EvalRunPage key={payload.data.run.id} data={payload.data} />
    case "suggestions":
      return <SuggestionsPage data={payload.data} isAdmin={isAdmin} />
    case "skills":
      return <SkillsPage data={payload.data} isAdmin={isAdmin} />
    case "skill":
      return <SkillPage key={visitId} data={payload.data} isAdmin={isAdmin} />
    case "plugins":
      return <PluginsPage data={payload.data} isAdmin={isAdmin} />
    case "plugin":
      return <PluginPage key={visitId} data={payload.data} isAdmin={isAdmin} />
    case "people":
      return <PeoplePage data={payload.data} isAdmin={isAdmin} />
    case "settings":
      return <SettingsPage data={payload.data} isAdmin={isAdmin} />
    case "connections":
      return <ConnectionsPage data={payload.data} isAdmin={isAdmin} />
    case "connection":
      return <ConnectionPage key={visitId} data={payload.data} isAdmin={isAdmin} />
    case "waiting":
      return <WaitingPage data={payload.data} />
    case "work":
      return <WorkPage data={payload.data} isAdmin={isAdmin} />
    case "work_item":
      return <WorkItemPage key={payload.data.number} data={payload.data} />
    case "note":
      return <NotePage {...payload.data} />
    case "sign_in":
      return <SignInPage {...payload.data} />
    case "leave":
    case "review":
      // Forms are only sent by the pages above, and those show it over themselves.
      return null
  }
}

function App() {
  const { payload } = useRouter()
  const page = <Page payload={payload} />
  return (
    <>
      <Progress />
      {payload.visitor ? <Layout visitor={payload.visitor}>{page}</Layout> : page}
      <ReviewDialog />
      <SaveState />
      <Toaster />
    </>
  )
}

const first = JSON.parse(document.getElementById("page")!.textContent!) as Payload

createRoot(document.getElementById("app")!).render(
  <React.StrictMode>
    <RouterProvider first={first}>
      <App />
    </RouterProvider>
  </React.StrictMode>
)
