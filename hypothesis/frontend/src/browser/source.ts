import type { ProjectSource } from "./protocol"

// The project to fuzz is part of the url, so that a link to it can be shared.
//
//   ?pypi=name            ?pypi=name==1.2.3
//   ?github=owner/repo    ?github=owner/repo@ref
//   ?example
//
// each optionally with &path=some/tests, to only collect tests from there.
export function sourceFromUrl(search: string): ProjectSource | null {
  const params = new URLSearchParams(search)
  const path = params.get("path") || undefined

  const pypi = params.get("pypi")
  if (pypi) {
    const [name, version] = pypi.split("==")
    return { kind: "pypi", name, version, path }
  }

  const github = params.get("github")?.match(/^([^/@]+)\/([^/@]+)(?:@(.+))?$/)
  if (github) {
    return { kind: "github", owner: github[1], repo: github[2], ref: github[3], path }
  }

  if (params.has("example")) {
    return { kind: "example", path }
  }
  return null
}

// The url parameters for whatever the user typed or pasted to name a project,
// or null if we can't tell what they meant.
export function searchFromInput(input: string, path: string = ""): string | null {
  input = input.trim()
  const params = new URLSearchParams()

  const githubUrl = input.match(
    /^(?:https?:\/\/)?github\.com\/([^/\s]+)\/([^/\s#?]+?)(?:\.git)?(?:\/tree\/([^/\s#?]+)(?:\/([^\s#?]+))?)?\/?(?:[#?].*)?$/,
  )
  const pypiUrl = input.match(
    /^(?:https?:\/\/)?pypi\.org\/project\/([^/\s]+)(?:\/([^/\s]+))?\/?$/,
  )
  if (githubUrl) {
    const [, owner, repo, ref, subdirectory] = githubUrl
    params.set("github", `${owner}/${repo}` + (ref ? `@${ref}` : ""))
    path = path || subdirectory || ""
  } else if (pypiUrl) {
    params.set("pypi", pypiUrl[1] + (pypiUrl[2] ? `==${pypiUrl[2]}` : ""))
  } else if (/^[\w.-]+\/[\w.-]+(@\S+)?$/.test(input)) {
    params.set("github", input)
  } else if (/^[\w.-]+(==[\w.!+-]+)?$/.test(input)) {
    params.set("pypi", input)
  } else {
    return null
  }

  if (path.trim()) {
    params.set("path", path.trim())
  }
  return `?${params}`
}

export function describeSource(source: ProjectSource): string {
  switch (source.kind) {
    case "pypi":
      return source.name + (source.version ? ` ${source.version}` : "")
    case "github":
      return `${source.owner}/${source.repo}` + (source.ref ? `@${source.ref}` : "")
    case "example":
      return "Example tests"
  }
}
