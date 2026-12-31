import { StatusCounts } from "src/types/dashboard"
import { Test } from "src/types/test"
import { bisectLeft } from "src/utils/utils"

export const SINCE_ALL = "all"

// in days
export const SINCE_PERIODS: Record<string, number> = {
  "1d": 1,
  "7d": 7,
  "30d": 30,
  "3mo": 90,
  "6mo": 180,
  "1yr": 365,
}

// `since` is SINCE_ALL, a key of SINCE_PERIODS, or a local date like 2025-06-25.
// Returns a timestamp in seconds.
export function sinceTimestamp(since: string, now: number): number {
  if (since === SINCE_ALL) {
    return -Infinity
  }
  if (since in SINCE_PERIODS) {
    return now - SINCE_PERIODS[since] * 24 * 60 * 60
  }
  // without a time, this would be parsed as midnight UTC
  return new Date(`${since}T00:00`).getTime() / 1000
}

// Keep only the workers with any report for each test at or after this timestamp. We
// keep all the reports of those workers, including any from before then.
//
// Tests with no remaining workers are kept, so their colors don't depend on the filter.
export function workersSince(
  tests: Map<string, Test>,
  timestamp: number,
): Map<string, Test> {
  return new Map(
    Array.from(tests.entries()).map(([nodeid, test]) => {
      const workers = Array.from(test.reports_by_worker.entries())
      const kept = workers.filter(
        ([_, reports]) =>
          reports.length > 0 &&
          reports[reports.length - 1].timestamp_monotonic! >= timestamp,
      )
      // avoid the cost of linearizing the reports again
      if (kept.length === workers.length) {
        return [nodeid, test]
      }
      return [
        nodeid,
        new Test(
          test.database_key,
          test.nodeid,
          test.rolling_observations,
          test.corpus_observations,
          test.failures,
          test.fatal_failure,
          new Map(kept),
          test.stability,
        ),
      ]
    }),
  )
}

export interface WorkerOffset {
  status_counts: StatusCounts
  elapsed_time: number
}

// The total inputs and time spent on this test, by any worker, before `timestamp`.
export function offsetAt(test: Test, timestamp: number): WorkerOffset {
  const index = bisectLeft(test.linear_reports, timestamp, r => r.timestamp_monotonic)
  if (index === 0) {
    return { status_counts: new StatusCounts(), elapsed_time: 0 }
  }
  return {
    status_counts: test.linear_status_counts(null)[index - 1],
    elapsed_time: test.linear_elapsed_time(null)[index - 1],
  }
}
