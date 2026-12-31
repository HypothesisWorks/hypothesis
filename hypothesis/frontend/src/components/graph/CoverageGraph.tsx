import {
  faClock,
  faCodeBranch,
  faFingerprint,
  faHashtag,
  faUser,
  faUsers,
} from "@fortawesome/free-solid-svg-icons"
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome"
import { interpolateRgb as d3_interpolateRgb } from "d3-interpolate"
import { Quadtree, quadtree } from "d3-quadtree"
import {
  scaleLinear as d3_scaleLinear,
  scaleOrdinal as d3_scaleOrdinal,
} from "d3-scale"
import {
  interpolateViridis as d3_interpolateViridis,
  schemeCategory10 as d3_schemeCategory10,
} from "d3-scale-chromatic"
import { select as d3_select } from "d3-selection"
import { zoomIdentity as d3_zoomIdentity } from "d3-zoom"
import { Set } from "immutable"
import { useEffect, useMemo, useRef, useState } from "react"
import { useNavigate } from "react-router-dom"
import BoxSelectIcon from "src/assets/box-select.svg?react"
import { Axis } from "src/components/graph/Axis"
import { DataLines } from "src/components/graph/DataLines"
import { GraphLine, GraphReport } from "src/components/graph/types"
import { statusStrings } from "src/components/TestStatusPill"
import { Toggle } from "src/components/Toggle"
import { useIsMobile } from "src/hooks/useIsMobile"
import { useSetting } from "src/hooks/useSetting"
import { Test } from "src/types/test"
import { useTooltip } from "src/utils/tooltip"
import { max, min, navigateOnClick, readableNodeid } from "src/utils/utils"

import { SampledPoint, sampleLinePoints } from "./quadtree"
import { togetherReports } from "./together"
import { holdView, identityZoomState, ZoomState, zoomToBox } from "./transform"
import { useBoxSelect } from "./useBoxSelect"
import { useScales } from "./useScales"
import { useZoom } from "./useZoom"
import {
  addOffsets,
  offsetAt,
  SINCE_ALL,
  SINCE_PERIODS,
  sinceTimestamp,
  Version,
  versionsOf,
  WorkerOffset,
  workersSince,
} from "./workers"

export const DISTANCE_THRESHOLD = 24
const GRAPH_HEIGHT = 270

const d3 = {
  zoomIdentity: d3_zoomIdentity,
  select: d3_select,
  scaleLinear: d3_scaleLinear,
  scaleOrdinal: d3_scaleOrdinal,
  interpolateViridis: d3_interpolateViridis,
  interpolateRgb: d3_interpolateRgb,
  schemeCategory10: d3_schemeCategory10,
}

function graphLines(
  tests: Map<string, Test>,
  viewSetting: WorkerView,
  alignment: WorkerAlignment,
  reportsColor: (nodeid: string) => string,
  linkToTests: boolean,
  showOtherVersions: boolean,
): GraphLine[] {
  const testUrl = (nodeid: string) =>
    linkToTests ? `/tests/${encodeURIComponent(nodeid)}` : null
  const versions = Array.from(tests.values())
    .sortKey(test => test.nodeid)
    .flatMap(test => versionsOf(test))
    .filter(version => version.isCurrent || showOtherVersions)
    // draw the current version on top of the others
    .sortKey(version => Number(version.isCurrent))

  const line = (
    version: Version,
    reports: GraphReport[],
    color: string,
  ): GraphLine => ({
    nodeid: version.test.nodeid,
    url: testUrl(version.test.nodeid),
    reports,
    color,
    isActive: false,
    status: version.test.status,
    version: version.test.database_key,
    isCurrentVersion: version.isCurrent,
  })

  if (viewSetting === WorkerView.TOGETHER) {
    return versions.map(version =>
      line(
        version,
        togetherReports(version.test.reports_by_worker, graphReports(version.test)),
        reportsColor(version.test.nodeid),
      ),
    )
  }

  const workers = versions.flatMap(version =>
    Array.from(version.test.reports_by_worker.values())
      .filter(reports => reports.length > 0)
      .map(reports => ({ version, reports })),
  )
  const timestamps = workers.map(({ reports }) => reports[0].timestamp)
  const minTimestamp = min(timestamps) ?? 0
  const maxTimestamp = max(timestamps) ?? 0

  function timeColor(timestamp: number) {
    if (minTimestamp === maxTimestamp) {
      return timeColorScale(0.5) // Use middle color if only one start time
    }
    const normalized = (timestamp - minTimestamp) / (maxTimestamp - minTimestamp)
    return timeColorScale(normalized)
  }

  return workers.map(({ version, reports }) => {
    let offset: WorkerOffset | null = null
    if (alignment === WorkerAlignment.OFFSET) {
      offset = offsetAt(version.test, reports[0].timestamp_monotonic!)
      if (showOtherVersions) offset = addOffsets(version.offset, offset)
    }
    return line(
      version,
      reports.map(report =>
        GraphReport.fromReport(version.test.nodeid, report, offset),
      ),
      timeColor(reports[0].timestamp),
    )
  })
}

