// The ghostwriter demo, at /demo/ghostwriter/. Python runs in workers, see
// ghostwriter-worker.js, so that the page stays responsive and so that we
// can stop tests which never finish.

const root = document.getElementById("ghostwriter")
const $ = id => document.getElementById(id)

const EXAMPLE = "example"
const DEFAULT_SOURCE = `\
"""Edit me! The ghostwriter tests whatever is in this module."""


def encode(text: str) -> list[tuple[str, int]]:
    """Run-length encode: "aaab" becomes [("a", 3), ("b", 1)]."""
    runs = []
    count = 0
    for prev, char in zip(text, text[1:]):
        count += 1
        if prev != char:
            runs.append((prev, count))
            count = 0
    # There's a bug here - run the tests to find it!
    return runs


def decode(runs: list[tuple[str, int]]) -> str:
    return "".join(char * count for char, count in runs)
`

const WRITERS = [
  ["magic", "guess", "Guess which properties to test, from names and signatures"],
  ["roundtrip", "round-trip", "x == decode(encode(x)), or x == load(save(x))"],
  ["equivalent", "equivalent", "f(x) == g(x), for ports, optimisations, and refactoring"],
  ["errors-equivalent", "errors-equivalent", "Equivalent, and raising the same errors"],
  ["idempotent", "idempotent", "f(x) == f(f(x))"],
  ["binary-op", "binary op", "Associativity, commutativity, and an identity element"],
]
const STYLES = [
  ["pytest", "pytest", "Write test functions"],
  ["unittest", "unittest", "Write test classes"],
]
const ANNOTATE = [
  ["", "match code", "Annotate the tests if the code under test is annotated"],
  ["annotate", "always", ""],
  ["no-annotate", "never", ""],
]
const PRESETS = [
  { label: "your own code", q: EXAMPLE },
  {
    label: "quoting urls",
    q: "urllib.parse.quote urllib.parse.unquote",
    writer: "roundtrip",
  },
  { label: "re.compile", q: "re.compile", except: "re.error" },
  { label: "sorted, as a unittest", q: "sorted", writer: "idempotent", style: "unittest" },
  { label: "the gzip module", q: "gzip" },
  { label: "operator.add", q: "operator.add", writer: "binary-op" },
  { label: "numpy.matmul", q: "numpy.matmul" },
]

const namesInput = $("gw-names")
const exceptInput = $("gw-except")
const words = text => text.split(/[\s,]+/).filter(Boolean)

function segmented(host, name, options) {
  for (const [value, label, title] of options) {
    const element = document.createElement("label")
    element.title = title
    const input = Object.assign(document.createElement("input"), {
      type: "radio",
      name,
      value,
    })
    element.append(input, label)
    host.append(element)
  }
  const inputs = [...host.querySelectorAll("input")]
  return {
    get value() {
      return inputs.find(input => input.checked).value
    },
    set value(value) {
      const input = inputs.find(input => input.value === value) ?? inputs[0]
      input.checked = true
    },
  }
}

const writer = segmented($("gw-writer"), "writer", WRITERS)
const style = segmented($("gw-style"), "style", STYLES)
const annotate = segmented($("gw-annotate"), "annotate", ANNOTATE)

// editors

// Python, plus the placeholders that the ghostwriter leaves for you to replace.
// They come after comments and strings, which might only mention one.
const grammar = window.Prism && {}
for (const [name, rule] of Object.entries(window.Prism?.languages.python ?? {})) {
  if (name === "function") {
    grammar.nothing = /\bst\.nothing\(\)/
  }
  grammar[name] = rule
}

function highlight(code) {
  return grammar
    ? Prism.highlight(code, grammar, "python")
    : code.replace(/&/g, "&amp;").replace(/</g, "&lt;")
}

const NOTHING_TIP =
  "The ghostwriter couldn't work out what to pass here. Replace st.nothing() " +
  "with a strategy, such as st.binary() or st.integers()."
// With a mouse, each placeholder explains itself when you point at it. The
// text is under the textarea, so we have to work out what the pointer is over.
const canHover = matchMedia("(hover: hover) and (pointer: fine)").matches

