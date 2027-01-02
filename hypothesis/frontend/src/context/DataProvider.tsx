import React, {
  createContext,
  useContext,
  useEffect,
  useReducer,
  useRef,
  useState,
} from "react"
import { getBackend, USE_PYODIDE } from "src/browser/backend"
import { ProgressBar } from "src/components/ProgressBar"
import { useNotification } from "src/context/NotificationProvider"
import { NOT_PRESENT_STRING, PRESENT_STRING } from "src/tyche/Tyche"
import { Failure, FatalFailure, Observation, Report } from "src/types/dashboard"
import { Test } from "src/types/test"
import { fuzzjsonReviver } from "src/utils/fuzzjson"

interface DataContextType {
  tests: Map<string, Test>
  socket: WebSocket | null
  testNotFound: boolean
  doLoadData: (nodeid: string | null) => void
  testsLoaded: () => boolean
}

const DataContext = createContext<DataContextType | null>(null)

interface DataProviderProps {
  children: React.ReactNode
}

interface LoadingStatus {
  // the number of tests collected by the dashboard.
  count_tests: number | null
  // the number of tests the dashboard has fully loaded from the database so far.
  count_tests_loaded: number | null
}

enum DashboardEventType {
  SET_STATUS = 1,
  ADD_TESTS = 2,
  ADD_REPORTS = 3,
  ADD_OBSERVATIONS = 4,
  ADD_FAILURES = 5,
  SET_FAILURES = 6,
  TEST_LOAD_FINISHED = 7,
  SET_FATAL_FAILURE = 8,
  REMOVE_CORPUS_OBSERVATIONS = 9,
  ADD_VERSION = 10,
}

// keep in sync with websocket.py
const CLOSE_NOT_FOUND = 4404
const RECONNECT_DELAY = 2000 // milliseconds
const USE_WEBSOCKET = !USE_PYODIDE && import.meta.env.VITE_USE_DASHBOARD_STATE !== "1"

// The status of a test depends on how long ago it last ran, so check that this often even
// if there are no events.
const STATUS_INTERVAL = 30_000 // milliseconds

type TestsAction =
  | { type: "reset" }
  | { type: "tick" }
  | {
      type: DashboardEventType.SET_STATUS
      loading_status: LoadingStatus
    }
  | {
      type: DashboardEventType.ADD_TESTS
      tests: {
        database_key: string
        nodeid: string
        failures: Map<string, Failure>
        fatal_failure: FatalFailure | null
      }[]
    }
  | {
      type: DashboardEventType.ADD_REPORTS
      nodeid: string
      worker_uuid: string
      reports: Report[]
      stability: number | null
    }
  | {
      type: DashboardEventType.ADD_VERSION
      nodeid: string
      database_key: string
      reports_by_worker: Map<string, Report[]>
    }
  | {
      type: DashboardEventType.ADD_FAILURES
      nodeid: string
      failures: Map<string, Failure>
    }
  | {
      type: DashboardEventType.SET_FAILURES
      nodeid: string
      failures: Map<string, Failure>
    }
  | {
      type: DashboardEventType.ADD_OBSERVATIONS
      nodeid: string
      observation_type: "rolling" | "corpus"
      observations: Observation[]
    }
  | {
      type: DashboardEventType.REMOVE_CORPUS_OBSERVATIONS
      nodeid: string
      observations: Observation[]
    }
  | {
      type: DashboardEventType.TEST_LOAD_FINISHED
      nodeids: string[]
    }
  | {
      type: DashboardEventType.SET_FATAL_FAILURE
      nodeid: string
      fatal_failure: FatalFailure | null
    }
