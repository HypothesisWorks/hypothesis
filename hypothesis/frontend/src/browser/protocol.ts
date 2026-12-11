// The messages between the page (backend.ts) and the worker which runs
// HypoFuzz under Pyodide (worker.ts).

export type ProjectSource =
  | { kind: "pypi"; name: string; version?: string; path?: string }
  | { kind: "github"; owner: string; repo: string; ref?: string; path?: string }
  | { kind: "example"; path?: string }

export type Request =
  | { type: "load"; source: ProjectSource; hypothesisWheel: string | null }
  // start sending events for the overview page (null), or for a test's page.
  | { type: "connect"; nodeid: string | null }
  | { type: "api"; id: number; endpoint: string }
  | { type: "pause"; paused: boolean }

export type Response =
  | { type: "progress"; message: string }
  | { type: "ready" }
  | { type: "error"; message: string }
  // a json-encoded dashboard event, as the dashboard would send over its websocket.
  | { type: "event"; data: string }
  | { type: "api"; id: number; data: string | null }