function showTip(rect) {
  const tip = $("gw-tooltip")
  tip.hidden = !rect
  if (rect) {
    tip.textContent = NOTHING_TIP
    tip.style.left = `${Math.max(8, Math.min(rect.left, innerWidth - tip.offsetWidth - 8))}px`
    tip.style.top = `${rect.bottom + 8}px`
  }
}

function insert(input, text) {
  // execCommand keeps the browser's undo history, unlike setting the value
  if (!document.execCommand("insertText", false, text)) {
    input.setRangeText(text, input.selectionStart, input.selectionEnd, "end")
    input.dispatchEvent(new Event("input"))
  }
}

function makeEditor(host, { label, onEdit }) {
  host.innerHTML =
    '<div class="gw-editor__layers">' +
    '<pre class="gw-editor__view" aria-hidden="true"><code></code></pre>' +
    '<textarea class="gw-editor__input" spellcheck="false" autocapitalize="off"' +
    ' autocomplete="off" autocorrect="off" wrap="off"></textarea></div>'
  const view = host.querySelector("code")
  const input = host.querySelector("textarea")
  input.setAttribute("aria-label", label)
  // Tab indents, unless you've just pressed Escape, so that there's still a
  // way to leave the editor from the keyboard.
  let tabLeaves = false

  const render = () => {
    // the trailing newline is so that the last, empty, line has a height
    view.innerHTML = highlight(input.value) + "\n"
  }

  input.addEventListener("input", () => {
    render()
    showTip(null)
    onEdit()
  })
  if (canHover) {
    input.addEventListener("mousemove", event => {
      const hit = [...view.querySelectorAll(".token.nothing")]
        .map(token => token.getBoundingClientRect())
        // including the marker, which sits on the token's top right corner
        .find(
          rect =>
            event.clientX >= rect.left &&
            event.clientX <= rect.right + 12 &&
            event.clientY >= rect.top - 8 &&
            event.clientY <= rect.bottom,
        )
      showTip(hit ?? null)
      input.style.cursor = hit ? "help" : ""
    })
    input.addEventListener("mouseleave", () => showTip(null))
    host.addEventListener("scroll", () => showTip(null))
  }
  input.addEventListener("keydown", event => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey || event.shiftKey)) {
      event.preventDefault()
      runTests({ reveal: true })
    } else if (event.key === "Escape") {
      tabLeaves = true
      return
    } else if (event.key === "Tab" && !tabLeaves && !event.ctrlKey && !event.metaKey) {
      event.preventDefault()
      const lineStart = input.value.lastIndexOf("\n", input.selectionStart - 1) + 1
      if (!event.shiftKey) {
        const column = input.selectionStart - lineStart
        insert(input, " ".repeat(4 - (column % 4)))
      } else {
        const indent = input.value.slice(lineStart).match(/^ {1,4}/)?.[0].length ?? 0
        const [start, end] = [input.selectionStart, input.selectionEnd]
        input.setSelectionRange(lineStart, lineStart + indent)
        insert(input, "")
        input.setSelectionRange(
          Math.max(lineStart, start - indent),
          Math.max(lineStart, end - indent),
        )
      }
    } else if (event.key === "Enter" && !event.altKey) {
      event.preventDefault()
      const before = input.value.slice(0, input.selectionStart)
      const line = before.slice(before.lastIndexOf("\n") + 1)
      const indent = line.match(/^ */)[0] + (/:\s*$/.test(line) ? "    " : "")
      insert(input, "\n" + indent)
    }
    tabLeaves = false
  })

  return {
    get value() {
      return input.value
    },
    set value(value) {
      input.value = value
      render()
    },
    setStale(stale) {
      host.classList.toggle("gw-editor--stale", stale)
    },
  }
}

const source = makeEditor($("gw-source"), {
  label: "example.py, your code",
  onEdit: onSourceEdit,
})
const tests = makeEditor($("gw-tests"), {
  label: "test_ghostwritten.py, the tests",
  onEdit: onTestsEdit,
})

function setNote(element, text, isError = false) {
  element.hidden = !text
  element.textContent = text
  element.classList.toggle("gw-pane__note--error", isError)
}

// Python

const STOPPED = new Error("stopped")

