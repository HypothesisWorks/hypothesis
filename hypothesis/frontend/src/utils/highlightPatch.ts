import hljs from "highlight.js/lib/core"
import diff from "highlight.js/lib/languages/diff"
import python from "highlight.js/lib/languages/python"

hljs.registerLanguage("diff", diff)
hljs.registerLanguage("python", python)

const hunkHeader = /^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@/

interface Line {
  html: string
  // whether the start of this line is inside a string
  inString: boolean
}

// Highlight each line of some Python code, which starts inside a string if that
// string's opening quotes are given.
function highlightPython(lines: string[], quotes: string): Line[] {
  const html = hljs.highlight([quotes, ...lines].join("\n"), {
    language: "python",
    ignoreIllegals: true,
  }).value
  // Tokens can span several lines, so we close any open spans at the end of each
  // line, and then reopen them.
  const open: string[] = []
  return html
    .split("\n")
    .map(line => {
      const prefix = open.join("")
      for (const [tag] of line.matchAll(/<span[^>]*>|<\/span>/g)) {
        if (tag === "</span>") {
          open.pop()
        } else {
          open.push(tag)
        }
      }
      return {
        html: prefix + line + "</span>".repeat(open.length),
        inString: prefix.includes("hljs-string"),
      }
    })
    .slice(1)
}

function highlightHunk(lines: string[]): string[] {
  const highlight = (quotes: string): Line[] => {
    // The code before and after the patch are each valid Python, but a mixture of
    // their lines might not be.
    const [before, after] = ["-", "+"].map(marker =>
      highlightPython(
        lines
          .filter(line => line[0] === " " || line[0] === marker)
          .map(line => line.slice(1)),
        quotes,
      ),
    )
    return lines.map(line => {
      if (line[0] === "-") {
        return before.shift()!
      }
      if (line[0] === " ") {
        before.shift()
      }
      return line[0] === "\\" ? { html: "", inString: false } : after.shift()!
    })
  }

  // The hunk might start inside a docstring. We only ever change decorators and
  // imports, so work this out from the first change not being inside a string.
  const firstChange = lines.findIndex(line => /^[-+]/.test(line))
  const candidates = ["", '"""', "'''"].map(highlight)
  const highlighted =
    candidates.find(candidate => !candidate[firstChange]?.inString) ?? candidates[0]

  return lines.map((line, i) => {
    switch (line[0]) {
      case "+":
        return `<span class="patch__line patch__line--added">+${highlighted[i].html}</span>`
      case "-":
        return `<span class="patch__line patch__line--removed">-${highlighted[i].html}</span>`
      case " ":
        return `<span class="patch__line"> ${highlighted[i].html}</span>`
      default:
        // "\ No newline at end of file"
        return highlightHeader(line)
    }
  })
}

function highlightHeader(line: string): string {
  const html = hljs.highlight(line, { language: "diff" }).value
  return `<span class="patch__line">${html}</span>`
}

// The html of a patch to Python code, with the code highlighted as Python.
export function highlightPatch(patch: string): string {
  const lines = patch.replace(/\n$/, "").split("\n")
  const html: string[] = []
  let i = 0
  while (i < lines.length) {
    const match = lines[i].match(hunkHeader)
    html.push(highlightHeader(lines[i++]))
    if (match === null) {
      continue
    }

    // Count the lines, because a removed line could look like a "---" header.
    let before = Number(match[1] ?? 1)
    let after = Number(match[2] ?? 1)
    const start = i
    while (/^[-+ ]/.test(lines[i] ?? "") && (before > 0 || after > 0)) {
      before -= lines[i][0] === "+" ? 0 : 1
      after -= lines[i][0] === "-" ? 0 : 1
      i++
      // "\ No newline at end of file" doesn't count, and might not be last
      while (lines[i]?.startsWith("\\")) {
        i++
      }
    }
    html.push(...highlightHunk(lines.slice(start, i)))
  }
  return html.join("\n")
}
