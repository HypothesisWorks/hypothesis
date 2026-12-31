import "src/utils/prototypes"

import {
  offsetAt,
  SINCE_ALL,
  sinceTimestamp,
  workersSince,
} from "src/components/graph/workers"
import { Phase, Report, Status, StatusCounts } from "src/types/dashboard"
import { Test } from "src/types/test"
import { expect, test } from "vitest"

const DAY = 24 * 60 * 60

function worker(uuid: string, start: number): [string, Report[]] {
  const reports = [1, 2].map(
    i =>
      new Report(
        i,
        start + i,
        StatusCounts.fromJson({ [Status.VALID]: 10 * i }),
        i,
        i,
        null,
        Phase.GENERATE,
        uuid,
      ),
  )
  return [uuid, reports]
}

function from_workers(...workers: [string, Report[]][]): Test {
  return new Test("key", "nodeid", [], [], new Map(), null, new Map(workers), null)
}

test("sinceTimestamp", () => {
  const now = 1000 * DAY
  expect(sinceTimestamp(SINCE_ALL, now)).toBe(-Infinity)
  expect(sinceTimestamp("7d", now)).toBe(993 * DAY)
  expect(sinceTimestamp("2025-06-25", now)).toBe(
    new Date(2025, 5, 25).getTime() / 1000,
  )
})

test("workersSince keeps every report of workers which were active", () => {
  const original = from_workers(worker("a", 100), worker("b", 200), worker("c", 300))
  const tests = new Map([["nodeid", original]])
  const uuids = (timestamp: number) =>
    Array.from(
      workersSince(tests, timestamp).get("nodeid")!.reports_by_worker.keys(),
    )

  expect(workersSince(tests, -Infinity).get("nodeid")).toBe(original)
  // b started before this, but was still active
  expect(uuids(202)).toEqual(["b", "c"])
  expect(uuids(203)).toEqual(["c"])
  expect(uuids(1000)).toEqual([])

  // the remaining workers are linearized without those we removed
  const filtered = workersSince(tests, 202).get("nodeid")!
  expect(filtered.linear_elapsed_time(null)).toEqual([1, 2, 3, 4])
  expect(original.linear_reports.length).toBe(6)
})

test("offsetAt is the total before that worker started", () => {
  const linear = from_workers(worker("a", 100), worker("b", 200), worker("c", 200))
  const offsets = ["a", "b", "c"].map(uuid => {
    const start = linear.reports_by_worker.get(uuid)![0].timestamp_monotonic!
    const { status_counts, elapsed_time } = offsetAt(linear, start)
    return [status_counts.sum(), elapsed_time]
  })
  // b and c started at the same time, so have the same offset
  expect(offsets).toEqual([
    [0, 0],
    [20, 2],
    [20, 2],
  ])
})
