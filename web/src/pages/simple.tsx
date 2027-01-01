import { InfoIcon } from "lucide-react"

import { ThemeMenu } from "@/components/layout"
import { Logo } from "@/components/logo"
import { PageHead } from "@/components/parts"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader } from "@/components/ui/card"
import { useRouter } from "@/lib/router"

export function NotePage({ title, text }: { title: string; text: string }) {
  const { payload } = useRouter()
  if (!payload.visitor) {
    return (
      <main className="flex min-h-svh items-center justify-center bg-muted p-6 dark:bg-background">
        <title>{`${title} · loop`}</title>
        <Card className="w-full max-w-sm">
          <CardHeader className="justify-items-center gap-3 text-center">
            <Logo className="size-10" />
            <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
            <CardDescription>{text}</CardDescription>
          </CardHeader>
        </Card>
      </main>
    )
  }
  return (
    <>
      <PageHead title={title} />
      <Card>
        <CardContent className="flex items-start gap-3 text-sm">
          <InfoIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
          <p className="min-w-0 break-words">{text}</p>
        </CardContent>
      </Card>
    </>
  )
}

export function SignInPage({ text, link }: { text: string; link: string }) {
  return (
    <main className="flex min-h-svh flex-col items-center justify-center bg-muted p-6 dark:bg-background">
      <title>Sign in · loop</title>
      <div className="fixed top-4 right-4">
        <ThemeMenu />
      </div>
      <Card className="w-full max-w-sm">
        <CardHeader className="justify-items-center gap-3 text-center">
          <Logo className="size-10" />
          <h1 tabIndex={-1} className="text-xl font-semibold tracking-tight outline-none">
            Welcome to loop
          </h1>
          <CardDescription>{text}</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4">
          <Button asChild size="lg">
            <a href={link}>
              <Google />
              Sign in with Google
            </a>
          </Button>
          <p className="text-center text-xs text-balance text-muted-foreground">
            Use the address that loop knows you by, such as the one you have in Slack.
          </p>
        </CardContent>
      </Card>
    </main>
  )
}

function Google() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden>
      <path
        fill="currentColor"
        d="M12.48 10.92v3.28h7.84c-.24 1.84-.853 3.187-1.787 4.133-1.147 1.147-2.933 2.4-6.053 2.4-4.827 0-8.6-3.893-8.6-8.72s3.773-8.72 8.6-8.72c2.6 0 4.507 1.027 5.907 2.347l2.307-2.307C18.747 1.44 16.133 0 12.48 0 5.867 0 .307 5.387.307 12s5.56 12 12.173 12c3.573 0 6.267-1.173 8.373-3.36 2.16-2.16 2.84-5.213 2.84-7.667 0-.76-.053-1.467-.173-2.053H12.48z"
      />
    </svg>
  )
}
