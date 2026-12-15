/// <reference lib="webworker" />
// Runs part of HypoFuzz under Pyodide: either the dashboard, in place of its
// server, or a worker which fuzzes. See backend.ts for the other side of this.

import loaderSource from "./loader.py?raw"
import type { Request, Response } from "./protocol"

const PYODIDE_URL = `https://cdn.jsdelivr.net/pyodide/v${import.meta.env.VITE_PYODIDE_VERSION}/full/`
// The Hypothesis database is a directory here, which IDBFS can save to the
// browser's IndexedDB, so that we remember what we found for next time.
const DATABASE_PATH = "/hypofuzz-database"
// how often the dashboard saves the database, in milliseconds
const SAVE_INTERVAL = 10_000
// seconds of fuzzing between each check for new messages
const STEP_BUDGET = 0.25

let pyodide: any = null
// a hypothesis.extra.hypofuzz.dashboard.inprocess.InProcessDashboard
let dashboard: any = null
let closeWebsocket: (() => void) | null = null
// a hypothesis.extra.hypofuzz.hypofuzz.FuzzWorker
let worker: any = null
let paused = false

function post(response: Response) {
  self.postMessage(response)
}

function progress(message: string) {
  post({ type: "progress", message })
}

function syncDatabase(populate: boolean): Promise<void> {
  return new Promise((resolve, reject) =>
    pyodide.FS.syncfs(populate, (error: unknown) =>
      error ? reject(error) : resolve(),
    ),
  )
}

async function mountDatabase() {
  pyodide.FS.mkdirTree(DATABASE_PATH)
  try {
    pyodide.FS.mount(pyodide.FS.filesystems.IDBFS, {}, DATABASE_PATH)
    await syncDatabase(true)
  } catch (e) {
    // eg in a private window. We can still fuzz, just not remember it.
    progress(`Could not load saved progress from this browser: ${e}`)
  }
}

// Changes to the database from other workers, which arrived while we were
// saving it. IDBFS can't save a directory which changes under it.
let saving: unknown[][] | null = null
let receiveChange: (...change: unknown[]) => void = () => {}

function onDatabaseChange(change: unknown[]) {
  if (saving !== null) {
    saving.push(change)
  } else {
    receiveChange(...change)
  }
}

async function saveDatabase() {
  if (saving !== null) {
    return
  }
  saving = []
  try {
    await syncDatabase(false)
  } catch (e) {
    console.warn("could not save the hypothesis database", e)
  }
  const changes = saving
  saving = null
  changes.forEach(onDatabaseChange)
}

function saveDatabasePeriodically() {
  // If this site is open in several tabs, only one of them saves, because
  // each save replaces everything saved before.
  navigator.locks.request("hypofuzz-database", () => {
    setInterval(saveDatabase, SAVE_INTERVAL)
    // hold the lock for as long as this tab is open
    return new Promise(() => {})
  })
}

function fuzz() {
  if (!paused) {
    try {
      worker.step.callKwargs({ budget: STEP_BUDGET })
    } catch (e) {
      post({ type: "error", message: String(e) })
      return
    }
  }
  // yield, so that we hear about messages, and the other workers' discoveries
  setTimeout(fuzz, paused ? 100 : 0)
}

async function load(request: Extract<Request, { type: "load" }>) {
  progress("Loading Python")
  const { loadPyodide } = await import(/* @vite-ignore */ `${PYODIDE_URL}pyodide.mjs`)
  pyodide = await loadPyodide({
    indexURL: PYODIDE_URL,
    stdout: progress,
    stderr: progress,
  })

  progress("Installing Hypothesis")
  await pyodide.loadPackage(
    ["micropip", "packaging", "pytest", "libcst", "starlette", "anyio"],
    {
      messageCallback: () => {},
    },
  )
  await pyodide.pyimport("micropip").install(request.hypothesisWheel ?? "hypothesis")
  await mountDatabase()

  // Every change to the database in one worker is repeated in the others.
  const channel = new BroadcastChannel(request.channel)
  pyodide.runPython(loaderSource)
  const role = request.role
  const started = await pyodide.globals.get("start")(
    role.kind,
    request.source,
    progress,
    (message: string) => post({ type: "error", message }),
    DATABASE_PATH,
    (operation: string, key: Uint8Array, value: Uint8Array) =>
      channel.postMessage([operation, key, value]),
    role.kind === "worker" ? role.index : 0,
    role.kind === "worker" ? role.of : 0,
  )
  if (!started) {
    return
  }
  const [target, receive] = started
  receiveChange = receive
  channel.onmessage = event => onDatabaseChange(event.data)

  if (role.kind === "dashboard") {
    dashboard = target
    saveDatabasePeriodically()
  } else {
    worker = target
    fuzz()
  }
  post({ type: "ready" })
}

self.onmessage = (event: MessageEvent<Request>) => {
  const request = event.data
  switch (request.type) {
    case "load":
      load(request).catch(e => post({ type: "error", message: String(e) }))
      break
    case "connect":
      closeWebsocket?.()
      // Pyodide converts undefined to None, but null to a distinct jsnull.
      closeWebsocket = dashboard.connect(request.nodeid ?? undefined, (data: string) =>
        post({ type: "event", id: request.id, data }),
      )
      break
    case "get":
      dashboard
        .get(request.path)
        .then((body: string) => post({ type: "get", id: request.id, body }))
        .catch(() => post({ type: "get", id: request.id, body: null }))
      break
    case "pause":
      paused = request.paused
      break
  }
}
