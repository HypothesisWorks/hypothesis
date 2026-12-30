import { MouseEvent, useEffect, useRef, useState } from "react"

import { Box, Point, selectBox } from "./transform"

interface UseBoxSelectOptions {
  containerRef: React.RefObject<HTMLElement | null>
  // position of the plot area within the container
  margin: { left: number; top: number }
  width: number
  height: number
  onSelect: (box: Box) => void
}

export function useBoxSelect({
  containerRef,
  margin,
  width,
  height,
  onSelect,
}: UseBoxSelectOptions) {
  const [box, setBox] = useState<Box | null>(null)
  const stopListeningRef = useRef<(() => void) | null>(null)

  useEffect(() => () => stopListeningRef.current?.(), [])

  const onMouseDown = (event: MouseEvent<HTMLElement>) => {
    if (event.button !== 0) return

    const toPlot = (e: { clientX: number; clientY: number }): Point => {
      const rect = containerRef.current!.getBoundingClientRect()
      return {
        x: e.clientX - rect.left - margin.left,
        y: e.clientY - rect.top - margin.top,
      }
    }
    const start = toPlot(event)
    const currentBox = (e: globalThis.MouseEvent) =>
      selectBox(start, toPlot(e), width, height)

    const handleMouseMove = (e: globalThis.MouseEvent) => setBox(currentBox(e))
    const handleMouseUp = (e: globalThis.MouseEvent) => {
      stopListeningRef.current?.()
      setBox(null)
      const selected = currentBox(e)
      if (selected) onSelect(selected)
    }

    stopListeningRef.current?.()
    document.addEventListener("mousemove", handleMouseMove)
    document.addEventListener("mouseup", handleMouseUp)
    stopListeningRef.current = () => {
      document.removeEventListener("mousemove", handleMouseMove)
      document.removeEventListener("mouseup", handleMouseUp)
      stopListeningRef.current = null
    }
  }

  return { box, onMouseDown }
}
