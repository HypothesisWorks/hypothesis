// Separate from backend.ts so that other builds can replace it with
// noWorker.ts, as Vite bundles any worker it sees, whether or not it's used.
export function createWorker(): Worker {
  return new Worker(new URL("./worker.ts", import.meta.url), { type: "module" })
}
