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

  if (USE_PYODIDE) {
    const body = await getBackend().get(`/api/${endpoint}`)
    return body === null ? null : JSON.parse(body)
  }

  try {
    const response = await fetch(`/api/${endpoint}`)
    return await response.json()
  } catch (e) {
    console.error(`Failed to fetch /api/${endpoint}`, e)
    return null
  }
}

export async function fetchPatches<T>(nodeid: string): Promise<T | null> {
  const data = await fetchData<T>(`patches/${nodeid}`)
  if (import.meta.env.VITE_USE_DASHBOARD_STATE === "1") {
    return (data as any)?.patches?.[nodeid]
  }
  return data
}

export async function fetchAvailablePatches(): Promise<string[] | null> {
  const data = await fetchData<string[]>(`available_patches/`)
  if (import.meta.env.VITE_USE_DASHBOARD_STATE === "1") {
    const patches = (data as any)?.patches
    return Object.keys(patches).filter(
      nodeid => patches[nodeid].failing || patches[nodeid].covering,
    )
  }
  return data
}

export async function fetchCollectionStatus(): Promise<CollectionResult[] | null> {
  const data = await fetchData<CollectionResult[]>(`collection_status/`)
  if (import.meta.env.VITE_USE_DASHBOARD_STATE === "1") {
    return (data as any)?.collection_status
  }
  return data
}
