// Stands in for createWorker.ts in builds which don't run HypoFuzz in the browser.
export function createWorker(): Worker {
  throw new Error("this dashboard was not built to run HypoFuzz in the browser")
}
