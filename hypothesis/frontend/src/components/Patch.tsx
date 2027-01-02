import "highlight.js/styles/github.css"

import { faCheck, faCopy, faDownload } from "@fortawesome/free-solid-svg-icons"
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome"
import { useEffect, useState } from "react"
import { applyPatchCommand, fetchPatch, PatchType } from "src/utils/api"
import { highlightPatch } from "src/utils/highlightPatch"
import { readableNodeid } from "src/utils/utils"

function CopyControl({ text, title }: { text: string; title: string }) {
  const [copySuccess, setCopySuccess] = useState(false)

  const handleCopy = async () => {
    await navigator.clipboard.writeText(text)
    setCopySuccess(true)
    setTimeout(() => {
      setCopySuccess(false)
    }, 2000)
  }

  // browsers only provide this over https, or for localhost
  if (!navigator.clipboard) {
    return null
  }

  return (
    <div
      className={`patch__controls__control ${copySuccess ? "patch__controls__control--success" : ""}`}
      onClick={handleCopy}
      title={title}
    >
      <FontAwesomeIcon icon={copySuccess ? faCheck : faCopy} />
    </div>
  )
}

// The patch for one test, or for every test if there's no nodeid.
export function Patch({ type, nodeid }: { type: PatchType; nodeid?: string }) {
  const [patch, setPatch] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    fetchPatch(type, nodeid).then(data => {
      setPatch(data)
      setLoading(false)
    })
  }, [type, nodeid])

  if (patch === null) {
    return <p>{loading ? "Loading patch..." : "No changes to make"}</p>
  }

  const command = applyPatchCommand(type, nodeid)

  const handleDownload = () => {
    const blob = new Blob([patch], { type: "text/plain" })
    const url = URL.createObjectURL(blob)
    const a = document.createElement("a")
    a.href = url
    // drop the filename, use just the test name
    a.download = `${type}-${nodeid ? readableNodeid(nodeid) : "all"}.patch`
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
  }

  return (
    <>
      {command && (
        <div className="patch">
          <div className="patch__controls">
            <CopyControl text={command} title="Copy command" />
          </div>
          <pre className="patch__pre">
            <code className="nohighlight">{command}</code>
          </pre>
        </div>
      )}
      <div className="patch">
        <div className="patch__controls">
          <CopyControl text={patch} title="Copy patch" />
          <div
            className="patch__controls__control"
            onClick={handleDownload}
            title="Download patch"
          >
            <FontAwesomeIcon icon={faDownload} />
          </div>
        </div>
        <pre className="patch__pre">
          <code
            className="nohighlight"
            dangerouslySetInnerHTML={{ __html: highlightPatch(patch) }}
          />
        </pre>
      </div>
    </>
  )
}
