import * as React from "react"
import {
  CalendarClockIcon,
  GitPullRequestIcon,
  MailIcon,
  MessageCircleQuestionIcon,
  type LucideIcon,
} from "lucide-react"

import { useEdited } from "@/components/auto-form"
import { Choose, Field } from "@/components/form"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { useRouter } from "@/lib/router"
import type { Agent } from "@/lib/types"
import { cn } from "@/lib/utils"

/** All that can start an agent, one group for each kind. In a form that saves by itself for those
 * who may change it, and only to look at for others. */
export function Triggers({
  data,
  isAdmin,
  toEmail,
}: {
  data: Agent
  isAdmin: boolean
  /** The fields that make it an agent for the owner's email. */
  toEmail: { action: string; hidden: Record<string, string> }
}) {
  const { send, payload, busy } = useRouter()
  const edited = useEdited()
  const may = data.can_change
  const [on, setOn] = React.useState(data.triggers)
  const [days, setDays] = React.useState(data.days)
  const [time, setTime] = React.useState(data.time)
  const [timezone, setTimezone] = React.useState(data.timezone)
  const [repositories, setRepositories] = React.useState(data.repositories)

  const isMail = data.watches_inbox
  const [isTimed, isPulled] = [on.includes("schedule"), on.includes("pulls")]
  // Whoever is not an admin would give an agent tools that strangers then start.
  const isKept = !isAdmin && !data.reads_strangers && data.tools.some((one) => one.is_on)
  const flip = (name: string) => (isOn: boolean) => {
    setOn((now) => [...now.filter((one) => one !== name), ...(isOn ? [name] : [])])
    edited?.("now")
  }

  return (
    <div>
      <div className="space-y-1 px-6 pt-5 pb-3">
        <h3 className="text-sm font-medium">Triggers</h3>
        <p className="text-sm text-muted-foreground">
          What starts this agent. {!isMail && "A schedule and pull requests can both be on."}
        </p>
      </div>
      {may && on.map((one) => <input key={one} type="hidden" name="triggers" value={one} />)}

      <Trigger
        icon={MessageCircleQuestionIcon}
        title="A question"
        isOn={!isMail && !isPulled}
        about={
          isMail
            ? "Not for an agent that reads your email."
            : isPulled
              ? "Nobody can ask it while pull requests start it, as others write those. In Slack, people can still ask about a summary below it."
              : "Anyone can ask it in Slack, and loop asks it when it fits. This needs no setting."
        }
        end={<State isOn={!isMail && !isPulled} on="Always on" off="Off" />}
      />

      <Trigger
        icon={CalendarClockIcon}
        title="Schedule"
        isOn={isTimed}
        about={
          isMail
            ? "Not for an agent that reads your email."
            : "It does its job at a set time, and posts the result in Slack."
        }
        end={(id) =>
          may && !isMail ? (
            <Switch id={id} checked={isTimed} onCheckedChange={flip("schedule")} />
          ) : (
            <State isOn={isTimed} />
          )
        }
      >
        {isTimed &&
          (may ? (
            <div className="grid gap-4 sm:grid-cols-3">
              <Field label="Days">
                {(id) => (
                  <Choose
                    id={id}
                    name="days"
                    className="w-full"
                    value={days}
                    onChange={setDays}
                    options={data.all_days}
                  />
                )}
              </Field>
              {days !== "as-it-is" && (
                <>
                  <Field label="Time">
                    {(id) => (
                      <Input
                        id={id}
                        name="time"
                        type="time"
                        required
                        value={time}
                        onChange={(event) => setTime(event.target.value)}
                      />
                    )}
                  </Field>
                  <Field label="Timezone">
                    {(id) => (
                      <Input
                        id={id}
                        name="timezone"
                        required
                        value={timezone}
                        onChange={(event) => setTimezone(event.target.value)}
                        autoComplete="off"
                      />
                    )}
                  </Field>
                </>
              )}
            </div>
          ) : (
            <p className="text-sm">
              {data.all_days.find((one) => one.value === days)?.label}
              {days !== "as-it-is" && ` at ${time}`} ({timezone})
            </p>
          ))}
      </Trigger>

      <Trigger
        icon={GitPullRequestIcon}
        title="Pull requests"
        isOn={isPulled}
        about={
          isMail
            ? "Not for an agent that reads your email."
            : may && isKept
              ? "Each new pull request starts it. This agent has tools, and others write pull requests, so only an admin can switch this on. Or take its tools away first."
              : "Each new pull request in its repositories starts it, and it posts its answer in Slack."
        }
        end={(id) =>
          may && !isMail ? (
            <Switch
              id={id}
              checked={isPulled}
              disabled={isKept && !isPulled}
              onCheckedChange={flip("pulls")}
            />
          ) : (
            <State isOn={isPulled} />
          )
        }
      >
        {isPulled &&
          (may ? (
            <Field
              label="Repositories"
              hint="One on each line. It reads them with the GitHub access of whoever it runs as."
            >
              {(id) => (
                <Textarea
                  id={id}
                  name="repositories"
                  required
                  className="max-w-xl font-mono text-sm"
                  value={repositories}
                  onChange={(event) => setRepositories(event.target.value)}
                  placeholder="owner/name"
                />
              )}
            </Field>
          ) : (
            <ul className="font-mono text-xs break-all">
              {repositories.split("\n").map((one) => (
                <li key={one}>{one}</li>
              ))}
            </ul>
          ))}
      </Trigger>

      {(isTimed || isPulled) &&
        (may ? (
          <div
            className={cn(
              "ml-6 pr-6 pb-5 sm:ml-19",
              isTimed && isPulled && "border-t border-dashed pt-4"
            )}
          >
            <div className="grid gap-4 sm:grid-cols-2">
              <Field
                label="Answers go to"
                hint={
                  data.places.length
                    ? `${isTimed && isPulled ? "From both the schedule and pull requests. " : ""}These are the places in Slack where you wrote to loop.`
                    : "Write to loop in Slack once, so that it knows where answers can go."
                }
              >
                {(id) =>
                  data.places.length ? (
                    <Choose
                      id={id}
                      name="channel"
                      className="w-full"
                      value={data.channel || data.places[0].value}
                      options={data.places}
                    />
                  ) : (
                    <Input id={id} disabled placeholder="No place yet" />
                  )
                }
              </Field>
              <Field
                label="Runs as"
                hint="It uses this person's access. Anyone but you has to agree first."
              >
                {(id) => (
                  <Input
                    id={id}
                    name="runs_as"
                    type="email"
                    defaultValue={data.saved_runs_as}
                    autoComplete="off"
                  />
                )}
              </Field>
            </div>
          </div>
        ) : (
          <p className="ml-6 border-t py-4 pr-6 text-sm break-words sm:pl-13">
            It runs as {data.runs_as}.
          </p>
        ))}

      {(data.is_yours || isMail) && (
        <Trigger
          icon={MailIcon}
          title="New email"
          isOn={isMail}
          about={
            isMail
              ? "Each new email to you starts it. It can save a draft reply in your inbox, and never sends one. Only you see this agent, and it stays for email."
              : "Each new email to you starts it, and it can save a draft reply. It then is for your email alone: only you see it, nothing else starts it, and you cannot switch this off again."
          }
          end={
            isMail ? (
              <State isOn />
            ) : (
              may && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() => {
                    const fields = { ...toEmail.hidden, key: payload.visitor?.key ?? "" }
                    void send(toEmail.action, new URLSearchParams(fields))
                  }}
                >
                  Use for my email
                </Button>
              )
            )
          }
        />
      )}
    </div>
  )
}

