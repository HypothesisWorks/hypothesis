import { useState } from "react"
import { Patch } from "src/components/Patch"
import { Toggle } from "src/components/Toggle"
import { PatchType } from "src/utils/api"

const patchNames = { failing: "Failing", covering: "Covering" }

interface TestPatchesProps {
  nodeid: string
  // the types of patch which are available for this test
  types: PatchType[]
}

export function TestPatches({ nodeid, types }: TestPatchesProps) {
  const [type, setType] = useState(types[0])

  return (
    <div>
      <div
        style={{
          paddingTop: "10px",
          marginBottom: "10px",
          display: "flex",
          gap: "10px",
          alignItems: "center",
        }}
      >
        <Toggle
          value={type}
          onChange={setType}
          options={types.map(value => ({ value, content: patchNames[value] }))}
        />
      </div>
      <Patch key={type} type={type} nodeid={nodeid} />
    </div>
  )
}
