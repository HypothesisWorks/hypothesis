import { ScaleContinuousNumeric } from "d3-scale"

/**
 * Maps from base to viewport coordinates: `viewport = base * scale + offset`.
 *
 * Both are in pixels from the top left of the plot area, i.e. inside the margins.
 */
export interface ZoomState {
  x: number
  y: number
  scaleX: number
  scaleY: number
}

export const identityZoomState: ZoomState = { x: 0, y: 0, scaleX: 1, scaleY: 1 }

export const MIN_SCALE = 1
export const MAX_SCALE = 50

export interface Point {
  x: number
  y: number
}

export interface Box {
  x: number
  y: number
  width: number
  height: number
}

// don't zoom an axis which was dragged across by less than this many pixels
const MIN_SELECTION = 8
// nor one with less than this many pixels, if we dragged much further along the other
const MIN_NARROW_SELECTION = 20
const NARROW_RATIO = 5

function selectInterval(
  start: number,
  end: number,
  size: number,
): { start: number; length: number } | null {
  const clamp = (value: number) => Math.max(0, Math.min(size, value))
  const [low, high] = [clamp(Math.min(start, end)), clamp(Math.max(start, end))]
  return high - low < MIN_SELECTION ? null : { start: low, length: high - low }
}

/**
 * The box selected by dragging between two points. A drag along only one axis selects
 * everything on the other axis, and a drag which is too short selects nothing.
 */
export function selectBox(
  start: Point,
  end: Point,
  width: number,
  height: number,
): Box | null {
  let x = selectInterval(start.x, end.x, width)
  let y = selectInterval(start.y, end.y, height)
  if (x !== null && y !== null) {
    const isNarrow = (length: number, other: number) =>
      length < MIN_NARROW_SELECTION && length * NARROW_RATIO < other
    if (isNarrow(x.length, y.length)) x = null
    else if (isNarrow(y.length, x.length)) y = null
  }
  if (x === null && y === null) return null
  return {
    x: x?.start ?? 0,
    y: y?.start ?? 0,
    width: x?.length ?? width,
    height: y?.length ?? height,
  }
}

function zoomInterval(
  offset: number,
  scale: number,
  start: number,
  length: number,
  size: number,
): [number, number] {
  const newScale = Math.min(MAX_SCALE, (scale * size) / length)
  // Keep the center of the selection in the center of the viewport, which matters
  // if we can't zoom in far enough for the selection to fill it.
  const center = (start + length / 2 - offset) / scale
  return [size / 2 - center * newScale, newScale]
}

/** Zoom in so that `box`, in the current viewport coordinates, fills the viewport. */
export function zoomToBox(
  zoomState: ZoomState,
  box: Box,
  width: number,
  height: number,
): ZoomState {
  const [x, scaleX] = zoomInterval(
    zoomState.x,
    zoomState.scaleX,
    box.x,
    box.width,
    width,
  )
  const [y, scaleY] = zoomInterval(
    zoomState.y,
    zoomState.scaleY,
    box.y,
    box.height,
    height,
  )
  return { x, y, scaleX, scaleY }
}

/**
 * Zoom by `factor`, keeping the point at `mouseX` in place.
 *
 * This only zooms in on the x axis. Zooming out applies to both axes, and stays within
 * the graph, so that we always end up back at the whole graph.
 */
export function wheelZoom(
  zoomState: ZoomState,
  factor: number,
  mouseX: number,
  width: number,
  height: number,
): ZoomState {
  const zoomAxis = (offset: number, scale: number, center: number, size: number) => {
    const newScale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, scale * factor))
    const newOffset = center - (center - offset) * (newScale / scale)
    return factor < 1
      ? [Math.min(0, Math.max(size * (1 - newScale), newOffset)), newScale]
      : [newOffset, newScale]
  }

  const { x, y, scaleX, scaleY } = zoomState
  if (factor < 1 && scaleX === MIN_SCALE && scaleY === MIN_SCALE) return zoomState
  const [newX, newScaleX] = zoomAxis(x, scaleX, mouseX, width)
  const [newY, newScaleY] =
    factor < 1 ? zoomAxis(y, scaleY, height / 2, height) : [y, scaleY]
  return { x: newX, y: newY, scaleX: newScaleX, scaleY: newScaleY }
}

/** The scale from data to viewport coordinates, given the scale to base coordinates. */
export function zoomScale(
  baseScale: ScaleContinuousNumeric<number, number>,
  offset: number,
  scale: number,
) {
  return baseScale.copy().range(baseScale.range().map(value => value * scale + offset))
}
