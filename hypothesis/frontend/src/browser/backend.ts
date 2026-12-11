// Stands in for the dashboard's server when HypoFuzz runs in the browser:
// starts the worker, and passes messages between it and the rest of the page.

import { useSyncExternalStore } from "react"

import { createWorker } from "./createWorker"
import type { ProjectSource, Request, Response } from "./protocol"

export const USE_PYODIDE = import.meta.env.VITE_USE_PYODIDE === "1"

export interface BackendStatus {
  stage: "idle" | "loading" | "ready" | "error"
  source: ProjectSource | null
  log: string[]
  error: string | null
  paused: boolean
}

class Backend {
  private worker: Worker | null = null
  private status: BackendStatus = {
    stage: "idle",
    source: null,
    log: [],
    error: null,
    paused: false,
  }
  private statusListeners = new Set<() => void>()
  private eventListener: ((data: string) => void) | null = null
  private apiRequests = new Map<number, (data: string | null) => void>()
  private nextApiId = 0

  getStatus = () => this.status

  subscribe = (listener: () => void) => {
    this.statusListeners.add(listener)
    return () => this.statusListeners.delete(listener)
  }

  private setStatus(status: Partial<BackendStatus>) {
    this.status = { ...this.status, ...status }
    this.statusListeners.forEach(listener => listener())
  }

  private send(request: Request) {
    this.worker?.postMessage(request)
  }

  load(source: ProjectSource) {
    if (this.worker !== null) {
      return
    }
    this.worker = createWorker()
    this.worker.onmessage = (event: MessageEvent<Response>) =>
      this.onMessage(event.data)
    this.worker.onerror = event =>
      this.setStatus({ stage: "error", error: event.message })
    this.setStatus({ stage: "loading", source })

    const wheel = import.meta.env.VITE_HYPOTHESIS_WHEEL
    this.send({
      type: "load",
      source,
      hypothesisWheel: wheel ? new URL(wheel, document.baseURI).href : null,
    })
  }

  private onMessage(response: Response) {
    switch (response.type) {
      case "progress":
        // also sent for output from the tests while we fuzz, which nobody is
        // watching for, and which would grow without bound.
        if (this.status.stage === "loading") {
          this.setStatus({ log: [...this.status.log, response.message] })
        }
        break
      case "ready":
        this.setStatus({ stage: "ready" })
        break
      case "error":
        this.setStatus({ stage: "error", error: response.message })
        break
      case "event":
        this.eventListener?.(response.data)
        break
      case "api":
        this.apiRequests.get(response.id)?.(response.data)
        this.apiRequests.delete(response.id)
        break
    }
  }

  // Receive the dashboard events for the overview page, or for the page of the
  // test `nodeid`. Returns a function to stop receiving them.
  connect(nodeid: string | null, listener: (data: string) => void): () => void {
    this.eventListener = listener
    this.send({ type: "connect", nodeid })
    return () => {
      if (this.eventListener === listener) {
        this.eventListener = null
      }
    }
  }

  api(endpoint: string): Promise<string | null> {
    if (this.status.stage !== "ready") {
      return Promise.resolve(null)
    }
    return new Promise(resolve => {
      const id = this.nextApiId++
      this.apiRequests.set(id, resolve)
      this.send({ type: "api", id, endpoint })
    })
  }

  setPaused(paused: boolean) {
    this.send({ type: "pause", paused })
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
