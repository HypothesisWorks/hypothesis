// The messages between the page (backend.ts) and the workers which run
// HypoFuzz under Pyodide (worker.ts).

export type ProjectSource =
  | { kind: "pypi"; name: string; version?: string; path?: string }
  | { kind: "github"; owner: string; repo: string; ref?: string; path?: string }
  | { kind: "example"; path?: string }

// As with `hypothesis fuzz`, there is one dashboard, and any number of workers
// which fuzz. They don't talk to each other, except through the database.
export type Role = { kind: "dashboard" } | { kind: "worker"; index: number; of: number }

export type Request =
  | {
      type: "load"
      role: Role
      source: ProjectSource
      hypothesisWheel: string | null
      // the workers of one tab share their database changes over this channel
      channel: string
    }
  // For the dashboard: open a websocket for the overview page (null), or for a
  // test's page, in place of any previous one.
  | { type: "connect"; id: number; nodeid: string | null }
  // For the dashboard: a GET request to this path.
  | { type: "get"; id: number; path: string }
  // For workers.
  | { type: "pause"; paused: boolean }

export type Response =
  | { type: "progress"; message: string }
  | { type: "ready" }
  | { type: "error"; message: string }
  // a message from the dashboard's websocket `id`
  | { type: "event"; id: number; data: string }
  | { type: "get"; id: number; body: string | null }
