import { ScaleContinuousNumeric } from "d3-scale"
import { scaleLinear as d3_scaleLinear, scaleSymlog as d3_scaleSymlog } from "d3-scale"

import { max } from "../../utils/utils"
import { identityZoomState, zoomScale, ZoomState } from "./transform"
import { GraphReport } from "./types"

export interface ScaleBounds {
  xMin?: number
  xMax?: number
  yMin?: number
  yMax?: number
}

function getConstrainedTransform({
  zoomState,
  bounds,
  baseX,
  baseY,
}: {
  zoomState: ZoomState
  bounds: ScaleBounds
  baseX: ScaleContinuousNumeric<number, number>
  baseY: ScaleContinuousNumeric<number, number>
}) {
  if (!bounds) return zoomState

  let constrained = { ...zoomState }

  // Check horizontal bounds
  if (bounds.xMin !== undefined || bounds.xMax !== undefined) {
    const xRange = baseX.range()
    const rangeStart = xRange[0]
    const rangeEnd = xRange[1]

    const leftVisibleValue = baseX.invert(
      (rangeStart - constrained.x) / constrained.scaleX,
    )
    const rightVisibleValue = baseX.invert(
      (rangeEnd - constrained.x) / constrained.scaleX,
    )

    if (bounds.xMin !== undefined && leftVisibleValue < bounds.xMin) {
      constrained.x = rangeStart - baseX(bounds.xMin) * constrained.scaleX
    }
    if (bounds.xMax !== undefined && rightVisibleValue > bounds.xMax) {
      constrained.x = rangeEnd - baseX(bounds.xMax) * constrained.scaleX
    }
  }

  // Check vertical bounds
  if (bounds.yMin !== undefined || bounds.yMax !== undefined) {
    const yRange = baseY.range()
    const rangeTop = yRange[1]
    const rangeBottom = yRange[0]

    if (
      bounds.yMin !== undefined &&
      baseY.invert((rangeBottom - constrained.y) / constrained.scaleY) < bounds.yMin
    ) {
      constrained.y = rangeBottom - baseY(bounds.yMin) * constrained.scaleY
    }
    if (
      bounds.yMax !== undefined &&
      baseY.invert((rangeTop - constrained.y) / constrained.scaleY) > bounds.yMax
    ) {
      constrained.y = rangeTop - baseY(bounds.yMax) * constrained.scaleY
    }
  }

  return constrained
}

export function useScales(
  data: GraphReport[],
  scaleSetting: string,
  scaleSettingY: string,
  axisSettingX: string,
  axisSettingY: string,
  width: number,
  height: number,
  zoomState: ZoomState = identityZoomState,
  bounds: ScaleBounds,
) {
  const xValue = (report: GraphReport) =>
    axisSettingX === "time"
      ? report.linear_elapsed_time
      : report.linear_status_counts.sum()

  const yValue = (report: GraphReport) =>
    axisSettingY === "behaviors" ? report.behaviors : report.fingerprints

  const baseX = (scaleSetting === "log" ? d3_scaleSymlog() : d3_scaleLinear())
    .domain([0, max(data.map(r => xValue(r))) || 1])
    .range([0, width])

  const baseY = (scaleSettingY === "log" ? d3_scaleSymlog() : d3_scaleLinear())
    .domain([0, max(data.map(r => yValue(r))) || 1])
    .range([height, 0])

  const constrain = (zoomState: ZoomState) =>
    getConstrainedTransform({ zoomState, bounds, baseX, baseY })
  const constrainedTransform = constrain(zoomState)

  const { x, y, scaleX, scaleY } = constrainedTransform
  const viewportX = zoomScale(baseX, x, scaleX)
  const viewportY = zoomScale(baseY, y, scaleY)

  return {
    xValue,
    yValue,
    baseX,
    baseY,
    viewportX,
    viewportY,
    constrain,
    constrainedTransform,
  }
}