// lifted from github's "blame" color scale for "time since now".
//
// including the commented-out colors makes the color a bit too extreme.
const TIME_COLORS = [
  // "rgb(255, 223, 182)",
  "rgb(255, 198, 128)",
  "rgb(240, 136, 62)",
  "rgb(219, 109, 40)",
  "rgb(189, 86, 29)",
  "rgb(155, 66, 21)",
  "rgb(118, 45, 10)",
  "rgb(90, 30, 2)",
  // "rgb(61, 19, 0)"
]

const timeColorScale = d3
  .scaleLinear<string>()
  // d3 ignores any colors without a corresponding value in the domain
  .domain(TIME_COLORS.map((_, index) => index / (TIME_COLORS.length - 1)))
  .range(TIME_COLORS)
  .interpolate(d3.interpolateRgb)

export enum WorkerView {
  TOGETHER = "linearized",
  SEPARATE = "individual",
}

// where each line starts on the x axis, for WorkerView.SEPARATE
export enum WorkerAlignment {
  ALIGNED = "aligned",
  OFFSET = "offset",
}

interface Props {
  tests: Map<string, Test>
  filterString?: string
  // whether this is on the page for a test, rather than the overview
  isTestPage?: boolean
}

function graphReports(test: Test): GraphReport[] {
  // zip up linear_status_counts, linear_elapsed_time, and linear_reports.
  const linearStatusCounts = test.linear_status_counts(null)
  const linearElapsedTime = test.linear_elapsed_time(null)
  const reports: GraphReport[] = []
  for (let i = 0; i < linearStatusCounts.length; i++) {
    const report = test.linear_reports[i]
    reports.push({
      nodeid: test.nodeid,
      linear_status_counts: linearStatusCounts[i],
      linear_elapsed_time: linearElapsedTime[i],
      behaviors: report.behaviors,
      fingerprints: report.fingerprints,
      worker_uuid: report.worker_uuid,
      timestamp_monotonic: report.timestamp_monotonic!,
    })
  }
  return reports
}

function LogLinearToggle({
  value,
  onChange,
}: {
  value: "log" | "linear"
  onChange: (value: "log" | "linear") => void
}) {
  return (
    <Toggle
      value={value}
      onChange={onChange}
      options={[
        { value: "log", content: "Log" },
        { value: "linear", content: "Linear" },
      ]}
    />
  )
}

