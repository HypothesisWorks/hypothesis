import React, { useEffect, useRef, useState } from "react"

import { getBackend, useBackendStatus } from "./backend"
import { hostHref, hostWindow } from "./host"
import { describeSource, searchFromInput, sourceFromUrl } from "./source"

// projects whose tests are known to work here, to get people started
const SUGGESTIONS = ["jab/bidict", "attrs"]

function chooseProject(search: string) {
  // A full page load, so that we always start from a fresh Python interpreter.
  hostWindow().location.search = search
}

function ProjectForm() {
  const [project, setProject] = useState("")
  const [path, setPath] = useState("")
  const search = searchFromInput(project, path)

  return (
    <div className="card">
      <div className="card__header">Fuzz a project in your browser</div>
      <div className="card__text">
        <p className="card__text__paragraph">
          HypoFuzz will download the project, then find and fuzz its Hypothesis tests,
          right here in this tab. Nothing is sent to a server.
        </p>
        <form
          className="project-picker__form"
          onSubmit={event => {
            event.preventDefault()
            if (search !== null) {
              chooseProject(search)
            }
          }}
        >
          <label className="project-picker__label">
            GitHub repository or PyPI package
            <input
              className="project-picker__input"
              value={project}
              onChange={event => setProject(event.target.value)}
              placeholder="owner/repo, a github.com url, or a package name"
              autoFocus
            />
          </label>
          <label className="project-picker__label">
            Tests to collect (optional)
            <input
              className="project-picker__input"
              value={path}
              onChange={event => setPath(event.target.value)}
              placeholder="tests/"
            />
          </label>
          <button
            className="project-picker__button"
            type="submit"
            disabled={search === null}
          >
            Start fuzzing
          </button>
        </form>
        <p className="card__text__paragraph">
          Or try{" "}
          {SUGGESTIONS.map(suggestion => (
            <React.Fragment key={suggestion}>
              <a href={hostHref(searchFromInput(suggestion)!)} target="_top">
                {suggestion}
              </a>
              {", "}
            </React.Fragment>
          ))}
          or{" "}
          <a href={hostHref("?example")} target="_top">
            a few example tests
          </a>
          .
        </p>
        <p className="card__text__paragraph">
          This works for pure-Python projects, and for those whose compiled dependencies
          are{" "}
          <a
            href="https://pyodide.org/en/stable/usage/packages-in-pyodide.html"
            target="_top"
          >
            available in Pyodide
          </a>
          . Your progress is saved in this browser, for when you come back.{" "}
          <a href="https://hypothesis.readthedocs.io/en/latest/hypofuzz/" target="_top">
            Run HypoFuzz yourself
          </a>{" "}
          for the real thing.
        </p>
      </div>
    </div>
  )
}

function LoadingLog({ log }: { log: string[] }) {
  const ref = useRef<HTMLPreElement>(null)
  useEffect(() => {
    ref.current?.scrollTo(0, ref.current.scrollHeight)
  }, [log])

  return (
    <pre className="project-picker__log" ref={ref}>
      {log.join("\n")}
    </pre>
  )
}

// Shows the dashboard once there's a project being fuzzed, and until then
// whatever it takes to get there.
export function ProjectGate({ children }: { children: React.ReactNode }) {
  const status = useBackendStatus()
  const source = sourceFromUrl(window.location.search)

  useEffect(() => {
    // the url only changes with a page load, so there's only ever one project
    const source = sourceFromUrl(window.location.search)
    if (source !== null) {
      getBackend().load(source)
    }
  }, [])

  if (status.stage === "ready") {
    return children
  }

  return (
    <div className="project-picker">
      {source === null ? (
        <ProjectForm />
      ) : (
        <div className="card">
          <div className="card__header">
            {status.stage === "error" ? "Could not fuzz" : "Getting ready to fuzz"}{" "}
            {describeSource(source)}
          </div>
          <LoadingLog log={status.log} />
          {status.stage === "error" && (
            <>
              <pre className="project-picker__error">{status.error}</pre>
              <a href={hostHref()} target="_top">
                Choose another project
              </a>
            </>
          )}
        </div>
      )}
    </div>
  )
}
