// Warms up the browser's cache for the demos, from the page which lists them.
//
// Starting Python as the ghostwriter demo does, and then throwing it away,
// fetches Pyodide, Hypothesis, and the packages they need from the same urls
// which the demos use, so that a demo opened from here starts from the cache.

const { pyodideUrl, wheel, workerUrl, driverUrl } =
  document.getElementById("demos-preload").dataset
// what the HypoFuzz demo loads, beyond what the ghostwriter does
const HYPOFUZZ_PACKAGES = ["libcst", "starlette", "anyio"]

// This is tens of megabytes, and a few seconds of work, so we only do it for
// a computer which will hardly notice, and which hasn't asked us to save data.
const worthwhile =
  !matchMedia("(pointer: coarse)").matches &&
  navigator.hardwareConcurrency >= 4 &&
  (navigator.deviceMemory ?? 8) >= 4 &&
  !navigator.connection?.saveData

if (worthwhile) {
  ;(window.requestIdleCallback ?? setTimeout)(() => {
    const worker = new Worker(workerUrl, { type: "module" })
    worker.onmessage = ({ data }) => data.type === "result" && worker.terminate()
    worker.postMessage({
      id: 0,
      type: "init",
      request: {
        pyodideUrl,
        wheel: wheel.endsWith(".whl") ? new URL(wheel, location.href).href : wheel,
        driverUrl: new URL(driverUrl, location.href).href,
        alsoFetch: HYPOFUZZ_PACKAGES,
      },
    })
  })
}