// A worker running Python, which is restarted if you stop it.
function makePython(onStatus) {
  let worker = null
  let nextId = 0
  const pending = new Map()
  const python = { version: "", failed: false, started: null, call, restart }

  function call(type, request, onOutput) {
    return new Promise((resolve, reject) => {
      const id = nextId++
      pending.set(id, { resolve, reject, onOutput })
      worker.postMessage({ id, type, request })
    })
  }

  function start() {
    worker = new Worker(root.dataset.workerUrl, { type: "module" })
    worker.onmessage = ({ data }) => {
      if (data.type === "status") {
        onStatus?.(data.text)
      } else if (data.type === "output") {
        pending.get(data.id)?.onOutput?.(data.text)
      } else {
        const { resolve, reject } = pending.get(data.id)
        pending.delete(data.id)
        if (data.error === undefined) {
          resolve(data.result)
        } else {
          reject(new Error(data.error))
        }
      }
    }
    const wheel = root.dataset.wheel
    python.started = call("init", {
      pyodideUrl: root.dataset.pyodideUrl,
      wheel: wheel.endsWith(".whl") ? new URL(wheel, location.href).href : wheel,
      driverUrl: new URL(root.dataset.driverUrl, location.href).href,
    }).then(
      version => {
        python.version = version
      },
      error => {
        if (error !== STOPPED) {
          python.failed = true
          console.error(error)
        }
      },
    )
    python.started.then(showStatus)
  }

  function restart() {
    worker.terminate()
    for (const { reject } of pending.values()) {
      reject(STOPPED)
    }
    pending.clear()
    python.version = ""
    start()
  }

  start()
  return python
}

// We answer you from one worker, and use another to work out in advance what
// you might ask for next: the tests for each preset and for each option which
// is one click away, and the results of running them. So long as we guessed
// right, each click is answered at once.
let statusText = "Starting Python"
const foreground = makePython(text => {
  statusText = text
  showStatus()
})
let background = null
// Python is heavy, so only run two on a computer which will hardly notice.
// A phone might close the page instead.
const touch = matchMedia("(pointer: coarse)").matches
const canSpeculate =
  !touch &&
  navigator.hardwareConcurrency >= 4 &&
  (navigator.deviceMemory ?? 8) >= 4 &&
  !navigator.connection?.saveData

// What we worked out, by request, and what we're working out now. Tests are
// derandomized, so running them again would only tell us the same thing.
const results = new Map()
const inFlight = new Map()
// The jobs which you're waiting for, and what to say that we're doing.
const awaited = new Map()
// Running tests which never finish is no way to get ahead.
const tooSlow = new Set()
const SPECULATION_TIMEOUT = 15_000

function hash(text) {
  // cyrb53, which is plenty to tell requests apart
  let [a, b] = [0xdeadbeef, 0x41c6ce57]
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i)
    a = Math.imul(a ^ code, 2654435761)
    b = Math.imul(b ^ code, 1597334677)
  }
  a = Math.imul(a ^ (a >>> 16), 2246822507) ^ Math.imul(b ^ (b >>> 13), 3266489909)
  b = Math.imul(b ^ (b >>> 16), 2246822507) ^ Math.imul(a ^ (a >>> 13), 3266489909)
  return (4294967296 * (2097151 & b) + (a >>> 0)).toString(36)
}

const keyOf = (type, request) => `${type}:${hash(JSON.stringify(request))}`
// Results are also kept between visits, for whichever requests a new visitor
// would make, so long as we know which version of Hypothesis they came from.
const STORAGE = `ghostwriter:${root.dataset.wheel}:`
const keptBetweenVisits = request =>
  root.dataset.wheel.endsWith(".whl") && ["", DEFAULT_SOURCE].includes(request.source)

function lookup(type, request) {
  const key = keyOf(type, request)
  if (!results.has(key) && keptBetweenVisits(request)) {
    try {
      const stored = localStorage.getItem(STORAGE + key)
      if (stored !== null) {
        results.set(key, JSON.parse(stored))
      }
    } catch {
      // storage is unavailable, so we'll work it out again
    }
  }
  return results.get(key)
}

function remember(type, request, result) {
  const key = keyOf(type, request)
  results.set(key, result)
  if (keptBetweenVisits(request) && result.error === undefined) {
    try {
      localStorage.setItem(STORAGE + key, JSON.stringify(result))
    } catch {
      // storage is full, or unavailable; either way we can do without
    }
  }
}