function prepareObservations(observations: Observation[]) {
  // compute uniqueness
  const reprCounts = new Map<string, number>()
  observations.forEach(obs => {
    reprCounts.set(obs.representation, (reprCounts.get(obs.representation) || 0) + 1)
  })

  observations.forEach(observation => {
    const count = reprCounts.get(observation.representation)!
    observation.isUnique = count == 1
    observation.isDuplicate = count > 1
  })

  // We want tyche to be able to rely on observations having a value for every feature. This makes
  // things easier for e.g. the sorting logic. To support this, first make a set of all features.
  // Then, for each observation, if that feature is not present, insert it with value "Not present".
  //
  // Also, if an observation's feature value is ever "", change that to "Present". These come from
  // e.g. ``event(value)``, without an associated payload.
  const features = new Set<string>()
  observations.forEach(obs => {
    obs.features.forEach((value, feature) => {
      if (value === NOT_PRESENT_STRING) {
        // from an earlier call, when another observation had this feature
        obs.features.delete(feature)
      } else {
        features.add(feature)
      }
    })
  })

  observations.forEach(obs => {
    features.forEach(feature => {
      if (!obs.features.has(feature)) {
        obs.features.set(feature, NOT_PRESENT_STRING)
      }
    })

    for (const [feature, value] of obs.features) {
      if (value === "") {
        obs.features.set(feature, PRESENT_STRING)
      }
    }
  })
}

function testsReducer(
  state: Map<string, Test>,
  action: TestsAction,
): Map<string, Test> {
  const newState = new Map(state)

  function getOrCreateTest(nodeid: string): Test {
    if (newState.has(nodeid)) {
      return newState.get(nodeid)!
    } else {
      const test = new Test(null, nodeid, [], [], new Map(), null, new Map(), null)
      newState.set(test.nodeid, test)
      return test
    }
  }

  switch (action.type) {
    case "reset": {
      return new Map()
    }

    case "tick": {
      return newState
    }

    case DashboardEventType.SET_STATUS: {
      return state
    }

    case DashboardEventType.ADD_TESTS: {
      const { tests } = action
      for (const { database_key, nodeid, failures, fatal_failure } of tests) {
        const test = getOrCreateTest(nodeid)
        test.database_key = database_key
        failures.forEach((failure, interesting_origin) => {
          test.failures.set(interesting_origin, failure)
        })
        test.fatal_failure = fatal_failure
      }
      return newState
    }

    case DashboardEventType.ADD_REPORTS: {
      const { nodeid, worker_uuid, reports, stability } = action
      const test = getOrCreateTest(nodeid)
      for (const report of reports) {
        test.add_report(worker_uuid, report)
      }
      test.stability = stability
      return newState
    }

    case DashboardEventType.ADD_VERSION: {
      const { nodeid, database_key, reports_by_worker } = action
      getOrCreateTest(nodeid).other_versions.set(
        database_key,
        new Test(
          database_key,
          nodeid,
          [],
          [],
          new Map(),
          null,
          reports_by_worker,
          null,
        ),
      )
      return newState
    }

    case DashboardEventType.ADD_FAILURES: {
      const { nodeid, failures } = action
      const test = getOrCreateTest(nodeid)
      failures.forEach((failure, interesting_origin) => {
        test.failures.set(interesting_origin, failure)
      })
      return newState
    }

    case DashboardEventType.SET_FAILURES: {
      const { nodeid, failures } = action
      const test = getOrCreateTest(nodeid)
      test.failures = failures
      return newState
    }

    case DashboardEventType.ADD_OBSERVATIONS: {
      const { nodeid, observation_type, observations } = action
      const test = getOrCreateTest(nodeid)
      if (observation_type === "rolling") {
        // make sure to create a new ref, not mutate the existing one
        test.rolling_observations = [...test.rolling_observations, ...observations]
        // keep only the most recent 300 rolling observations, by run_start
        //
        // this is a good candidate for a proper nlogn SortedList
        test.rolling_observations = test.rolling_observations
          .sortKey(observation => -observation.run_start)
          .slice(0, 300)
        prepareObservations(test.rolling_observations)
      } else {
        console.assert(observation_type === "corpus")
        test.corpus_observations = [...test.corpus_observations, ...observations]
        prepareObservations(test.corpus_observations)
      }
      return newState
    }

    case DashboardEventType.REMOVE_CORPUS_OBSERVATIONS: {
      const { nodeid, observations } = action
      const test = getOrCreateTest(nodeid)
      test.corpus_observations = test.corpus_observations.filter(
        existing =>
          !observations.some(
            removed =>
              removed.run_start === existing.run_start &&
              removed.representation === existing.representation,
          ),
      )
      prepareObservations(test.corpus_observations)
      return newState
    }

    case DashboardEventType.TEST_LOAD_FINISHED: {
      const { nodeids } = action
      for (const nodeid of nodeids) {
        const test = getOrCreateTest(nodeid)
        test.load_finished_at = Date.now()
      }
      return newState
    }

    case DashboardEventType.SET_FATAL_FAILURE: {
      const { nodeid, fatal_failure } = action
      const test = getOrCreateTest(nodeid)
      test.fatal_failure = fatal_failure
      return newState
    }

    default:
      throw new Error("non-exhaustive switch in testsReducer")
  }
}

