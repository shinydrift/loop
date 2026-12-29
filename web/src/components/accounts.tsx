import * as React from "react"

import { Form } from "@/components/form"
import { ListCard, Problem } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { useRouter } from "@/lib/router"
import type { Account, Connections } from "@/lib/types"

/** The accounts of whoever looks, and nobody else's. */
export function Accounts({ data }: { data: Connections }) {
  return (
    <>
      {data.code && <Code code={data.code} />}
      <ListCard
        title="Your accounts"
        about="Only you see these. Agents use them only when they work for you."
      >
        <ul className="divide-y">
          {data.accounts.map((one) => (
            <AccountRow key={one.service} one={one} />
          ))}
        </ul>
      </ListCard>
    </>
  )
}

/** What to type in at GitHub. loop asks there meanwhile, so this asks loop. */
function Code({ code }: { code: NonNullable<Connections["code"]> }) {
  const { refresh } = useRouter()
  React.useEffect(() => {
    if (code.problem) return
    const timer = setInterval(refresh, 4000)
    return () => clearInterval(timer)
  }, [code.problem, refresh])
  if (code.problem) return <Problem>{code.problem}</Problem>
  return (
    <Card>
      <CardHeader>
        <CardTitle>Enter this code at GitHub</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-wrap items-center gap-x-6 gap-y-3">
        <span className="font-mono text-2xl font-semibold tracking-widest select-all">
          {code.code}
        </span>
        <Button asChild>
          <a href={code.url} target="_blank" rel="noreferrer">
            Open GitHub
          </a>
        </Button>
        <p className="basis-full text-sm text-muted-foreground">
          It works for {code.minutes} minutes. Do not share it. This page notices once you are done.
        </p>
      </CardContent>
    </Card>
  )
}

function AccountRow({ one }: { one: Account }) {
  const { busy } = useRouter()
  const asksKey = one.how === "key" && !one.connected_at
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-3 px-6 py-4 text-sm">
      <div className="min-w-0 flex-1 basis-56 break-words">
        <span className="font-medium">{one.name}</span>
        <div className="break-words text-muted-foreground">{one.about}</div>
        {one.connected_at && (
          <div className="text-xs text-muted-foreground">
            {one.account && `${one.account}, `}since {one.connected_at}
          </div>
        )}
        {one.problem && <div className="text-xs text-muted-foreground">{one.problem}</div>}
      </div>
      {one.connected_at && <Badge variant="success">Connected</Badge>}
      {!one.problem && (
        <Form
          key={one.connected_at}
          action="/accounts"
          hidden={{ service: one.service }}
          className="flex gap-2 max-sm:w-full"
        >
          {asksKey && (
            <Input
              name="secret"
              type="password"
              aria-label={`Your key for ${one.name}`}
              placeholder="Your key"
              required
              autoComplete="off"
              className="w-48 max-sm:flex-1"
            />
          )}
          <Button
            name="do"
            value={one.connected_at ? "disconnect" : asksKey ? "key" : "connect"}
            data-done={one.connected_at ? "Disconnected" : asksKey ? "Connected" : undefined}
            variant="outline"
            size="sm"
            className="h-9"
            aria-label={`${one.connected_at ? "Disconnect" : "Connect"} ${one.name}`}
            disabled={busy}
          >
            {one.connected_at ? "Disconnect" : "Connect"}
          </Button>
        </Form>
      )}
    </li>
  )
}
