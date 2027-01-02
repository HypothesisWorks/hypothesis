import { Table } from "src/components/Table"
import { formatDuration, timingStats } from "src/tyche/observationStats"
import { TycheSection } from "src/tyche/TycheSection"
import { Observation } from "src/types/dashboard"

export function Timing({ observations }: { observations: Observation[] }) {
  const stats = timingStats(observations)
  if (stats.length === 0) {
    return null
  }

  return (
    <TycheSection title="Timing" defaultState="closed">
      <div className="tyche__stats">
        <Table
          headers={[
            { content: "Step", sortKey: item => item.name },
            { content: "% of time", sortKey: item => item.proportion },
            { content: "Mean", sortKey: item => item.mean },
            { content: "Std. dev.", sortKey: item => item.stddev },
            { content: "Max", sortKey: item => item.max },
          ]}
          data={stats}
          row={item => [
            <code className="tyche__stats__name">{item.name}</code>,
            <div className="tyche__stats__bar">
              <div
                className="tyche__stats__bar__fill"
                style={{ width: `${item.proportion * 100}%` }}
              />
              <span className="tyche__stats__bar__label">
                {(item.proportion * 100).toFixed(1)}%
              </span>
            </div>,
            ...[item.mean, item.stddev, item.max].map(seconds => (
              <span className="tyche__stats__number">{formatDuration(seconds)}</span>
            )),
          ]}
          getKey={item => item.name}
          perPage={10}
        />
      </div>
    </TycheSection>
  )
}
