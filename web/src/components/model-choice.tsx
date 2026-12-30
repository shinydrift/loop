import * as React from "react"

import { Choose } from "@/components/form"
import { Said } from "@/components/parts"

/** With what it means to choose each one, as it counts at once. */
export function ModelChoice({
  data,
}: {
  data: {
    models: string[]
    own_model: string
    default_model: string
    about_models: Record<string, string>
  }
}) {
  const [model, setModel] = React.useState(data.own_model)
  return (
    <div className="grid gap-2">
      <Choose
        name="model"
        aria-label="Model"
        className="w-full"
        value={data.own_model}
        onChange={setModel}
        options={[
          { value: "", label: `As in the settings: ${data.default_model}` },
          ...data.models.map((model) => ({ value: model, label: model })),
        ]}
      />
      <Said className="text-muted-foreground">
        {data.about_models[model || data.default_model]}
      </Said>
    </div>
  )
}
