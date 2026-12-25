import "src/utils/prototypes"

import { Phase, Report, StatusCounts } from "src/types/dashboard"
import { Test } from "src/types/test"
import { expect, test } from "vitest"

function report(timestamp: number, phase: Phase): Report {
  return new Report(1, timestamp, new StatusCounts(), 0, 0, null, phase, "worker")
}

test("add_report orders tied elapsed_time by timestamp", () => {
  const generate = report(1, Phase.GENERATE)
  const shrink = report(2, Phase.SHRINK)
  const failed = report(3, Phase.FAILED)

  for (const reports of [
    [generate, shrink, failed],
    [generate, failed, shrink],
    [shrink, generate, failed],
    [shrink, failed, generate],
    [failed, generate, shrink],
    [failed, shrink, generate],
  ]) {
    const test_ = new Test("key", "nodeid", [], [], new Map(), null, new Map(), null)
    for (const r of reports) {
      test_.add_report("worker", r)
    }
    expect(test_.linear_reports.map(r => r.phase)).toEqual([
      Phase.GENERATE,
      Phase.SHRINK,
      Phase.FAILED,
    ])
    expect(test_.linear_elapsed_time(null)).toEqual([1, 1, 1])
  }
})
