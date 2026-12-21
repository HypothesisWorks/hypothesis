import { assert, test } from "vitest"
import { searchFromInput, sourceFromUrl } from "../src/browser/source"

const cases: Array<[string, object | null]> = [
  ["attrs", { kind: "pypi", name: "attrs", version: undefined, path: undefined }],
  [
    "attrs==25.1.0",
    { kind: "pypi", name: "attrs", version: "25.1.0", path: undefined },
  ],
  [
    "https://pypi.org/project/attrs/25.1.0/",
    { kind: "pypi", name: "attrs", version: "25.1.0", path: undefined },
  ],
  [
    "jab/bidict",
    { kind: "github", owner: "jab", repo: "bidict", ref: undefined, path: undefined },
  ],
  [
    "jab/bidict@v0.23.1",
    { kind: "github", owner: "jab", repo: "bidict", ref: "v0.23.1", path: undefined },
  ],
  [
    "https://github.com/jab/bidict.git",
    { kind: "github", owner: "jab", repo: "bidict", ref: undefined, path: undefined },
  ],
  [
    "github.com/jab/bidict/tree/main/tests/property",
    {
      kind: "github",
      owner: "jab",
      repo: "bidict",
      ref: "main",
      path: "tests/property",
    },
  ],
  ["not a project", null],
  ["", null],
]

for (const [input, expected] of cases) {
  test(`project source for ${JSON.stringify(input)}`, function () {
    const search = searchFromInput(input)
    assert.deepEqual(search === null ? null : sourceFromUrl(search), expected)
  })
}

test("an explicit path overrides the one in a url", function () {
  const search = searchFromInput(
    "https://github.com/jab/bidict/tree/main/docs",
    "tests",
  )
  assert.equal(sourceFromUrl(search!)!.path, "tests")
})

test("no project in the url", function () {
  assert.equal(sourceFromUrl(""), null)
  assert.equal(sourceFromUrl("?path=tests"), null)
})