function State({ isOn, on = "On", off = "Off" }: { isOn: boolean; on?: string; off?: string }) {
  return <Badge variant={isOn ? "success" : "secondary"}>{isOn ? on : off}</Badge>
}

/** One kind of trigger. Its own settings are below its name, once it is on. */
function Trigger({
  icon: Icon,
  title,
  about,
  isOn,
  end,
  children,
}: {
  icon: LucideIcon
  title: string
  about: string
  isOn: boolean
  end: React.ReactNode | ((id: string) => React.ReactNode)
  children?: React.ReactNode
}) {
  const id = React.useId()
  return (
    <section aria-label={title} className="ml-6 border-t py-4 pr-6 first-of-type:border-t-0">
      <div className="flex items-start gap-4">
        <span
          className={cn(
            "flex size-9 shrink-0 items-center justify-center rounded-lg transition-colors",
            isOn ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground"
          )}
        >
          <Icon className="size-4.5" />
        </span>
        <div className="min-w-0 flex-1 space-y-0.5 text-sm">
          <label htmlFor={id} className="font-medium">
            {title}
          </label>
          <p className="max-w-2xl text-muted-foreground">{about}</p>
        </div>
        <div className="flex min-h-6 shrink-0 items-center">
          {typeof end === "function" ? end(id) : end}
        </div>
      </div>
      {children && <div className="pt-4 sm:pl-13">{children}</div>}
    </section>
  )
}
