import { faArrowRight } from "@fortawesome/free-solid-svg-icons"
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome"
import { useEffect, useState } from "react"
import { Link } from "react-router-dom"
import { Collapsible } from "src/components/Collapsible"
import { Patch } from "src/components/Patch"
import { TestPatches } from "src/components/TestPatches"
import { fetchAvailablePatches, PatchType } from "src/utils/api"

export function PatchesPage() {
  const [patches, setPatches] = useState<Map<string, PatchType[]> | null>(null)

  useEffect(() => {
    fetchAvailablePatches().then(data => {
      setPatches(data)
    })
  }, [])

  const description = (
    <p style={{ margin: "1rem 0" }}>
      HypoFuzz can save the inputs it finds as explicit <code>@example()</code>s in your
      tests, so that every ordinary run of your test suite tries them. Apply the{" "}
      <b>failing</b> patches to reproduce each bug and keep it from coming back, and the{" "}
      <b>covering</b> patches to quickly run all the code which HypoFuzz has reached.{" "}
      <a href="https://hypothesis.readthedocs.io/en/latest/hypofuzz/patches.html">
        Read more in the docs
      </a>
      .
    </p>
  )

  if (patches === null || patches.size === 0) {
    return (
      <div className="card">
        <div className="card__header">Patches</div>
        {description}
        <p>{patches === null ? "Loading..." : "No tests with patches present."}</p>
      </div>
    )
  }

  const withType = (type: PatchType) =>
    Array.from(patches.keys()).filter(nodeid => patches.get(nodeid)!.includes(type))
  const failing = withType("failing")
  const covering = withType("covering")
  const combined = [
    { type: "failing", title: "All failures", count: failing.length },
    { type: "covering", title: "All covering examples", count: covering.length },
  ] as const

  return (
    <div className="card">
      <div className="card__header">Patches</div>
      {description}
      {combined
        // for a single test, this would be the same as the patch for that test
        .filter(({ count }) => count > 1)
        .map(({ type, title, count }) => (
          <Collapsible
            key={type}
            title={`${title} (${count} tests)`}
            headerClass="patches__test"
            defaultState="closed"
          >
            <Patch type={type} />
          </Collapsible>
        ))}
      {/* tests with failing patches first */}
      {Array.from(new Set([...failing, ...covering])).map(nodeid => (
        <Collapsible
          key={nodeid}
          title={
            <div style={{ display: "flex", alignItems: "center" }}>
              <span>{nodeid}</span>
              {failing.includes(nodeid) && (
                <span
                  className="pill pill__failure"
                  style={{ marginLeft: "8px", whiteSpace: "nowrap" }}
                >
                  Failing
                </span>
              )}
              <Link
                to={`/tests/${encodeURIComponent(nodeid)}`}
                className="patches__test__link"
                style={{
                  marginLeft: "8px",
                }}
              >
                View test <FontAwesomeIcon icon={faArrowRight} />
              </Link>
            </div>
          }
          headerClass="patches__test"
          defaultState="closed"
        >
          <TestPatches nodeid={nodeid} types={patches.get(nodeid)!} />
        </Collapsible>
      ))}
    </div>
  )
}
