import { Form } from "@/components/form"
import { Changes, Said } from "@/components/parts"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { useRouter } from "@/lib/router"

const DONE: Record<string, string> = {
  setup: "Changes saved",
  model: "Model changed",
  restore: "Earlier version restored",
  remove: "Agent removed",
}

/** What a change would do, before it is made. */
export function ReviewDialog() {
  const { review, closeReview, busy } = useRouter()
  return (
    <Dialog open={review !== null} onOpenChange={(open) => open || closeReview()}>
      {review && (
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>{review.title}</DialogTitle>
            <DialogDescription>
              {review.changes.length
                ? "It counts from the next conversation on."
                : "Nothing has changed yet."}
            </DialogDescription>
          </DialogHeader>
          <Changes changes={review.changes} />
          {review.text && <Said>{review.text}</Said>}
          <Form
            action={`/agents/${review.name}`}
            done={DONE[review.form.find(([name]) => name === "do")?.[1] ?? ""]}
          >
            {review.form.map(([name, value], index) => (
              <input key={index} type="hidden" name={name} value={value} />
            ))}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={closeReview}>
                {review.tab === "setup" && review.changes.length ? "Keep editing" : "Cancel"}
              </Button>
              <Button
                name="sure"
                value="yes"
                disabled={busy}
                variant={
                  review.form.some(([name, value]) => name === "do" && value === "remove")
                    ? "destructive"
                    : "default"
                }
              >
                {review.button}
              </Button>
            </DialogFooter>
          </Form>
        </DialogContent>
      )}
    </Dialog>
  )
}
