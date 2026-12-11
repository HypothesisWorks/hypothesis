/// <reference lib="webworker" />
// Runs HypoFuzz under Pyodide, in place of both `hypothesis fuzz` and the
// dashboard's server. See backend.ts for the other side of this.

import loaderSource from "./loader.py?raw"
import type { Request, Response } from "./protocol"

const PYODIDE_URL = `https://cdn.jsdelivr.net/pyodide/v${import.meta.env.VITE_PYODIDE_VERSION}/full/`
// seconds of fuzzing between each check for new messages from the page
const STEP_BUDGET = 0.05

// an hypothesis.extra.hypofuzz.inprocess.InProcessFuzzer
let fuzzer: any = null
let paused = false
// the page asks for its events as soon as it loads, which may be before we can answer
let connectedTo: string | null | undefined = undefined

function post(response: Response) {
  self.postMessage(response)
}

function progress(message: string) {
  post({ type: "progress", message })
}

function connect(nodeid: string | null) {
  // Pyodide converts undefined to None, but null to a distinct jsnull.
  fuzzer.connect(nodeid ?? undefined)
}

function fuzz() {
  if (!paused) {
    try {
      fuzzer.step.callKwargs({ budget: STEP_BUDGET })
    } catch (e) {
      post({ type: "error", message: String(e) })
      return
    }
  }
  // yield, so that we can handle any messages from the page
  setTimeout(fuzz, paused ? 100 : 0)
}

async function load(request: Extract<Request, { type: "load" }>) {
  progress("Loading Python")
  const { loadPyodide } = await import(/* @vite-ignore */ `${PYODIDE_URL}pyodide.mjs`)
  const pyodide = await loadPyodide({
    indexURL: PYODIDE_URL,
    stdout: progress,
    stderr: progress,
  })

  progress("Installing Hypothesis")
  await pyodide.loadPackage(["micropip", "packaging", "pytest", "libcst"], {
    messageCallback: () => {},
  })
  const micropip = pyodide.pyimport("micropip")
  await micropip.install(request.hypothesisWheel ?? "hypothesis")

  pyodide.runPython(loaderSource)
  fuzzer = await pyodide.globals.get("load")(
    request.source,
    (data: string) => post({ type: "event", data }),
    progress,
    (message: string) => post({ type: "error", message }),
  )
  if (!fuzzer) {
    return
  }

  post({ type: "ready" })
  if (connectedTo !== undefined) {
    connect(connectedTo)
  }
  fuzz()
}

self.onmessage = (event: MessageEvent<Request>) => {
  const request = event.data
  switch (request.type) {
    case "load":
      load(request).catch(e => post({ type: "error", message: String(e) }))
      break
    case "connect":
      connectedTo = request.nodeid
      if (fuzzer) {
        connect(request.nodeid)
      }
      break
    case "api":
      post({
        type: "api",
        id: request.id,
        data: fuzzer ? fuzzer.api(request.endpoint) : null,
      })
      break
    case "pause":
      paused = request.paused
      break
  }
}
