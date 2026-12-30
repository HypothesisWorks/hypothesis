import { useState } from "react"
import { CoverageGraph } from "src/components/graph/CoverageGraph"
import { TestTable } from "src/components/TestTable"
import { useData } from "src/context/DataProvider"

export function TestsPage() {
  const { tests } = useData()
  const [filterString, setFilterString] = useState("")

  return (
    <div className="dashboard">
      <CoverageGraph tests={tests} filterString={filterString} />
      <TestTable tests={tests} onFilterChange={setFilterString} />
    </div>
  )
}
