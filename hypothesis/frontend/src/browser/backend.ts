// Stands in for the dashboard's server when HypoFuzz runs in the browser:
// starts the workers, and passes messages between them and the rest of the page.

import { useSyncExternalStore } from "react"

import { createWorker } from "./createWorker"
import type { ProjectSource, Request, Response, Role } from "./protocol"

export const USE_PYODIDE = import.meta.env.VITE_USE_PYODIDE === "1"

export interface BackendStatus {
  stage: "idle" | "loading" | "ready" | "error"
  source: ProjectSource | null
  log: string[]
  error: string | null
  paused: boolean
  // how many workers are fuzzing, and what stopped any which aren't
  workers: number
  workerError: string | null
}

// Leave a core for the dashboard and the page. Each worker is a whole Python
// interpreter with its own copy of the project, so don't start too many.
function defaultWorkers(): number {
  const requested = Number(new URLSearchParams(window.location.search).get("workers"))
  if (Number.isInteger(requested) && requested > 0) {
    return requested
  }
  return Math.max(1, Math.min(4, (navigator.hardwareConcurrency ?? 2) - 1))
}

class Backend {
  private dashboard: Worker | null = null
  private workers: Worker[] = []
  private status: BackendStatus = {
    stage: "idle",
    source: null,
    log: [],
    error: null,
    paused: false,
    workers: 0,
    workerError: null,
  }
  private statusListeners = new Set<() => void>()
  private websocket: { id: number; listener: (data: string) => void } | null = null
  private requests = new Map<number, (body: string | null) => void>()
  private nextId = 0

  getStatus = () => this.status

  subscribe = (listener: () => void) => {
    this.statusListeners.add(listener)
    return () => this.statusListeners.delete(listener)
  }

  private setStatus(status: Partial<BackendStatus>) {
    this.status = { ...this.status, ...status }
    this.statusListeners.forEach(listener => listener())
  }

  private start(
    role: Role,
    source: ProjectSource,
    channel: string,
    onMessage: (response: Response) => void,
  ): Worker {
    const worker = createWorker()
    worker.onmessage = (event: MessageEvent<Response>) => onMessage(event.data)
    worker.onerror = event => onMessage({ type: "error", message: event.message })
    const wheel = import.meta.env.VITE_HYPOTHESIS_WHEEL
    const request: Request = {
      type: "load",
      role,
      source,
      hypothesisWheel: wheel ? new URL(wheel, document.baseURI).href : null,
      channel,
    }
    worker.postMessage(request)
    return worker
  }

  load(source: ProjectSource) {
    if (this.dashboard !== null) {
      return
    }
    this.setStatus({ stage: "loading", source })
    const channel = `hypofuzz-database-${crypto.randomUUID()}`

    this.dashboard = this.start({ kind: "dashboard" }, source, channel, response => {
      switch (response.type) {
        case "progress":
          // also sent for anything printed later, which nobody is watching for
          if (this.status.stage === "loading") {
            this.setStatus({ log: [...this.status.log, response.message] })
          }
          break
        case "ready": {
          this.setStatus({ stage: "ready" })
          // Start fuzzing only once the dashboard is listening, so that it
          // hears about everything the workers do.
          const count = defaultWorkers()
          for (let index = 0; index < count; index++) {
            this.startWorker({ kind: "worker", index, of: count }, source, channel)
          }
          break
        }
        case "error":
          this.setStatus({ stage: "error", error: response.message })
          break
        case "event":
          if (this.websocket?.id === response.id) {
            this.websocket.listener(response.data)
          }
          break
        case "get":
          this.requests.get(response.id)?.(response.body)
          this.requests.delete(response.id)
          break
      }
    })
  }

  private startWorker(role: Role, source: ProjectSource, channel: string) {
    const worker = this.start(role, source, channel, response => {
      if (response.type === "ready") {
        this.workers.push(worker)
        this.setStatus({ workers: this.workers.length })
        worker.postMessage({ type: "pause", paused: this.status.paused } as Request)
      } else if (response.type === "error") {
        this.workers = this.workers.filter(w => w !== worker)
        this.setStatus({ workers: this.workers.length, workerError: response.message })
        console.error("A fuzz worker stopped:", response.message)
      }
    })
  }

  // Receive the dashboard events for the overview page, or for the page of the
  // test `nodeid`. Returns a function to stop receiving them.
  connect(nodeid: string | null, listener: (data: string) => void): () => void {
    const id = this.nextId++
    this.websocket = { id, listener }
    this.dashboard?.postMessage({ type: "connect", id, nodeid } as Request)
    return () => {
      if (this.websocket?.id === id) {
        this.websocket = null
      }
    }
  }

  // The body of the dashboard's response to a GET request for `path`.
  get(path: string): Promise<string | null> {
    if (this.status.stage !== "ready") {
      return Promise.resolve(null)
    }
    return new Promise(resolve => {
      const id = this.nextId++
      this.requests.set(id, resolve)
      this.dashboard?.postMessage({ type: "get", id, path } as Request)
    })
  }

  setPaused(paused: boolean) {
    for (const worker of this.workers) {
      worker.postMessage({ type: "pause", paused } as Request)
    }
    this.setStatus({ paused })
  }
}

let backend: Backend | null = null

// Created on first use, so that builds which don't run in the browser can
// drop all of this.
export function getBackend(): Backend {
  if (backend === null) {
    backend = new Backend()
  }
  return backend
}

export function useBackendStatus(): BackendStatus {
  const backend = getBackend()
  return useSyncExternalStore(backend.subscribe, backend.getStatus)
}
