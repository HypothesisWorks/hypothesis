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
  function filterWorkers(test: Test): Test {
    const workers = Array.from(test.reports_by_worker.entries())
    const versions = Array.from(test.other_versions.values()).map(filterWorkers)
    const kept = workers.filter(
      ([_, reports]) =>
        reports.length > 0 &&
        reports[reports.length - 1].timestamp_monotonic! >= timestamp,
    )
    // avoid the cost of linearizing the reports again
    if (
      kept.length === workers.length &&
      versions.every(
        version => version === test.other_versions.get(version.database_key!),
      )
    ) {
      return test
    }
    const filtered = new Test(
      test.database_key,
      test.nodeid,
      test.rolling_observations,
      test.corpus_observations,
      test.failures,
      test.fatal_failure,
      new Map(kept),
      test.stability,
    )
    filtered.other_versions = new Map(
      versions
        .filter(version => version.reports_by_worker.size > 0)
        .map(version => [version.database_key!, version]),
    )
    return filtered
  }

  return new Map(
    Array.from(tests.entries()).map(([nodeid, test]) => [nodeid, filterWorkers(test)]),
  )
}

export interface WorkerOffset {
  status_counts: StatusCounts
  elapsed_time: number
}

export function addOffsets(a: WorkerOffset, b: WorkerOffset): WorkerOffset {
  return {
    status_counts: a.status_counts.add(b.status_counts),
    elapsed_time: a.elapsed_time + b.elapsed_time,
  }
}

export interface Version {
  test: Test
  isCurrent: boolean
  // the total from every version which we started on before this one
  offset: WorkerOffset
}

// Every version of this test which has any reports, oldest first and then the current one.
export function versionsOf(test: Test): Version[] {
  const start = (version: Test) => version.linear_reports[0]?.timestamp ?? Infinity
  const versions = Array.from(test.other_versions.values()).sortKey(start)
  return [...versions, test].map(version => {
    let offset: WorkerOffset = { status_counts: new StatusCounts(), elapsed_time: 0 }
    for (const other of [...versions, test]) {
      if (start(other) < start(version)) {
        offset = addOffsets(offset, offsetAt(other, Infinity))
      }
    }
    return { test: version, isCurrent: version === test, offset }
  })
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
