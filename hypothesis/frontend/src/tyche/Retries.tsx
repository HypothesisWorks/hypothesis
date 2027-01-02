import { Table } from "src/components/Table"
import { retryStats } from "src/tyche/observationStats"
import { TycheSection } from "src/tyche/TycheSection"
import { Observation } from "src/types/dashboard"

export function Retries({ observations }: { observations: Observation[] }) {
  const stats = retryStats(observations)
  if (stats.length === 0) {
    return null
  }

  return (
    <TycheSection title="Retried draws" defaultState="closed">
      <div className="tyche__stats">
        <Table
          headers={[
            { content: "Strategy", sortKey: item => item.strategy },
            { content: "% of observations", sortKey: item => item.count },
          ]}
          data={stats}
          row={item => [
            <code className="tyche__stats__name">{item.strategy}</code>,
            <span className="tyche__stats__number">
              {(item.proportion * 100).toFixed(1)}% ({item.count})
            </span>,
          ]}
          getKey={item => item.strategy}
          perPage={10}
        />
      </div>
    </TycheSection>
  )
}
