import { test, assert } from "vitest"
import { formatNumber } from "../src/utils/testStats"
import { commonPrefix, nodeidFromPath, readableNodeid } from "../src/utils/utils"

const cases: Array<[number, string]> = [
  [0, "0"],
  [1, "1"],
  [999, "999"],
  [2000, "2.0k"],
  [2300, "2.3k"],
  [-4200, "-4.2k"],
  [1500000, "1.5M"],
  [999_499, "999k"],
  [999_600, "1.0M"],
  [999_600_000, "1.0B"],
  [999_600_000_000, "1000B"],
]

for (const [input, expected] of cases) {
  test(`formatNumber(${input})`, function () {
    assert.equal(formatNumber(input), expected)
  })
}

const prefixCases: Array<[string[], string]> = [
  [["tests/common/a", "tests/common/b"], "tests/common/"],
  [["alpha/beta/gamma", "alpha/beta/delta", "alpha/beta/epsilon"], "alpha/beta/"],
  [["no/shared", "prefix/here"], ""],
  [["tests/common", "tests/common/foo"], ""],
  [["a/b"], ""],
  [[], ""],
]

for (const [inputs, expected] of prefixCases) {
  test(`commonPrefix(${JSON.stringify(inputs)})`, function () {
    assert.equal(commonPrefix(inputs), expected)
  })
}

const nodeidCases: Array<[string, string]> = [
  ["a.py::test", "test"],
  ["a.py::TestA::test", "test"],
  ["a.py::test[::1]", "test[::1]"],
  ["[a]/b.py::test[x::y[z]]", "test[x::y[z]]"],
  ["a.py", "a.py"],
]

for (const [nodeid, expected] of nodeidCases) {
  test(`readableNodeid(${nodeid})`, function () {
    assert.equal(readableNodeid(nodeid), expected)
  })
}

test("nodeidFromPath", function () {
  for (const nodeid of ["a.py::test", "a/b.py::test[%2F-%-é-?#]"]) {
    const path = `/tests/${encodeURIComponent(nodeid)}`
    assert.equal(nodeidFromPath(path), nodeid)
    assert.equal(nodeidFromPath(`${path}/`), nodeid)
  }
  for (const path of ["/", "/tests/", "/tests/%", "/workers"]) {
    assert.equal(nodeidFromPath(path), null)
  }
})
