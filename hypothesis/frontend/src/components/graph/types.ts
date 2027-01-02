import { Report, StatusCounts, TestStatus } from "../../types/dashboard"
import { WorkerOffset } from "./workers"

export class GraphReport {
  constructor(
    public nodeid: string,
    public linear_status_counts: StatusCounts,
    public linear_elapsed_time: number,
    public behaviors: number,
    public fingerprints: number,
    public worker_uuid: string,
    public timestamp_monotonic: number,
  ) {}

  static fromReport(
    nodeid: string,
    report: Report,
    offset: WorkerOffset | null = null,
  ): GraphReport {
    return new GraphReport(
      nodeid,
      offset ? offset.status_counts.add(report.status_counts) : report.status_counts,
      (offset?.elapsed_time ?? 0) + report.elapsed_time,
      report.behaviors,
      report.fingerprints,
      report.worker_uuid,
      report.timestamp_monotonic!,
    )
  }
}

export interface GraphLine {
  nodeid: string
  url: string | null
  reports: GraphReport[]
  color: string
  isActive: boolean
  status: TestStatus
  // the database_key of the version of the test which this is for
  version: string | null
  isCurrentVersion: boolean
}
