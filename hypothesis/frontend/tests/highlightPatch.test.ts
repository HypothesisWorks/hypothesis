import { test, assert } from "vitest"
import { highlightPatch } from "../src/utils/highlightPatch"

const patch = `Subject: [PATCH] add covering examples

---
--- ./test_a.py
+++ ./test_a.py
@@ -1,4 +1,4 @@
 @given(st.text())
-@example("""<a>
--- b""").via("covering example")
+@example("&").via("covering example")
+@example(None)
 def test(s): return s ? 1 : 2
\\ No newline at end of file
@@ -10,4 +10,5 @@
     It's the end of a docstring for x
     """
 
+@example(None)
 def test(s): pass
`

const html = highlightPatch(patch)

function lineWith(text: string): string {
  return html.split("\n").find(line => line.includes(text))!
}

test("keeps the text of the patch", function () {
  const text = html
    .replaceAll(/<[^>]*>/g, "")
    .replaceAll("&lt;", "<")
    .replaceAll("&gt;", ">")
    .replaceAll("&quot;", '"')
    .replaceAll("&#x27;", "'")
    .replaceAll("&amp;", "&")
  assert.equal(text + "\n", patch)
})

test("marks added and removed lines, but not file headers", function () {
  assert.equal(html.match(/patch__line--added/g)!.length, 3)
  assert.equal(html.match(/patch__line--removed/g)!.length, 2)
})

test("highlights code as python", function () {
  // even if it isn't valid
  assert.equal(html.match(/<span class="hljs-keyword">def<\/span>/g)!.length, 2)
  assert.equal(html.match(/<span class="hljs-literal">None<\/span>/g)!.length, 2)
})

test("highlights strings which span several lines", function () {
  assert.match(
    lineWith("-- b"),
    /-(<span class="[^"]*">)*<span class="hljs-string">-- b/,
  )
  for (const line of html.split("\n")) {
    assert.equal(line.match(/<span/g)!.length, line.match(/<\/span>/g)!.length)
  }
})

test("highlights hunks which start inside a string", function () {
  assert.include(lineWith("end of a docstring"), '<span class="hljs-string">')
  assert.notInclude(lineWith("def</span>"), "hljs-string")
})

test("escapes a malformed patch", function () {
  assert.notInclude(highlightPatch("@@ -1,3 +1,3 @@\n a\n<img>\n+b\n"), "<img>")
})