// Start working out a result, unless we already are.
function compute(python, type, request) {
  const key = keyOf(type, request)
  if (inFlight.has(key)) {
    return inFlight.get(key)
  }
  const job = { python, key, output: "", listeners: new Set() }
  job.promise = python
    .call(type, request, text => {
      job.output += text
      for (const listener of job.listeners) {
        listener(text)
      }
    })
    .then(result => {
      if (type === "run") {
        result.output = job.output
      }
      remember(type, request, result)
      return result
    })
    .finally(() => inFlight.delete(key))
  inFlight.set(key, job)
  return job
}

async function waitFor(job, status) {
  awaited.set(job, status)
  statusText = status
  showStatus()
  try {
    return await job.promise
  } finally {
    awaited.delete(job)
    statusText = awaited.values().next().value ?? ""
    showStatus()
  }
}

let stopTimer = null

function showStatus() {
  const element = $("gw-status")
  const starting = !foreground.version && !foreground.failed
  const busy = awaited.size > 0 || starting
  element.classList.toggle("gw__status--busy", busy)
  if (busy) {
    element.textContent = `${statusText || "Starting Python"}…`
  } else if (foreground.failed) {
    element.textContent = "Couldn't start Python - are you offline?"
  } else {
    element.textContent = foreground.version
  }
  if (!awaited.size) {
    clearTimeout(stopTimer)
    stopTimer = null
    $("gw-stop").hidden = true
  } else if (!starting && !stopTimer) {
    // Offer to stop anything which is taking a while, except for startup.
    stopTimer = setTimeout(() => ($("gw-stop").hidden = false), 1500)
  }
}

function stop() {
  for (const python of new Set([...awaited.keys()].map(job => job.python))) {
    python.restart()
  }
}

// writing tests

// The tests as the ghostwriter wrote them, and the settings it wrote them for.
let generated = ""
let shownSettings = ""
// Your changes to the tests, by those settings, so that looking at something
// else doesn't lose them.
const edits = new Map()
// Why we couldn't write tests, if we couldn't.
let writeError = ""
let writeCount = 0

const usesExample = () =>
  words(namesInput.value).some(name => name.split(".")[0] === EXAMPLE)
const edited = () => tests.value !== generated

function cliArgs(settings) {
  const args = []
  if (settings.writer !== "magic") args.push(`--${settings.writer}`)
  if (settings.style !== "pytest") args.push(`--style=${settings.style}`)
  if (settings.annotate) args.push(`--${settings.annotate}`)
  for (const name of words(settings.except)) args.push("-e", name)
  return args
}

// Leaving out the example where it can't matter means that changing it
// doesn't make us work everything else out again.
function writeRequest(settings) {
  const names = words(settings.q)
  const style = settings.style === "pytest" ? ["--style=pytest"] : []
  return {
    args: [...cliArgs(settings), ...style, "--", ...names],
    names: [...names, ...words(settings.except)],
    source: names.some(name => name.split(".")[0] === EXAMPLE) ? source.value : "",
  }
}

const runRequest = code => ({
  code,
  source: new RegExp(`\\b${EXAMPLE}\\b`).test(code) ? source.value : "",
})

const NOTHING_NOTE =
  "The ghostwriter couldn't work out what to pass for some arguments. Replace each " +
  "st.nothing() with a strategy, such as st.binary() or st.integers(), then run the tests."

function onTestsChanged() {
  $("gw-tests-state").textContent = edited() ? "edited" : "ghostwritten tests"
  $("gw-rewrite").hidden = !edited()
  if (writeError) {
    setNote($("gw-tests-note"), writeError, true)
  } else {
    setNote($("gw-tests-note"), $("gw-tests").querySelector(".token.nothing") ? NOTHING_NOTE : "")
  }
}