export function DataProvider({ children }: DataProviderProps) {
  const [socket, setSocket] = useState<WebSocket | null>(null)
  const [tests, dispatch] = useReducer(testsReducer, new Map<string, Test>())
  const [loadData, setLoadData] = useState(false)
  const [nodeid, setNodeid] = useState<string | null>(null)
  const [loadingStatus, setLoadingStatus] = useState<LoadingStatus>({
    count_tests: null,
    count_tests_loaded: null,
  })
  const { addNotification, updateNotification, dismissNotification } = useNotification()
  const statusNotification = useRef<number | null>(null)
  // only a server can tell us that there's no such test
  const [testNotFound, setTestNotFound] = useState(!USE_WEBSOCKET)

  useEffect(() => {
    const interval = setInterval(() => dispatch({ type: "tick" }), STATUS_INTERVAL)
    return () => clearInterval(interval)
  }, [])

  const doLoadData = (nodeid: string | null) => {
    setLoadData(true)
    setNodeid(nodeid)
  }

  const testsLoaded = () => {
    const now = Date.now()
    return (
      loadingStatus.count_tests_loaded !== null &&
      loadingStatus.count_tests !== null &&
      loadingStatus.count_tests_loaded === loadingStatus.count_tests &&
      Array.from(tests.values()).every(test => {
        if (test.load_finished_at === null) {
          return false
        }
        return now - test.load_finished_at > 200
      })
    )
  }

  useEffect(
    () => {
      if (!loadData) {
        return
      }

      // clear `tests` whenever we navigate to a new page. We want to avoid the following:
      //
      // * navigate to page A
      //   * tests[A] = v1
      // * navigate to page B
      //   * tests[B] = v2
      // * navigate back to page A
      //   * tests[A] = v1 + v1
      //
      // where the data in tests[A] gets doubled because we sent multiple e.g. ADD_REPORTS events,
      // where the backend re-sent the entire reports list under the assumption this was a fresh
      // page load, but the frontend simply appends them and duplicates the data.
      tests.clear()
      setTestNotFound(!USE_WEBSOCKET)
      setLoadingStatus({
        count_tests: null,
        count_tests_loaded: null,
      })

      // load data from local dashboard state json files iff the appropriate env var was set
      // during building.
      if (import.meta.env.VITE_USE_DASHBOARD_STATE === "1") {
        fetch(new URL(/* @vite-ignore */ "dashboard_state/tests.json", import.meta.url))
          .then(response => response.text())
          .then(text => JSON.parse(text, fuzzjsonReviver) as Record<string, any>)
          .then(data => {
            Object.entries(data).forEach(([nodeid, testData]) => {
              dispatch({
                type: DashboardEventType.ADD_TESTS,
                tests: [
                  {
                    database_key: testData.database_key,
                    nodeid: nodeid,
                    failures: new Map(
                      Object.entries(testData.failures).map(([key, value]) => [
                        key,
                        Failure.fromJson(value),
                      ]),
                    ),
                    fatal_failure: testData.fatal_failure,
                  },
                ],
              })

              for (const [worker_uuid, reports] of Object.entries(
                testData.reports_by_worker,
              )) {
                dispatch({
                  type: DashboardEventType.ADD_REPORTS,
                  nodeid: nodeid,
                  worker_uuid: worker_uuid,
                  reports: (reports as any[]).map(report =>
                    Report.fromJson(worker_uuid, report),
                  ),
                  stability: testData.stability,
                })
              }

              dispatch({
                type: DashboardEventType.TEST_LOAD_FINISHED,
                nodeids: [nodeid],
              })
            })
          })

        // json.parse is sync (blocks ui) and expensive. Push it to a background worker to make it async.
        // We pay a small serialization cost; ~5% by my measurement.
        const worker = new Worker(new URL("./jsonWorker.ts", import.meta.url), {
          type: "module",
        })
        fetch(
          new URL(
            /* @vite-ignore */ "dashboard_state/observations.json",
            import.meta.url,
          ),
        )
          .then(response => response.text())
          .then(text => {
            return new Promise<Record<string, { rolling: any[]; corpus: any[] }>>(
              resolve => {
                worker.onmessage = e => resolve(e.data)
                worker.postMessage(text)
              },
            )
          })
          .then(data => {
            for (const [nodeid, test] of Object.entries(data)) {
              dispatch({
                type: DashboardEventType.ADD_OBSERVATIONS,
                nodeid: nodeid,
                observation_type: "rolling",
                observations: test.rolling.map(Observation.fromJson),
              })
              dispatch({
                type: DashboardEventType.ADD_OBSERVATIONS,
                nodeid: nodeid,
                observation_type: "corpus",
                observations: test.corpus.map(Observation.fromJson),
              })
            }
          })

        return () => worker.terminate()
      }

      const onMessage = (message: string) => {
        const data = JSON.parse(message, fuzzjsonReviver)
        const type = Number(data.type)
        const count_tests = Number(data.count_tests)
        const count_tests_loaded = Number(data.count_tests_loaded)

        switch (type) {
          case DashboardEventType.SET_STATUS: {
            const loading_status = {
              count_tests: count_tests,
              count_tests_loaded: count_tests_loaded,
            }
            setLoadingStatus(loading_status)

            dispatch({
              type: DashboardEventType.SET_STATUS,
              loading_status: loading_status,
            })

            if (count_tests_loaded === count_tests) {
              if (statusNotification.current !== null) {
                dismissNotification(statusNotification.current)
                statusNotification.current = null
              }
              break
            }

            const progressContent = React.createElement(ProgressBar, {
              current: count_tests_loaded,
              total: count_tests,
              message: `Dashboard is still starting up (${count_tests_loaded}/${count_tests} tests loaded)`,
            })

            if (!statusNotification.current) {
              statusNotification.current = addNotification(progressContent, null)
            } else {
              updateNotification(statusNotification.current, progressContent, null)
            }

            break
          }

          case DashboardEventType.ADD_TESTS: {
            dispatch({
              type: DashboardEventType.ADD_TESTS,
              tests: data.tests.map((test: any) => ({
                database_key: test.database_key,
                nodeid: test.nodeid,
                failures: new Map(
                  Object.entries(test.failures).map(([key, value]) => [
                    key,
                    Failure.fromJson(value),
                  ]),
                ),
                fatal_failure: test.fatal_failure,
              })),
            })
            break
          }

          case DashboardEventType.ADD_REPORTS: {
            dispatch({
              type: DashboardEventType.ADD_REPORTS,
              nodeid: data.nodeid,
              worker_uuid: data.worker_uuid,
              reports: (data.reports as any[]).map(report =>
                Report.fromJson(data.worker_uuid, report),
              ),
              stability: data.stability,
            })
            break
          }

          case DashboardEventType.ADD_VERSION: {
            dispatch({
              type: DashboardEventType.ADD_VERSION,
              nodeid: data.nodeid,
              database_key: data.database_key,
              reports_by_worker: new Map(
                Object.entries(data.reports_by_worker).map(([worker_uuid, reports]) => [
                  worker_uuid,
                  (reports as any[]).map(report =>
                    Report.fromJson(worker_uuid, report),
                  ),
                ]),
              ),
            })
            break
          }

          case DashboardEventType.ADD_OBSERVATIONS: {
            dispatch({
              type: DashboardEventType.ADD_OBSERVATIONS,
              nodeid: data.nodeid,
              observation_type: data.observation_type,
              observations: data.observations.map(Observation.fromJson),
            })
            break
          }

          case DashboardEventType.REMOVE_CORPUS_OBSERVATIONS: {
            dispatch({
              type: DashboardEventType.REMOVE_CORPUS_OBSERVATIONS,
              nodeid: data.nodeid,
              observations: data.observations.map(Observation.fromJson),
            })
            break
          }

          case DashboardEventType.ADD_FAILURES: {
            dispatch({
              type: DashboardEventType.ADD_FAILURES,
              nodeid: data.nodeid,
              failures: new Map(
                Object.entries(data.failures).map(([key, value]) => [
                  key,
                  Failure.fromJson(value),
                ]),
              ),
            })
            break
          }

          case DashboardEventType.SET_FAILURES: {
            dispatch({
              type: DashboardEventType.SET_FAILURES,
              nodeid: data.nodeid,
              failures: new Map(
                Object.entries(data.failures).map(([key, value]) => [
                  key,
                  Failure.fromJson(value),
                ]),
              ),
            })
            break
          }

          case DashboardEventType.TEST_LOAD_FINISHED: {
            dispatch({
              type: DashboardEventType.TEST_LOAD_FINISHED,
              nodeids: data.nodeids,
            })
            break
          }

          case DashboardEventType.SET_FATAL_FAILURE: {
            dispatch({
              type: DashboardEventType.SET_FATAL_FAILURE,
              nodeid: data.nodeid,
              fatal_failure: data.fatal_failure,
            })
            break
          }

          default:
            throw new Error(`Unknown event type: ${data.type}`)
        }
      }

      // when hypofuzz is running in this tab, we get the same messages from it
      // directly, rather than over a websocket.
      if (USE_PYODIDE) {
        return getBackend().connect(nodeid, onMessage)
      }

      const url = new URL(
        `ws${window.location.protocol === "https:" ? "s" : ""}://${window.location.host}/ws`,
      )
      if (nodeid) {
        url.searchParams.set("nodeid", nodeid)
      }

      let ws: WebSocket
      let reconnectTimer: number | undefined
      let disconnectedNotification: number | null = null

      const connect = () => {
        ws = new WebSocket(url)
        ws.onmessage = event => onMessage(event.data)
        ws.onopen = () => {
          if (disconnectedNotification !== null) {
            dismissNotification(disconnectedNotification)
            disconnectedNotification = null
            // the server is about to send everything again
            dispatch({ type: "reset" })
          }
        }
        ws.onclose = event => {
          if (event.code === CLOSE_NOT_FOUND) {
            setTestNotFound(true)
            return
          }
          // keep showing what we have until we reconnect
          disconnectedNotification ??= addNotification(
            "Disconnected from the dashboard server. Reconnecting...",
            null,
          )
          reconnectTimer = window.setTimeout(connect, RECONNECT_DELAY)
        }
        setSocket(ws)
      }
      connect()

      return () => {
        clearTimeout(reconnectTimer)
        ws.onclose = null
        ws.close()
        for (const id of [disconnectedNotification, statusNotification.current]) {
          if (id !== null) {
            dismissNotification(id)
          }
        }
        statusNotification.current = null
      }
      // a single DataProvider is created for the entire lifetime of a tab. We want to re-load
      // the provided data whenever we change the nodeid (e.g. going from overview to a specific
      // test page) or we go from a page which doesn't want data (because it didn't call useData)
      // to one that does.
    },
    // calls tests.clear, but dont want an infinite loop dependency

    [nodeid, loadData, addNotification, dismissNotification, updateNotification],
  )

  return (
    <DataContext.Provider
      value={{ tests, socket, testNotFound, doLoadData, testsLoaded }}
    >
      {children}
    </DataContext.Provider>
  )
}

export function useData(nodeid: string | null = null) {
  const context = useContext(DataContext)
  if (!context) {
    throw new Error("useData must be used within a DataProvider")
  }

  useEffect(() => {
    context.doLoadData(nodeid)
  }, [nodeid, context])

  return context
}