function LabelX() {
  const [scale, setScale] = useSetting<"log" | "linear">("graph_scale_x", "log")
  const [axis, setAxis] = useSetting<"time" | "inputs">("graph_axis_x", "time")
  return (
    <div
      className="coverage-graph__label coverage-graph__label--x"
      style={{
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        gap: "0.5rem",
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
        <FontAwesomeIcon
          icon={axis === "inputs" ? faHashtag : faClock}
          style={{ fontSize: "0.9rem" }}
        />
        {axis === "inputs" ? "Inputs" : "Time"}
      </div>
      <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
        <LogLinearToggle value={scale} onChange={setScale} />
        <Toggle
          value={axis}
          onChange={setAxis}
          options={[
            {
              value: "inputs",
              content: <FontAwesomeIcon icon={faHashtag} />,
            },
            {
              value: "time",
              content: <FontAwesomeIcon icon={faClock} />,
            },
          ]}
        />
      </div>
    </div>
  )
}

function LabelY() {
  const [scale, setScale] = useSetting<"log" | "linear">("graph_scale_y", "linear")
  const [axis, setAxis] = useSetting<"behaviors" | "fingerprints">(
    "graph_axis_y",
    "fingerprints",
  )
  return (
    <div
      className="coverage-graph__label coverage-graph__label--y"
      style={{
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        gap: "0.5rem",
        zIndex: 1,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
        <LogLinearToggle value={scale} onChange={setScale} />
        <Toggle
          value={axis}
          onChange={setAxis}
          options={[
            {
              value: "behaviors",
              content: <FontAwesomeIcon icon={faCodeBranch} />,
            },
            {
              value: "fingerprints",
              content: <FontAwesomeIcon icon={faFingerprint} />,
            },
          ]}
        />
      </div>
      <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
        <FontAwesomeIcon
          icon={axis === "behaviors" ? faCodeBranch : faFingerprint}
          style={{ fontSize: "0.9rem" }}
        />
        {axis === "behaviors" ? "Behaviors" : "Fingerprints"}
      </div>
    </div>
  )
}

const workerToggleContent = {
  [WorkerView.TOGETHER]: {
    content: (
      <>
        <FontAwesomeIcon icon={faUser} /> Together
      </>
    ),
    mobileContent: <FontAwesomeIcon icon={faUser} />,
  },
  [WorkerView.SEPARATE]: {
    content: (
      <>
        <FontAwesomeIcon icon={faUsers} /> Separate
      </>
    ),
    mobileContent: <FontAwesomeIcon icon={faUsers} />,
  },
}

const GRAPH_MARGIN = {
  top: 5,
  right: 5,
  bottom: 25,
  left: 55,
}

type HoveredState = {
  line: GraphLine
  report: GraphReport
} | null

export function GraphComponent({
  tests,
  filterString = "",
  since,
  viewSetting,
  alignment,
  linkToTests,
  showOtherVersions,
  boxSelectEnabled,
}: {
  tests: Map<string, Test>
  filterString?: string
  since: string
  viewSetting: WorkerView
  alignment: WorkerAlignment
  linkToTests: boolean
  showOtherVersions: boolean
  boxSelectEnabled: boolean
}) {
  const containerRef = useRef<HTMLDivElement>(null)
  const quadtreeRef = useRef<Quadtree<SampledPoint> | null>(null)
  const [scaleSettingX, setScaleSettingX] = useSetting<"log" | "linear">(
    "graph_scale_x",
    "log",
  )
  const [scaleSettingY, setScaleSettingY] = useSetting<"log" | "linear">(
    "graph_scale_y",
    "linear",
  )
  const [axisSettingX, setAxisSettingX] = useSetting<"time" | "inputs">(
    "graph_axis_x",
    "time",
  )
  const [axisSettingY, setAxisSettingY] = useSetting<"behaviors" | "fingerprints">(
    "graph_axis_y",
    "fingerprints",
  )
  const navigate = useNavigate()
  const tooltip = useTooltip()
  const [containerWidth, setContainerWidth] = useState(800)
  const [hoveredState, setHoveredState] = useState<HoveredState>(null)
  const scalesRef = useRef<typeof scales | null>(null)
  const linesRef = useRef<GraphLine[]>([])
  const mouseDownPosRef = useRef<{ x: number; y: number } | null>(null)

  // use the unfiltered reports as the domain so colors are stable across filtering.
  const reportsColor = d3
    .scaleOrdinal(d3.schemeCategory10)
    .domain(Array.from(tests.keys()))

  // pretty sure this is a react compiler bug, because this useMemo is necessary to avoid graphLines
  // being called on every render.
  const lines = useMemo(
    () =>
      graphLines(
        tests,
        viewSetting,
        alignment,
        reportsColor,
        linkToTests,
        showOtherVersions,
      ),
    [tests, viewSetting, alignment, linkToTests, showOtherVersions],
  )
  let filteredLines = lines
  if (filterString) {
    // keep in sync with filterStrings in TestTable
    filteredLines = lines.filter(line =>
      [line.nodeid, statusStrings[line.status]].some(text =>
        text.toLowerCase().includes(filterString.toLowerCase()),
      ),
    )
  }

  let activeLine: GraphLine | null = null
  filteredLines.forEach(line => {
    line.isActive = false
    if (
      hoveredState != null &&
      line.nodeid === hoveredState.line.nodeid &&
      line.version === hoveredState.line.version &&
      (viewSetting === WorkerView.TOGETHER
        ? true
        : line.reports[0].worker_uuid === hoveredState?.line.reports[0].worker_uuid)
    ) {
      line.isActive = true
      activeLine = line
    }
  })

  useEffect(() => {
    if (containerRef.current) {
      const resizeObserver = new ResizeObserver(entries => {
        for (const entry of entries) {
          setContainerWidth(entry.contentRect.width)
        }
      })
      resizeObserver.observe(containerRef.current)
      return () => resizeObserver.disconnect()
    }
    return undefined
  }, [])

  const graphWidth = containerWidth - GRAPH_MARGIN.left - GRAPH_MARGIN.right
  const graphHeight = GRAPH_HEIGHT - GRAPH_MARGIN.top - GRAPH_MARGIN.bottom
  const allReports = filteredLines.flatMap(line => line.reports)

  function rebuildQuadtree() {
    // for each line, we sample points from it proportional to its current display length,
    // and track them in a quadtree. This lets us find the line closest to the cursor
    // (up to some sampling error; increase QUADTREE_SAMPLE_INTERVAL to improve this).
    // Once we have the closest line, it's cheap to find the closest report on that line for
    // the actual tooltip contents.
    const sampledPoints = linesRef.current.flatMap(line =>
      sampleLinePoints(scalesRef.current!, line),
    )
    quadtreeRef.current = quadtree<SampledPoint>()
      .x(d => d.x)
      .y(d => d.y)
      .addAll(sampledPoints)
  }

  const zoom = useZoom({
    containerRef,
    marginLeft: GRAPH_MARGIN.left,
    width: graphWidth,
    height: graphHeight,
    onZoomEnd: rebuildQuadtree,
    onDragEnd: rebuildQuadtree,
    constrain: transform => scalesRef.current?.constrain(transform) ?? transform,
  })
  const scales = useScales(
    allReports,
    scaleSettingX,
    scaleSettingY,
    axisSettingX,
    axisSettingY,
    graphWidth,
    graphHeight,
    zoom.transform,
    { yMin: 0 },
  )

  // Unless you changed what to show, the graph only grows because of new data. It might
  // shrink for a moment if we have to load the data again, which we ignore.
  const settings = [
    filterString,
    since,
    viewSetting,
    alignment,
    showOtherVersions,
    scaleSettingX,
    scaleSettingY,
    axisSettingX,
    axisSettingY,
  ].join("\n")
  const maxX = scales.baseX.domain()[1]
  const maxY = scales.baseY.domain()[1]
  const [previous, setPrevious] = useState({ settings, x: maxX, y: maxY })
  if (settings !== previous.settings) {
    setPrevious({ settings, x: maxX, y: maxY })
  } else if (
    maxX >= previous.x &&
    maxY >= previous.y &&
    (maxX > previous.x || maxY > previous.y)
  ) {
    setPrevious({ settings, x: maxX, y: maxY })
    zoom.setTransform(transform =>
      holdView(transform, scales.baseX, scales.baseY, previous),
    )
  }

  // if we don't do this, onDragEnd (but not onZoomEnd?!) refers to the `scales` from the previous
  // render, and our quadtree updates incorrectly. The same goes for any lines which changed
  // during a drag or animation.
  scalesRef.current = scales
  linesRef.current = filteredLines

  const isZoomed = Object.entries(identityZoomState).some(
    ([key, value]) => scales.constrainedTransform[key as keyof ZoomState] !== value,
  )

  const boxSelect = useBoxSelect({
    containerRef,
    margin: GRAPH_MARGIN,
    width: graphWidth,
    height: graphHeight,
    onSelect: box => {
      // the box is relative to what's currently displayed, which might have changed
      // since the start of the drag
      const current = scalesRef.current!.constrainedTransform
      zoom.animateZoom(current, zoomToBox(current, box, graphWidth, graphHeight))
    },
  })

  useEffect(() => {
    rebuildQuadtree()
  }, [
    filteredLines,
    scaleSettingX,
    scaleSettingY,
    axisSettingX,
    axisSettingY,
    // rebuild when screen size changes due to eg user resizes
    graphWidth,
    graphHeight,
  ])

  // whether the pointer has moved more than a small threshold since mousedown, so that
  // this isn't just an imprecise click
  const isDrag = (event: React.MouseEvent) => {
    const start = mouseDownPosRef.current
    const DRAG_SUPPRESS_PX = 5
    return (
      start !== null &&
      (Math.abs(event.clientX - start.x) > DRAG_SUPPRESS_PX ||
        Math.abs(event.clientY - start.y) > DRAG_SUPPRESS_PX)
    )
  }

  const onClick = (event: React.MouseEvent) => {
    const suppress = isDrag(event)
    mouseDownPosRef.current = null
    if (suppress) return

    if (activeLine && activeLine.url) {
      navigateOnClick(event, activeLine.url, navigate)
    }
  }

  return (
    <div
      ref={element => {
        if (containerRef.current !== element) {
          containerRef.current = element
        }
      }}
      style={{
        position: "relative",
        width: "100%",
        height: `${GRAPH_HEIGHT}px`,
        userSelect: "none",
        cursor: hoveredState?.line.url
          ? "pointer"
          : boxSelectEnabled
            ? "crosshair"
            : "default",
      }}
      onMouseDown={event => {
        mouseDownPosRef.current = { x: event.clientX, y: event.clientY }
        if (boxSelectEnabled || event.shiftKey) {
          boxSelect.onMouseDown(event)
        } else {
          zoom.onMouseDown(event)
        }
      }}
      onDoubleClick={zoom.onDoubleClick}
      onClick={onClick}
      onAuxClick={onClick}
      onMouseMove={event => {
        const rect = event.currentTarget.getBoundingClientRect()
        const mouseX = event.clientX - rect.left - GRAPH_MARGIN.left
        const mouseY = event.clientY - rect.top - GRAPH_MARGIN.top

        // the quadtree is out of date while dragging
        if (event.buttons !== 0) {
          if (isDrag(event)) setHoveredState(null)
          tooltip.hideTooltip("coverage-graph")
          return
        }

        if (!quadtreeRef.current) return

        const closestPoint =
          quadtreeRef.current!.find(mouseX, mouseY, DISTANCE_THRESHOLD) || null

        if (closestPoint) {
          const reports = closestPoint.line.reports

          // find the closest actual report on this line. We know the closest sampled point
          // and therefore the closest line, but not the closest report on that line.
          let closestReport = reports[0]
          let minDistance = Infinity

          reports.forEach(report => {
            const reportX = scales.viewportX(scales.xValue(report))
            const reportY = scales.viewportY(scales.yValue(report))
            const distance = Math.sqrt(
              (mouseX - reportX) ** 2 + (mouseY - reportY) ** 2,
            )

            if (distance < minDistance) {
              minDistance = distance
              closestReport = report
            }
          })

          const content = (
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <div style={{ fontWeight: 600, marginBottom: 2 }}>
                {readableNodeid(closestReport.nodeid)}
              </div>
              {!closestPoint.line.isCurrentVersion && <div>Another version</div>}
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <FontAwesomeIcon icon={faCodeBranch} />
                  <span>{closestReport.behaviors.toLocaleString()}</span>
                </span>
                <span>/</span>
                <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <FontAwesomeIcon icon={faFingerprint} />
                  <span>{closestReport.fingerprints.toLocaleString()}</span>
                </span>
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <FontAwesomeIcon icon={faHashtag} />
                  <span>
                    {closestReport.linear_status_counts.sum().toLocaleString()}
                  </span>
                </span>
                <span>/</span>
                <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <FontAwesomeIcon icon={faClock} />
                  <span>{closestReport.linear_elapsed_time.toFixed(1)}s</span>
                </span>
              </div>
              {/* TODO: add a "debug" or "advanced" view somewhere (settings?) and enable this there?
                  I've found this useful for debugging, which means some advanced users may as well. */}
              {/* <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <FontAwesomeIcon icon={faUser} />
                  <span>{closestReport.worker_uuid}</span>
                </span>
              </div> */}
            </div>
          )

          tooltip.showTooltip(content, event.clientX, event.clientY, "coverage-graph")
          setHoveredState({
            line: closestPoint.line,
            report: closestReport,
          })
        } else {
          setHoveredState(null)
          tooltip.hideTooltip("coverage-graph")
        }
      }}
      onMouseLeave={() => {
        setHoveredState(null)
        tooltip.hideTooltip("coverage-graph")
      }}
    >
      <svg
        className="coverage-graph__svg"
        style={{
          position: "absolute",
          top: 0,
          left: 0,
          width: "100%",
          height: `${GRAPH_HEIGHT}px`,
          pointerEvents: "none",
        }}
      >
        <defs>
          <clipPath id="clip-content">
            {/* add some padding so the stroke width doesn't get clipped, even though the center
            of the line would still be inside the clip path */}
            <rect y={-2} width={graphWidth} height={graphHeight + 4} />
          </clipPath>
        </defs>

        <g transform={`translate(${GRAPH_MARGIN.left}, ${GRAPH_MARGIN.top})`}>
          <g clipPath="url(#clip-content)">
            <DataLines
              lines={filteredLines}
              viewportXScale={scales.viewportX}
              viewportYScale={scales.viewportY}
              xValue={scales.xValue}
              yValue={scales.yValue}
              navigate={navigate}
            />
            {hoveredState && (
              <circle
                cx={scales.viewportX(scales.xValue(hoveredState.report))}
                cy={scales.viewportY(scales.yValue(hoveredState.report))}
                r={5}
                fill={hoveredState.line.color}
                stroke="#fff"
                strokeWidth={1.5}
              />
            )}
            {boxSelect.box && (
              <rect className="coverage-graph__selection" {...boxSelect.box} />
            )}
          </g>

          <Axis
            baseScale={scales.baseX}
            viewportScale={scales.viewportX}
            orientation="bottom"
            transform={`translate(0, ${scales.baseY.range()[0]})`}
            isLogScale={scaleSettingX === "log"}
            zoomState={scales.constrainedTransform}
          />

          <Axis
            baseScale={scales.baseY}
            viewportScale={scales.viewportY}
            orientation="left"
            isLogScale={scaleSettingY === "log"}
            zoomState={scales.constrainedTransform}
          />
        </g>
      </svg>
      {isZoomed && (
        // the graph would otherwise handle these as a drag, or a click on a line
        <button
          className="coverage-graph__reset"
          style={{ right: GRAPH_MARGIN.right + 8, bottom: GRAPH_MARGIN.bottom + 8 }}
          onMouseDown={event => event.stopPropagation()}
          onDoubleClick={event => event.stopPropagation()}
          onClick={event => {
            event.stopPropagation()
            zoom.resetZoom()
          }}
        >
          Reset zoom
        </button>
      )}
    </div>
  )
}

function ColorLegend() {
  return (
    <div className="coverage-graph__color-legend">
      <span>Older</span>
      <div style={{ display: "flex", gap: "2px" }}>
        {TIME_COLORS.map((color, index) => (
          <div
            key={index}
            className="coverage-graph__color-legend__square"
            style={{ backgroundColor: color }}
          />
        ))}
      </div>
      <span>Newer</span>
    </div>
  )
}

function SinceControl({
  value,
  onChange,
}: {
  value: string
  onChange: (value: string) => void
}) {
  const isDate = value !== SINCE_ALL && !(value in SINCE_PERIODS)
  return (
    <div className="coverage-graph__since">
      <span>Workers active since</span>
      <Toggle
        value={value}
        onChange={onChange}
        options={[
          { value: SINCE_ALL, content: "All" },
          ...Object.keys(SINCE_PERIODS).map(period => ({
            value: period,
            content: period,
          })),
        ]}
      />
      <input
        type="date"
        aria-label="Show workers active since date"
        className={`coverage-graph__date${isDate ? " coverage-graph__date--active" : ""}`}
        value={isDate ? value : ""}
        onChange={event => onChange(event.target.value || SINCE_ALL)}
      />
    </div>
  )
}

export function CoverageGraph({ tests, filterString = "", isTestPage = false }: Props) {
  let [viewSetting, setWorkerView] = useSetting<WorkerView>(
    "graph_worker_view_test",
    WorkerView.TOGETHER,
  )

  const [alignment, setAlignment] = useSetting<WorkerAlignment>(
    "graph_worker_alignment",
    WorkerAlignment.ALIGNED,
  )
  const [since, setSince] = useSetting<string>("graph_since", SINCE_ALL)
  const visibleTests = useMemo(
    () => workersSince(tests, sinceTimestamp(since, Date.now() / 1000)),
    [tests, since],
  )

  const [boxSelectEnabled, setBoxSelectEnabled] = useState(false)
  const isMobile = useIsMobile()

  const [versionsSetting, setVersions] = useSetting<"all" | "current">(
    "graph_versions",
    "all",
  )
  const hasOtherVersions = Array.from(tests.values()).some(
    test => test.other_versions.size > 0,
  )
  const showOtherVersions = hasOtherVersions && versionsSetting === "all"
  const shownVersions = (test: Test) => [
    test,
    ...(showOtherVersions ? test.other_versions.values() : []),
  ]

  const workers = Set(
    Array.from(tests.values())
      .flatMap(shownVersions)
      .flatMap(test => Array.from(test.reports_by_worker.values())),
  )
  const allFiltered =
    workers.size > 0 &&
    Array.from(visibleTests.values())
      .flatMap(shownVersions)
      .every(test => test.reports_by_worker.size === 0)
  const disabled = workers.size == 1
  // force view setting to be the default WorkerView.TOGETHER if we're disabled, to avoid
  // confusing people that they can't switch away from the default. Also ignore any saved
  // setting for a view which no longer exists.
  if (disabled || !isTestPage || viewSetting !== WorkerView.SEPARATE) {
    viewSetting = WorkerView.TOGETHER
  }

  return (
    <div className="card">
      <div className="card__header" style={{ marginBottom: "1rem" }}>
        Coverage
      </div>
      <div
        style={{
          display: "flex",
          flexWrap: isMobile ? "wrap" : "nowrap",
          gap: "10px",
          justifyContent:
            viewSetting === WorkerView.SEPARATE ? "space-between" : "flex-end",
          alignItems: viewSetting === WorkerView.SEPARATE ? "center" : "default",
          marginBottom: "1rem",
        }}
      >
        {viewSetting === WorkerView.SEPARATE && <ColorLegend />}
        <div className="coverage-graph__controls">
          <SinceControl value={since} onChange={setSince} />
          {/* dragging needs a mouse */}
          {!isMobile && (
            <span className="tooltip">
              <button
                className={`coverage-graph__icon ${
                  boxSelectEnabled ? "coverage-graph__icon--active" : ""
                }`}
                aria-label="Box select"
                aria-pressed={boxSelectEnabled}
                onClick={() => setBoxSelectEnabled(!boxSelectEnabled)}
              >
                <BoxSelectIcon />
              </button>
              <span className="tooltip__text">
                Drag to zoom to a region, or hold shift while dragging. Double click the
                graph to reset.
              </span>
            </span>
          )}
          {viewSetting === WorkerView.SEPARATE && (
            <span className="tooltip">
              <Toggle
                value={alignment}
                onChange={setAlignment}
                options={[
                  { value: WorkerAlignment.ALIGNED, content: "Aligned" },
                  { value: WorkerAlignment.OFFSET, content: "Offset" },
                ]}
              />
              <span className="tooltip__text">
                Start each worker at zero, or offset it by the total from the workers
                shown here before it started
              </span>
            </span>
          )}
          {hasOtherVersions && (
            <span className="tooltip">
              <Toggle
                value={versionsSetting}
                onChange={setVersions}
                options={[
                  { value: "current", content: "Current" },
                  { value: "all", content: "All versions" },
                ]}
              />
              <span className="tooltip__text">
                Also show the history of this test from before it was edited, as faded
                lines
              </span>
            </span>
          )}
          {isTestPage && (
            <span className="tooltip">
              <Toggle
                value={viewSetting}
                onChange={setWorkerView}
                options={Object.values(WorkerView).map(view => ({
                  value: view,
                  content: workerToggleContent[view].content,
                  mobileContent: workerToggleContent[view].mobileContent,
                }))}
                disabled={disabled}
              />
              {disabled && (
                <span className="tooltip__text">
                  Switching display mode requires multiple workers
                </span>
              )}
            </span>
          )}
        </div>
      </div>
      <div className="coverage-graph__container">
        {allFiltered && (
          <div className="coverage-graph__empty">
            No workers were active in this period
          </div>
        )}
        <div
          className="coverage-graph__grid"
          style={{ marginRight: "15px", flex: 1, height: "auto" }}
        >
          {/* top left */}
          <LabelY />
          {/* top right */}
          <GraphComponent
            tests={visibleTests}
            since={since}
            viewSetting={viewSetting}
            alignment={alignment}
            linkToTests={!isTestPage}
            showOtherVersions={showOtherVersions}
            boxSelectEnabled={boxSelectEnabled && !isMobile}
            filterString={filterString}
          />
          {/* bottom left */}
          <div></div>
          {/* bottom right */}
          <LabelX />
        </div>
      </div>
    </div>
  )
}