// Write tests for the settings on the page, and show them, or your version of
// them. `fresh` is for when you ask again, in case it goes better this time.
// `reveal` is for when you asked for the tests, and they might be off screen.
async function ghostwrite({ run, fresh = false, reveal = false }) {
  if (reveal && matchMedia("(max-width: 900px)").matches) {
    const pane = usesExample() ? "gw-source-pane" : "gw-tests-pane"
    $(pane).scrollIntoView({ block: "start", behavior: "smooth" })
  }
  const count = ++writeCount
  const settings = currentSettings()
  const key = JSON.stringify(settings)
  if (!words(settings.q).length) {
    showError("Name a function or a module to write tests for.")
    syncPage()
    return
  }
  const request = writeRequest(settings)
  if (fresh) {
    results.delete(keyOf("write", request))
  }
  let result = lookup("write", request)
  if (result === undefined) {
    tests.setStale(true)
    try {
      result = await waitFor(compute(foreground, "write", request), "Writing tests")
    } catch (error) {
      result = { error: error === STOPPED ? "Stopped." : error.message }
    }
    if (count !== writeCount) {
      return
    }
  }

  // Your code is only there when it's what we're testing.
  setNote($("gw-source-note"), "")
  $("gw-source-pane").hidden = !usesExample()
  if (result.code !== undefined) {
    writeError = ""
    generated = result.code
    shownSettings = key
    tests.value = edits.get(key) ?? result.code
    tests.setStale(false)
    onTestsChanged()
    if (run) {
      runTests()
    }
  } else if (result.example_error !== undefined) {
    const where = result.line ? `line ${result.line}: ` : ""
    setNote($("gw-source-note"), where + result.example_error, true)
    showError("")
  } else {
    showError(result.error)
  }
  syncPage()
  speculate()
}

// The tests we're showing aren't the ones which were asked for.
function showError(message) {
  writeError = message
  tests.setStale(true)
  setStaleOutput()
  onTestsChanged()
}

let editTimer = null

function onSourceEdit() {
  setStaleOutput()
  forgetReset()
  clearTimeout(editTimer)
  editTimer = setTimeout(() => {
    // Keep up with the code as it changes, but not at the cost of throwing
    // away changes to the tests.
    if (usesExample() && !edited()) {
      ghostwrite({ run: false })
    } else {
      syncPage()
      speculate()
    }
  }, 250)
}

function onTestsEdit() {
  setStaleOutput()
  onTestsChanged()
  if (edited()) {
    edits.set(shownSettings, tests.value)
  } else {
    edits.delete(shownSettings)
  }
  clearTimeout(editTimer)
  editTimer = setTimeout(() => {
    syncPage()
    speculate()
  }, 250)
}

// running tests

const output = $("gw-output")
let runCount = 0
let inExample = false

function setBadge(text, kind) {
  const badge = $("gw-badge")
  badge.hidden = !text
  badge.textContent = text
  badge.className = `gw-badge${kind ? ` gw-badge--${kind}` : ""}`
}

function setStaleOutput() {
  if (output.dataset.state === "done") {
    output.classList.add("gw-terminal--stale")
    setBadge("out of date")
  }
}

function classify(line) {
  const text = line.textContent
  if (/^(E\s+)?(Failing test case|Falsifying (explicit )?example)\b/.test(text)) {
    inExample = true
  }
  if (inExample) {
    line.className = "gw-terminal__example"
    inExample = !/^(E\s+)?\)/.test(text)
  } else if (/^(E |FAILED|ERROR)|^=+ .*(failed|error).* =+$/.test(text)) {
    line.className = "gw-terminal__fail"
  } else if (/^=+ .*passed.* =+$/.test(text)) {
    line.className = "gw-terminal__pass"
  }
}

function appendOutput(text) {
  const follow = output.scrollHeight - output.scrollTop - output.clientHeight < 40
  for (const part of text.split(/(?<=\n)/)) {
    if (!output.lastChild || output.lastChild.textContent.endsWith("\n")) {
      output.append(document.createElement("span"))
    }
    output.lastChild.textContent += part
    if (part.endsWith("\n")) {
      classify(output.lastChild)
    }
  }
  if (follow) {
    output.scrollTop = output.scrollHeight
  }
}

function showExitCode(exitCode) {
  output.dataset.state = "done"
  if (exitCode === 0) {
    setBadge("passed", "pass")
  } else if (exitCode === 1) {
    setBadge("failed", "fail")
  } else {
    setBadge("error", "fail")
  }
}

// Show output which we already have, quickly, but so that you can see that
// the tests ran and that this is what they printed.
const REPLAY_TIME = 400

