import "src/styles/styles.scss"
// ensure our array prototype definitions get loaded
import "src/utils/prototypes"

import React from "react"
import ReactDOM from "react-dom/client"
import { App } from "src/App"

if (import.meta.env.DEV) {
  // StrictMode calls our reducer twice for each event, and it modifies the tests in place
  console.warn(
    "%cThis is a development build, which counts every report and observation twice. " +
      "Use `npm run build` to see the real numbers.",
    "font-size: 1.5em; font-weight: bold",
  )
}

ReactDOM.createRoot(document.getElementById("app")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
