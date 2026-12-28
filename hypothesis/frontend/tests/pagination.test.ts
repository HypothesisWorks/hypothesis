import { assert, test } from "vitest"
import { getPageItems } from "../src/utils/pagination"

// written with one-indexed pages, as displayed
const cases: Array<[number, number, number, string]> = [
  [1, 7, 7, "1 2 3 4 5 6 7"],
  [4, 10, 7, "1 2 3 4 5 … 10"],
  [5, 10, 7, "1 … 4 5 6 … 10"],
  [6, 10, 7, "1 … 5 6 7 … 10"],
  [7, 10, 7, "1 … 6 7 8 9 10"],
  [1, 5, 5, "1 2 3 4 5"],
  [3, 6, 5, "1 2 3 … 6"],
  [4, 6, 5, "1 … 4 5 6"],
  [3, 10, 5, "1 2 3 … 10"],
  [4, 10, 5, "1 … 4 … 10"],
  [7, 10, 5, "1 … 7 … 10"],
  [8, 10, 5, "1 … 8 9 10"],
]

for (const [page, pageCount, maxItems, expected] of cases) {
  test(`page ${page} of ${pageCount} in ${maxItems} items`, function () {
    const items = getPageItems(page - 1, pageCount, maxItems)
    const displayed = items.map(item => (item === "ellipsis" ? "…" : item + 1))
    assert.equal(displayed.join(" "), expected)
  })
}
