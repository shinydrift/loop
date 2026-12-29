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
          <Form action={review.path} done={review.done}>
            {review.form.map(([name, value], index) => (
              <input key={index} type="hidden" name={name} value={value} />
            ))}
            <DialogFooter>
              <Button type="button" variant="outline" onClick={closeReview}>
                {review.goes_on ? "Keep editing" : "Cancel"}
              </Button>
              {review.can_try && (
                <Button name="try" value="yes" variant="outline" disabled={busy} data-done="">
                  Test it first
                </Button>
              )}
              <Button
                name="sure"
                value="yes"
                disabled={busy}
                variant={review.is_removal ? "destructive" : "default"}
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