function replay(text, isCurrent) {
  const lines = text.split(/(?<=\n)/)
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) {
    appendOutput(text)
    return Promise.resolve()
  }
  const started = performance.now()
  return new Promise(resolve => {
    let shown = 0
    const step = () => {
      if (!isCurrent()) {
        resolve()
        return
      }
      const progress = Math.min(1, (performance.now() - started) / REPLAY_TIME)
      const upTo = Math.ceil(lines.length * progress)
      appendOutput(lines.slice(shown, upTo).join(""))
      shown = upTo
      if (shown < lines.length) {
        requestAnimationFrame(step)
      } else {
        resolve()
      }
    }
    step()
  })
}

// `reveal` is for when you asked for the results, and they might be off screen.
async function runTests({ reveal = false } = {}) {
  if (reveal) {
    $("gw-results").scrollIntoView({ block: "nearest", behavior: "smooth" })
  }
  const count = ++runCount
  const request = runRequest(tests.value)
  inExample = false
  output.replaceChildren()
  output.classList.remove("gw-terminal--stale")
  output.dataset.state = "running"
  setBadge("running")
  const known = lookup("run", request)
  if (known !== undefined) {
    await replay(known.output, () => count === runCount)
    if (count === runCount) {
      showExitCode(known.exitCode)
    }
    return
  }

  // If we're already running these tests, in case you asked, then pick up
  // from wherever they've got to.
  const job = compute(foreground, "run", request)
  appendOutput(job.output)
  const listener = text => count === runCount && appendOutput(text)
  job.listeners.add(listener)
  try {
    const { exitCode } = await waitFor(job, "Running tests")
    if (count === runCount) {
      showExitCode(exitCode)
    }
  } catch (error) {
    if (count === runCount) {
      output.dataset.state = "done"
      setBadge(error === STOPPED ? "stopped" : "error", error === STOPPED ? "" : "fail")
      if (error !== STOPPED) {
        output.append(error.message)
      }
    }
  } finally {
    job.listeners.delete(listener)
  }
}

// getting ahead

let speculationCount = 0

async function ahead(type, request) {
  const known = lookup(type, request)
  const key = keyOf(type, request)
  if (known !== undefined || tooSlow.has(key)) {
    return known
  }
  const job = compute(background, type, request)
  const timer = setTimeout(() => {
    tooSlow.add(key)
    // unless you've since asked for this, in which case it's yours to stop
    if (job.python === background && !awaited.has(job)) {
      background.restart()
    }
  }, SPECULATION_TIMEOUT)
  try {
    return await job.promise
  } catch {
    return undefined
  } finally {
    clearTimeout(timer)
  }
}

async function speculate() {
  if (!canSpeculate) {
    return
  }
  const count = ++speculationCount
  await foreground.started
  if (count !== speculationCount || foreground.failed) {
    return
  }
  background ??= makePython()

  const current = currentSettings()
  const candidates = new Map()
  for (const settings of [
    current,
    ...WRITERS.map(([writer]) => ({ ...current, writer })),
    ...STYLES.map(([style]) => ({ ...current, style })),
    ...ANNOTATE.map(([annotate]) => ({ ...current, annotate })),
    ...PRESETS.map(preset => ({ ...DEFAULTS, ...preset })),
  ]) {
    candidates.set(JSON.stringify(settings), settings)
  }
  for (const [key, settings] of candidates) {
    if (!words(settings.q).length) {
      continue
    }
    const written = await ahead("write", writeRequest(settings))
    if (count !== speculationCount) {
      return
    }
    const code = edits.get(key) ?? written?.code
    if (code !== undefined) {
      await ahead("run", runRequest(code))
      if (count !== speculationCount) {
        return
      }
    }
  }
}

// the page: the command to run locally, the presets, and the link to here

const encode = text =>
  btoa(String.fromCharCode(...new TextEncoder().encode(text)))
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/, "")
const decode = text =>
  new TextDecoder().decode(
    Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/")), c => c.charCodeAt(0)),
  )

function currentSettings() {
  return {
    q: words(namesInput.value).join(" "),
    writer: writer.value,
    style: style.value,
    annotate: annotate.value,
    except: words(exceptInput.value).join(" "),
  }
}

const DEFAULTS = { q: EXAMPLE, writer: "magic", style: "pytest", annotate: "", except: "" }

function applySettings(settings) {
  const all = { ...DEFAULTS, ...settings }
  namesInput.value = all.q
  writer.value = all.writer
  style.value = all.style
  annotate.value = all.annotate
  exceptInput.value = all.except
}

