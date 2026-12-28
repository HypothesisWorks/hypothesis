import { scaleLinear, scaleSymlog } from "d3-scale"
import { assert, test } from "vitest"
import {
  identityZoomState,
  MAX_SCALE,
  selectBox,
  zoomScale,
  zoomToBox,
} from "../src/components/graph/transform"

const WIDTH = 800
const HEIGHT = 240

test("selects the same box whichever way it's dragged", function () {
  const box = { x: 100, y: 50, width: 200, height: 60 }
  const [left, right, top, bottom] = [100, 300, 50, 110]
  for (const [x1, x2] of [
    [left, right],
    [right, left],
  ]) {
    for (const [y1, y2] of [
      [top, bottom],
      [bottom, top],
    ]) {
      assert.deepEqual(
        selectBox({ x: x1, y: y1 }, { x: x2, y: y2 }, WIDTH, HEIGHT),
        box,
      )
    }
  }
})

test("clamps the selection to the plot", function () {
  assert.deepEqual(selectBox({ x: -40, y: 100 }, { x: 100, y: 999 }, WIDTH, HEIGHT), {
    x: 0,
    y: 100,
    width: 100,
    height: 140,
  })
})

test("selects one axis when dragged along it, and nothing for a click", function () {
  const start = { x: 100, y: 100 }
  assert.deepEqual(selectBox(start, { x: 200, y: 102 }, WIDTH, HEIGHT), {
    x: 100,
    y: 0,
    width: 100,
    height: HEIGHT,
  })
  assert.deepEqual(selectBox(start, { x: 98, y: 200 }, WIDTH, HEIGHT), {
    x: 0,
    y: 100,
    width: WIDTH,
    height: 100,
  })
  assert.isNull(selectBox(start, { x: 102, y: 98 }, WIDTH, HEIGHT))
})

for (const scale of [scaleLinear, scaleSymlog]) {
  test(`repeatedly zooms to the selected data with ${scale.name}`, function () {
    const baseX = scale().domain([0, 5000]).range([0, WIDTH])
    const baseY = scale().domain([0, 300]).range([HEIGHT, 0])
    let zoom = identityZoomState

    for (const box of [
      { x: 100, y: 50, width: 400, height: 60 },
      { x: 30, y: 20, width: 200, height: 180 },
    ]) {
      const viewportX = zoomScale(baseX, zoom.x, zoom.scaleX)
      const viewportY = zoomScale(baseY, zoom.y, zoom.scaleY)
      zoom = zoomToBox(zoom, box, WIDTH, HEIGHT)
      const zoomedX = zoomScale(baseX, zoom.x, zoom.scaleX)
      const zoomedY = zoomScale(baseY, zoom.y, zoom.scaleY)

      assert.closeTo(zoomedX(viewportX.invert(box.x)), 0, 1e-6)
      assert.closeTo(zoomedX(viewportX.invert(box.x + box.width)), WIDTH, 1e-6)
      assert.closeTo(zoomedY(viewportY.invert(box.y)), 0, 1e-6)
      assert.closeTo(zoomedY(viewportY.invert(box.y + box.height)), HEIGHT, 1e-6)
    }
  })
}

test("centers a selection which is too small to fill the viewport", function () {
  const box = { x: 396, y: 0, width: 8, height: HEIGHT }
  const zoom = zoomToBox(identityZoomState, box, WIDTH, HEIGHT)
  assert.equal(zoom.scaleX, MAX_SCALE)
  assert.closeTo(400 * zoom.scaleX + zoom.x, WIDTH / 2, 1e-6)
  assert.deepEqual([zoom.y, zoom.scaleY], [0, 1])
})
