import "highlight.js/styles/github.css"

import hljs from "highlight.js/lib/core"
import python from "highlight.js/lib/languages/python"
import { useEffect, useRef, useState } from "react"
import { Pagination } from "src/components/Pagination"
import { TycheSection } from "src/tyche/TycheSection"
import { Observation } from "src/types/dashboard"

hljs.registerLanguage("python", python)

interface Props {
  observations: { raw: Observation[]; filtered: Observation[] }
  observationCategory: "covering" | "rolling"
}

const perPage = 30

export function Representation({
  observations,
  observationCategory: observationType,
}: Props) {
  const observationsDivRef = useRef<HTMLDivElement>(null)
  const [requestedPage, setPage] = useState(0)

  const rawRepresentations = new Map<string, number>()
  observations.filtered.forEach(observation => {
    const repr = observation.representation
    rawRepresentations.set(repr, (rawRepresentations.get(repr) || 0) + 1)
  })

  const pageCount = Math.ceil(rawRepresentations.size / perPage)
  // the last page might have been removed while we were on it, if observations were
  // deleted or filtered out
  const page = Math.min(requestedPage, Math.max(pageCount - 1, 0))

  useEffect(() => {
    // reset when switching from e.g. covering to rolling, since one might have fewer
    // observations than the other.
    setPage(0)
  }, [observationType])

  function reHighlight() {
    if (observationsDivRef.current) {
      // only highlight new elements
      observationsDivRef.current
        .querySelectorAll("code:not([data-highlighted='yes'])")
        .forEach(element => {
          hljs.highlightElement(element as HTMLElement)
        })
    }
  }

  useEffect(() => {
    reHighlight()
  }, [observations, page])

  const representations = Array.from(rawRepresentations.entries())
    .sortKey(([rep, count]) => -count)
    .slice(page * perPage, (page + 1) * perPage)

  return (
    <TycheSection
      title="Test cases"
      defaultState="closed"
      onStateChange={state => {
        if (state === "open") {
          // wait for observationsDivRef to be set before rehighlighting
          requestAnimationFrame(() => {
            reHighlight()
          })
        }
      }}
    >
      <div ref={observationsDivRef}>
        {pageCount > 1 && (
          <div
            style={{
              display: "flex",
              justifyContent: "flex-end",
              marginBottom: "12px",
            }}
          >
            <Pagination
              currentPage={page}
              pageCount={pageCount}
              onPageChange={setPage}
            />
          </div>
        )}

        {representations.map(([rep, count]) => (
          // establish a new positioning context for the absolutely-positioned pill
          <div
            key={rep}
            style={{ position: "relative" }}
            className="tyche__representation__example"
          >
            <pre>
              <code className="language-python">{rep}</code>
            </pre>
            {count > 1 && (
              <div className="tyche__representation__example__count">x {count}</div>
            )}
          </div>
        ))}

        {pageCount > 1 && (
          <div
            style={{ display: "flex", justifyContent: "flex-end", marginTop: "12px" }}
          >
            <Pagination
              currentPage={page}
              pageCount={pageCount}
              onPageChange={setPage}
            />
          </div>
        )}
      </div>
    </TycheSection>
  )
}
