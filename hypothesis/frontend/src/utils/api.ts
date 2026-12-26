import { getBackend, USE_PYODIDE } from "src/browser/backend"

export interface CollectionResult {
  database_key: string
  nodeid: string
  status: string
  status_reason?: string
}

export async function fetchData<T>(endpoint: string): Promise<T | null> {
  if (import.meta.env.VITE_USE_DASHBOARD_STATE === "1") {
    const response = await fetch(
      new URL(/* @vite-ignore */ "dashboard_state/api.json", import.meta.url),
    )
    return await response.json()
  }

  const body = await fetchText(endpoint)
  return body === null ? null : JSON.parse(body)
}

async function fetchText(endpoint: string): Promise<string | null> {
  if (USE_PYODIDE) {
    // the body is empty if there was an error
    return (await getBackend().get(`/api/${decodeURIComponent(endpoint)}`)) || null
  }

  try {
    const response = await fetch(`/api/${endpoint}`)
    return response.ok ? await response.text() : null
  } catch (e) {
    console.error(`Failed to fetch /api/${endpoint}`, e)
    return null
  }
}

export type PatchType = "failing" | "covering"

// The types of patch available for each nodeid which has any, in display order.
export async function fetchAvailablePatches(): Promise<Map<string, PatchType[]>> {
  const data = await fetchData<any>(`available_patches/`)
  const available: [string, PatchType[]][] =
    import.meta.env.VITE_USE_DASHBOARD_STATE === "1"
      ? Object.entries<any>(data.patches).map(([nodeid, patches]) => [
          nodeid,
          (["failing", "covering"] as const).filter(type => patches[type]),
        ])
      : Object.entries(data ?? {})
  return new Map(available.filter(([, types]) => types.length > 0))
}

function patchEndpoint(type: PatchType, nodeid: string): string {
  // bash expands ! inside double quotes, but cmd.exe doesn't support single quotes
  return `patch/${type}/${encodeURIComponent(nodeid).replace(/!/g, "%21")}`
}

// The patch for one test, or for every test if there's no nodeid.
export async function fetchPatch(
  type: PatchType,
  nodeid: string = "",
): Promise<string | null> {
  if (import.meta.env.VITE_USE_DASHBOARD_STATE === "1") {
    const data = await fetchData<any>("")
    return (nodeid ? data.patches[nodeid] : data.combined_patches)?.[type] ?? null
  }
  return await fetchText(patchEndpoint(type, nodeid))
}

// A shell command to apply a patch, or null if there's no server to get it from.
export function applyPatchCommand(type: PatchType, nodeid: string = ""): string | null {
  if (import.meta.env.VITE_USE_DASHBOARD_STATE === "1" || USE_PYODIDE) {
    return null
  }
  return `curl -fsS "${window.location.origin}/api/${patchEndpoint(type, nodeid)}" | git apply`
}

export async function fetchCollectionStatus(): Promise<CollectionResult[] | null> {
  const data = await fetchData<CollectionResult[]>(`collection_status/`)
  if (import.meta.env.VITE_USE_DASHBOARD_STATE === "1") {
    return (data as any)?.collection_status
  }
  return data
}