function syncPage() {
  const settings = currentSettings()
  $("gw-writer-help").textContent = WRITERS.find(([value]) => value === settings.writer)[2]
  $("gw-cli").textContent = ["hypothesis write", ...cliArgs(settings), settings.q].join(" ")
  for (const [index, chip] of [...$("gw-presets").children].entries()) {
    const preset = { ...DEFAULTS, ...PRESETS[index] }
    const active = Object.keys(DEFAULTS).every(key => preset[key] === settings[key])
    chip.setAttribute("aria-pressed", active)
  }

  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(settings)) {
    if (value !== DEFAULTS[key]) {
      params.set(key, value)
    }
  }
  if (source.value !== DEFAULT_SOURCE) {
    params.set("src", encode(source.value))
  }
  if (edited()) {
    params.set("code", encode(tests.value))
  }
  const query = params.toString()
  history.replaceState(null, "", location.pathname + (query ? `?${query}` : ""))
}

function copyButton(button, getText) {
  button.addEventListener("click", async () => {
    const label = button.textContent
    try {
      await navigator.clipboard.writeText(getText())
      button.textContent = "Copied"
    } catch {
      button.textContent = "Couldn't copy"
    }
    setTimeout(() => (button.textContent = label), 1500)
  })
}

for (const preset of PRESETS) {
  const chip = Object.assign(document.createElement("button"), {
    type: "button",
    className: "gw-chip",
    textContent: preset.label,
  })
  chip.addEventListener("click", () => {
    applySettings(preset)
    ghostwrite({ run: true, reveal: true })
  })
  $("gw-presets").append(chip)
}

$("gw-form").addEventListener("submit", event => {
  event.preventDefault()
  ghostwrite({ run: true, fresh: true, reveal: true })
})
for (const id of ["gw-writer", "gw-style", "gw-annotate", "gw-except"]) {
  $(id).addEventListener("change", () => ghostwrite({ run: true }))
}
$("gw-run").addEventListener("click", () => runTests({ reveal: true }))
$("gw-stop").addEventListener("click", stop)
$("gw-rewrite").addEventListener("click", () => {
  edits.delete(shownSettings)
  ghostwrite({ run: true })
})

// Resetting the example can be undone, until you change it again.
let beforeReset = null

function forgetReset() {
  beforeReset = null
  $("gw-reset-source").textContent = "Reset"
}

$("gw-reset-source").addEventListener("click", () => {
  if (beforeReset !== null) {
    source.value = beforeReset
    forgetReset()
  } else if (source.value !== DEFAULT_SOURCE) {
    beforeReset = source.value
    source.value = DEFAULT_SOURCE
    $("gw-reset-source").textContent = "Undo reset"
  }
  setStaleOutput()
  ghostwrite({ run: !edited() })
})
$("gw-download").addEventListener("click", () => {
  const link = Object.assign(document.createElement("a"), {
    href: URL.createObjectURL(new Blob([tests.value], { type: "text/x-python" })),
    download: "test_ghostwritten.py",
  })
  link.click()
  URL.revokeObjectURL(link.href)
})
copyButton($("gw-copy-cli"), () => $("gw-cli").textContent)
copyButton($("gw-copy-tests"), () => tests.value)
if (touch && navigator.share) {
  $("gw-share").textContent = "Share"
  $("gw-share").addEventListener("click", () => {
    navigator.share({ title: document.title, url: location.href }).catch(() => {})
  })
} else {
  copyButton($("gw-share"), () => location.href)
}
// The options are there to be seen, where there's room for them.
$("gw-more").open = matchMedia("(min-width: 601px)").matches

// Start from whatever the link to this page asked for.
const params = new URLSearchParams(location.search)
applySettings(Object.fromEntries([...params].filter(([key]) => key in DEFAULTS)))
try {
  source.value = params.has("src") ? decode(params.get("src")) : DEFAULT_SOURCE
  if (params.has("code")) {
    edits.set(JSON.stringify(currentSettings()), decode(params.get("code")))
  }
} catch {
  source.value = DEFAULT_SOURCE
}
output.innerHTML =
  '<span class="gw-terminal__placeholder">Test results will appear here.</span>'
showStatus()
ghostwrite({ run: true })
