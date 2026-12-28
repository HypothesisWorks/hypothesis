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
  const x = selectInterval(start.x, end.x, width)
  const y = selectInterval(start.y, end.y, height)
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

/** The scale from data to viewport coordinates, given the scale to base coordinates. */
export function zoomScale(
  baseScale: ScaleContinuousNumeric<number, number>,
  offset: number,
  scale: number,
) {
  return baseScale.copy().range(baseScale.range().map(value => value * scale + offset))
}
