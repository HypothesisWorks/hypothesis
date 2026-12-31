import { NOT_PRESENT_STRING } from "src/tyche/Tyche"
import { Observation } from "src/types/dashboard"
import { max, sum } from "src/utils/utils"

// Hypothesis reports each strategy which had to retry a draw as a separate event.
const RETRY_PATTERNS = [
  /^Retried draw from (.*) to satisfy filter$/s,
  // from st.recursive()
  /^Draw for (.*) (?:exceeded max_leaves|had fewer than min_leaves)=\d+ and had to be retried$/s,
]

export function retriedStrategy(feature: string): string | null {
  for (const pattern of RETRY_PATTERNS) {
    const match = pattern.exec(feature)
    if (match) return match[1]
  }
  return null
}

export type RetryStats = {
  strategy: string
  // the number, and proportion, of observations which retried this strategy
  count: number
  proportion: number
}

export function retryStats(observations: Observation[]): RetryStats[] {
  const counts = new Map<string, number>()
  for (const observation of observations) {
    // a strategy might be retried for several reasons, but only count it once
    const strategies = new Set<string>()
    for (const [feature, value] of observation.features) {
      const strategy = retriedStrategy(feature)
      if (strategy !== null && value !== NOT_PRESENT_STRING) {
        strategies.add(strategy)
      }
    }
    for (const strategy of strategies) {
      counts.set(strategy, (counts.get(strategy) ?? 0) + 1)
    }
  }

  return Array.from(counts, ([strategy, count]) => ({
    strategy,
    count,
    proportion: count / observations.length,
  })).sortKey(({ strategy, count }) => [-count, strategy])
}

export type TimingStats = {
  name: string
  // proportion of the total time across all observations
  proportion: number
  // in seconds, among the observations which have this timing
  mean: number
  stddev: number
  max: number
}

export function timingStats(observations: Observation[]): TimingStats[] {
  const timings = new Map<string, number[]>()
  for (const observation of observations) {
    for (const [name, seconds] of observation.timing) {
      if (!timings.has(name)) {
        timings.set(name, [])
      }
      timings.get(name)!.push(seconds)
    }
  }

  const total = sum(Array.from(timings.values(), values => sum(values)))
  return Array.from(timings, ([name, values]) => {
    const mean = sum(values) / values.length
    return {
      name,
      proportion: sum(values) / total,
      mean,
      stddev: Math.sqrt(sum(values.map(v => (v - mean) ** 2)) / values.length),
      max: max(values)!,
    }
  })
    .filter(stats => stats.max > 0)
    .sortKey(({ name, proportion }) => [-proportion, name])
}

export function formatDuration(seconds: number): string {
  if (seconds >= 1) return `${seconds.toFixed(2)} s`
  if (seconds >= 1e-3) return `${(seconds * 1e3).toFixed(1)} ms`
  return `${(seconds * 1e6).toFixed(0)} µs`
}
