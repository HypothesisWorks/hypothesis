// Runs the ghostwriter under Pyodide, for the demo at /demo/ghostwriter/.
// See ghostwriter.js for the page, and ghostwriter.py for the Python side.

let driver = null
// The request we're handling, which is the one that any output belongs to.
let current = null
// Requests are handled one at a time, in the order that they arrive.
let queue = Promise.resolve()

const status = text => self.postMessage({ type: "status", text })

// The packages we need which come with Pyodide. The HypoFuzz demo loads most
// of these too, and from the same place, so each can use what the other cached.
const PACKAGES = ["micropip", "packaging", "pytest", "click", "platformdirs"]

async function init({ pyodideUrl, wheel, driverUrl, alsoFetch = [] }) {
  status("Starting Python")
  const { loadPyodide } = await import(`${pyodideUrl}pyodide.mjs`)
  const pyodide = await loadPyodide({ indexURL: pyodideUrl })
  // Pass on output as it's written, rather than a line at a time, so that
  // you can watch the progress of the tests.
  const decoder = new TextDecoder()
  const write = buffer => {
    const text = decoder.decode(buffer, { stream: true })
    self.postMessage({ type: "output", id: current, text })
    return buffer.length
  }
  pyodide.setStdout({ write })
  pyodide.setStderr({ write })
  status("Installing Hypothesis")
  await pyodide.loadPackage(PACKAGES, { messageCallback: () => {} })
  // for demos-preload.js, which wants these in the browser's cache
  await pyodide.loadPackage(alsoFetch, { messageCallback: () => {} }).catch(() => {})
  await pyodide.pyimport("micropip").install([wheel, "black"])
  status("Starting the ghostwriter")
  const source = await (await fetch(driverUrl)).text()
  pyodide.FS.writeFile("/home/pyodide/ghostwriter_demo.py", source)
  driver = pyodide.pyimport("ghostwriter_demo")
  driver.set_reporter(status)
  return pyodide.runPython(
    "import hypothesis, platform; " +
      "f'Hypothesis {hypothesis.__version__} on Python {platform.python_version()}'",
  )
}

const handlers = {
  init,
  write: async request => JSON.parse(await driver.write(JSON.stringify(request))),
  run: async request => ({ exitCode: await driver.run(JSON.stringify(request)) }),
}

self.onmessage = ({ data: { id, type, request } }) => {
  queue = queue.then(async () => {
    current = id
    try {
      if (type !== "init" && driver === null) {
        throw new Error("Python isn't running.")
      }
      self.postMessage({ type: "result", id, result: await handlers[type](request) })
    } catch (error) {
      self.postMessage({ type: "result", id, error: String(error) })
    }
  })
}
