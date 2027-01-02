import "src/utils/prototypes"

import {
  offsetAt,
  SINCE_ALL,
  sinceTimestamp,
  versionsOf,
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

test("versionsOf orders versions, and offsets each by those before it", () => {
  const current = from_workers(worker("c", 300))
  const [newer, older] = [worker("b", 200), worker("a", 100)].map(w => from_workers(w))
  current.other_versions = new Map([
    ["newer", newer],
    ["older", older],
  ])
  const versions = versionsOf(current)
  expect(versions.map(v => v.test)).toEqual([older, newer, current])
  expect(versions.map(v => v.isCurrent)).toEqual([false, false, true])
  expect(versions.map(v => v.offset.elapsed_time)).toEqual([0, 2, 4])
  expect(versions.map(v => v.offset.status_counts.sum())).toEqual([0, 20, 40])
})

test("workersSince also filters other versions", () => {
  const current = from_workers(worker("c", 300))
  current.other_versions = new Map(
    [worker("a", 100), worker("b", 200)].map(w => {
      const version = from_workers(w)
      version.database_key = w[0]
      return [w[0], version]
    }),
  )
  const versions = (timestamp: number) =>
    Array.from(
      workersSince(new Map([["nodeid", current]]), timestamp)
        .get("nodeid")!
        .other_versions.keys(),
    )
  expect(versions(-Infinity)).toEqual(["a", "b"])
  expect(versions(150)).toEqual(["b"])
  expect(versions(250)).toEqual([])
  // without changing the original
  expect(current.other_versions.size).toBe(2)
})
