import { interpolate } from "d3-interpolate"
import { MouseEvent, useEffect, useRef, useState } from "react"

import { identityZoomState, wheelZoom, ZoomState } from "./transform"

interface UseZoomOptions {
  wheelSensitivity?: number
  containerRef: React.RefObject<HTMLElement | null>
  // distance from the left of the container to the plot area
  marginLeft: number
  // size of the plot area
  width: number
  height: number
  onZoomEnd: () => void
  onDragEnd: () => void
  // keep the graph in bounds
  constrain: (transform: ZoomState) => ZoomState
}

interface UseZoomReturn {
  transform: ZoomState
  onMouseDown: (event: MouseEvent<HTMLElement>) => void
  onDoubleClick: (event: MouseEvent<HTMLElement>) => void
  setTransform: (update: (transform: ZoomState) => ZoomState) => void
  resetZoom: () => void
  animateZoom: (start: ZoomState, end: ZoomState) => void
}

export function useZoom({
  wheelSensitivity = 0.0013,
  containerRef,
  marginLeft,
  width,
  height,
  onZoomEnd = () => {},
  onDragEnd = () => {},
  constrain,
}: UseZoomOptions): UseZoomReturn {
  const [transform, setTransformState] = useState<ZoomState>(identityZoomState)
  // offsets are in pixels, so keep the same data in view when we resize
  const [previousWidth, setPreviousWidth] = useState(width)
  if (width !== previousWidth && width > 0) {
    setPreviousWidth(width)
    setTransformState(prev => ({ ...prev, x: prev.x * (width / previousWidth) }))
  }
  const isDragging = useRef(false)
  const lastPointer = useRef({ x: 0, y: 0 })
  const animationRef = useRef<number | null>(null)
  const isZooming = useRef(false)
  const wheelTimeoutRef = useRef<number | null>(null)

  const cancelAnimation = () => {
    if (animationRef.current) {
      cancelAnimationFrame(animationRef.current)
      animationRef.current = null
    }
  }

  const animateZoom = (startTransform: ZoomState, endTransform: ZoomState) => {
    cancelAnimation()

    const duration = 500 // milliseconds
    const startTime = performance.now()

    const interpolateX = interpolate(startTransform.x, endTransform.x)
    const interpolateY = interpolate(startTransform.y, endTransform.y)
    const interpolateScaleX = interpolate(startTransform.scaleX, endTransform.scaleX)
    const interpolateScaleY = interpolate(startTransform.scaleY, endTransform.scaleY)

    const animate = (currentTime: number) => {
      const elapsed = currentTime - startTime
      const progress = Math.min(elapsed / duration, 1)

      // ease-out cubic
      const eased = 1 - Math.pow(1 - progress, 3)

      const newTransform: ZoomState = {
        x: interpolateX(eased),
        y: interpolateY(eased),
        scaleX: interpolateScaleX(eased),
        scaleY: interpolateScaleY(eased),
      }

      setTransformState(newTransform)

      if (progress < 1) {
        animationRef.current = requestAnimationFrame(animate)
      } else {
        // zoom has ended
        animationRef.current = null
        requestAnimationFrame(() => onZoomEnd())
      }
    }

    animationRef.current = requestAnimationFrame(animate)
  }

  const resetZoom = () => animateZoom(transform, identityZoomState)

  useEffect(() => {
    const container = containerRef.current
    if (!container) return

    const handleWheel = (event: WheelEvent) => {
      const rect = container.getBoundingClientRect()
      const mouseX = event.clientX - rect.left - marginLeft

      // ignore horizontal swipes
      if (Math.abs(event.deltaX) > Math.abs(event.deltaY)) {
        return
      }

      const scaleFactor = 1 - event.deltaY * wheelSensitivity
      const newTransform = wheelZoom(transform, scaleFactor, mouseX, width, height)
      const wouldZoom =
        newTransform.scaleX !== transform.scaleX ||
        newTransform.scaleY !== transform.scaleY

      // Only treat as zooming when a zoom actually happens or we are in an active session
      if (wouldZoom || isZooming.current) {
        event.preventDefault()
        event.stopPropagation()

        if (wouldZoom) {
          cancelAnimation()
          isZooming.current = true
          setTransformState(newTransform)
        }

        // Debounce end-of-zoom notification
        if (wheelTimeoutRef.current) {
          clearTimeout(wheelTimeoutRef.current)
        }
        wheelTimeoutRef.current = window.setTimeout(() => {
          isZooming.current = false
          onZoomEnd()
          wheelTimeoutRef.current = null
        }, 150)
      }
    }

    container.addEventListener("wheel", handleWheel, { passive: false })

    return () => {
      container.removeEventListener("wheel", handleWheel)
    }
  }, [transform, marginLeft, width, height, wheelSensitivity, cancelAnimation])

  const onMouseDown = (event: MouseEvent<HTMLElement>) => {
    if (event.button !== 0) return // Only accept left mouse button
    cancelAnimation()

    isDragging.current = true
    lastPointer.current = { x: event.clientX, y: event.clientY }

    const handleMouseMove = (e: globalThis.MouseEvent) => {
      if (!isDragging.current) return

      const deltaX = e.clientX - lastPointer.current.x
      const deltaY = e.clientY - lastPointer.current.y

      setTransformState(prev => {
        const newTransform = {
          x: prev.x + deltaX,
          y: prev.y + deltaY,
          scaleX: prev.scaleX,
          scaleY: prev.scaleY,
        }
        // without this, we would have to drag all the way back before anything moves
        return constrain(newTransform)
      })

      lastPointer.current = { x: e.clientX, y: e.clientY }
    }

    const handleMouseUp = () => {
      isDragging.current = false
      document.removeEventListener("mousemove", handleMouseMove)
      document.removeEventListener("mouseup", handleMouseUp)
      onDragEnd()
    }

    document.addEventListener("mousemove", handleMouseMove)
    document.addEventListener("mouseup", handleMouseUp)
  }

  const onDoubleClick = (event: MouseEvent<HTMLElement>) => {
    event.preventDefault()
    resetZoom()
  }

  useEffect(() => {
    return () => {
      cancelAnimation()
      if (wheelTimeoutRef.current) {
        clearTimeout(wheelTimeoutRef.current)
      }
    }
  }, [cancelAnimation])

  return {
    transform,
    setTransform: setTransformState,
    onMouseDown,
    onDoubleClick,
    resetZoom,
    animateZoom,
  }
}
