import { UsersIcon } from "lucide-react"

import { Choose, Field, Form } from "@/components/form"
import { ListCard, Nothing, PageHead } from "@/components/parts"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { useRouter } from "@/lib/router"
import type { People } from "@/lib/types"

const LOOKS: Record<string, "default" | "info" | "secondary"> = {
  admin: "default",
  builder: "info",
  member: "secondary",
}

export function PeoplePage({ data, isAdmin }: { data: People; isAdmin: boolean }) {
  const { payload, send, busy } = useRouter()
  const me = payload.visitor?.person
  return (
    <>
      <PageHead title="People">
        {isAdmin
          ? "Everyone who has a role or has used loop. Whoever is in your Slack can use it, also without being here."
          : "Admins give the roles. Everyone else is a member."}
      </PageHead>
      <div className="grid items-start gap-3 md:gap-4 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <ListCard title={isAdmin ? "Who uses loop" : "Who has a role"}>
          {data.people.length ? (
            <ul className="divide-y">
              {data.people.map((one) => (
                <li
                  key={one.person}
                  className="flex flex-wrap items-center gap-x-4 gap-y-2 px-6 py-3 text-sm"
                >
                  <div className="min-w-0 flex-1 basis-48 break-words">
                    <span className="font-medium">{one.person}</span>
                    {one.person === me && <span className="text-muted-foreground"> (you)</span>}
                    <div className="text-xs text-muted-foreground">
                      {[
                        one.given_by && `Role given by ${one.given_by}`,
                        one.last_at && `Last used it ${one.last_at}`,
                      ]
                        .filter(Boolean)
                        .join(". ")}
                    </div>
                  </div>
                  {isAdmin && one.person !== me ? (
                    <Choose
                      // As it is saved, if they do not go through with it.
                      key={String(busy)}
                      aria-label={`Role of ${one.person}`}
                      className="w-32"
                      value={one.role}
                      options={data.roles}
                      onChange={(role) =>
                        void send(
                          "/people",
                          new URLSearchParams({
                            key: payload.visitor?.key ?? "",
                            person: one.person,
                            role,
                          })
                        )
                      }
                    />
                  ) : (
                    <Badge variant={LOOKS[one.role]} className="capitalize">
                      {one.role}
                    </Badge>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            <Nothing icon={UsersIcon} title="Nobody has a role yet" />
          )}
        </ListCard>
        <div className="grid gap-3 md:gap-4">
          {isAdmin && (
            <Card>
              <CardHeader>
                <CardTitle>Give someone a role</CardTitle>
              </CardHeader>
              <CardContent>
                <Form key={data.people.length} action="/people" className="grid gap-4">
                  <Field label="Email address, as in Slack">
                    {(id) => (
                      <Input id={id} name="person" type="email" required autoComplete="off" />
                    )}
                  </Field>
                  <Field label="Role">
                    {(id) => (
                      <Choose
                        id={id}
                        name="role"
                        className="w-full"
                        value="builder"
                        options={data.roles}
                      />
                    )}
                  </Field>
                  <Button variant="outline" disabled={busy}>
                    Give the role
                  </Button>
                </Form>
              </CardContent>
            </Card>
          )}
          <Card className="gap-4">
            <CardHeader>
              <CardTitle>What each role may do</CardTitle>
            </CardHeader>
            <CardContent>
              <dl className="grid gap-3 text-sm">
                {data.roles.map((one) => (
                  <div key={one.value}>
                    <dt className="font-medium">{one.label}</dt>
                    <dd className="text-muted-foreground">{one.may}</dd>
                  </div>
                ))}
              </dl>
            </CardContent>
          </Card>
        </div>
      </div>
    </>
  )
}
