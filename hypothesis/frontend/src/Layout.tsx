import {
  faBars,
  faBook,
  faBookOpen,
  faBox,
  faCode,
  faCodeCompare,
  faExternalLink,
  faPause,
  faPlay,
  faRightLeft,
  faUser,
} from "@fortawesome/free-solid-svg-icons"
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome"
import { useEffect, useRef, useState } from "react"
import { Link, Outlet, useLocation, useNavigationType } from "react-router-dom"
import { getBackend, USE_PYODIDE, useBackendStatus } from "src/browser/backend"
import { hostHref, hostWindow } from "src/browser/host"
import { describeSource } from "src/browser/source"

function SidebarLink({
  to,
  icon,
  children,
  isActive,
}: {
  to: string
  icon: React.ReactNode
  children: React.ReactNode
  isActive: (pathname: string) => boolean
}) {
  const location = useLocation()
  return (
    <Link to={to} className={`sidebar__link__text`}>
      <div
        className={`sidebar__link ${isActive(location.pathname) ? "sidebar__link--active" : ""}`}
      >
        <span className="sidebar__link__icon">{icon}</span>
        {children}
      </div>
    </Link>
  )
}

// Controls for when hypofuzz is running in this tab, rather than on a server.
function BrowserControls() {
  const status = useBackendStatus()
  return (
    <>
      <div className="sidebar__separator"></div>
      <div className="sidebar__project">
        Fuzzing {status.source && describeSource(status.source)} in this tab, with{" "}
        {status.workers} worker{status.workers === 1 ? "" : "s"}
        {status.workerError && ` (a worker stopped: ${status.workerError})`}
      </div>
      <div
        className="sidebar__link sidebar__link--button"
        onClick={() => getBackend().setPaused(!status.paused)}
      >
        <span className="sidebar__link__icon">
          <FontAwesomeIcon icon={status.paused ? faPlay : faPause} />
        </span>
        {status.paused ? "Resume fuzzing" : "Pause fuzzing"}
      </div>
      <a href={hostHref()} target="_top" className="sidebar__link__text">
        <div className="sidebar__link">
          <span className="sidebar__link__icon">
            <FontAwesomeIcon icon={faRightLeft} />
          </span>
          Change project
        </div>
      </a>
    </>
  )
}

export function Layout() {
  const location = useLocation()
  const navigationType = useNavigationType()
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const sidebarRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    function listener(event: MouseEvent) {
      if (sidebarOpen && sidebarRef.current?.contains(event.target as Node) === false) {
        setSidebarOpen(false)
      }
    }

    document.addEventListener("mousedown", listener)
    return () => {
      document.removeEventListener("mousedown", listener)
    }
  }, [sidebarOpen])

  useEffect(() => {
    // close sidebar whenever route changes
    setSidebarOpen(false)
  }, [location])

  useEffect(() => {
    // start at the top of each new page, but let the browser handle back and forward
    if (navigationType !== "POP") {
      window.scrollTo(0, 0)
    }
  }, [location.pathname])

  useEffect(() => {
    // If we're in a frame, show our route in the url of the page around us,
    // so that a link to that page comes back here.
    const host = hostWindow()
    if (host !== window) {
      const { pathname, search } = host.location
      host.history.replaceState(null, "", pathname + search + window.location.hash)
    }
  }, [location])

  return (
    <div className="layout">
      {!sidebarOpen && (
        <div className="toggle-sidebar" onClick={() => setSidebarOpen(true)}>
          <FontAwesomeIcon icon={faBars} size="lg" />
        </div>
      )}
      {/* dim everything when sidebar is open
         TODO this dims the sidebar itself as well I think, probably don't want
         to do that*/}
      {sidebarOpen && <div className="opacity-overlay" />}
      <div ref={sidebarRef} className={`sidebar ${sidebarOpen ? "sidebar--open" : ""}`}>
        <Link to="/" className="sidebar__title">
          HypoFuzz
        </Link>
        <nav className="sidebar__nav">
          <SidebarLink
            to="/"
            isActive={pathname => pathname === "/" || pathname.startsWith("/tests/")}
            icon={<FontAwesomeIcon icon={faCode} />}
          >
            Tests
          </SidebarLink>
          <SidebarLink
            icon={<FontAwesomeIcon icon={faCodeCompare} />}
            to="/patches"
            isActive={pathname => pathname === "/patches"}
          >
            Patches
          </SidebarLink>
          <SidebarLink
            icon={<FontAwesomeIcon icon={faBox} />}
            to="/collected"
            isActive={pathname => pathname === "/collected"}
          >
            Collection
          </SidebarLink>
          <SidebarLink
            icon={<FontAwesomeIcon icon={faUser} />}
            to="/workers"
            isActive={pathname => pathname === "/workers"}
          >
            Workers
          </SidebarLink>

          <div className="sidebar__separator"></div>
          <a
            href="https://hypothesis.readthedocs.io/en/latest/hypofuzz/index.html"
            // not inside the frame, if we're in one
            target="_top"
            className="sidebar__link__text"
          >
            <div className={`sidebar__link`}>
              <span className="sidebar__link__icon">
                <FontAwesomeIcon icon={faBookOpen} />
              </span>
              Docs
            </div>
          </a>
          {USE_PYODIDE && <BrowserControls />}
          {import.meta.env.VITE_USE_DASHBOARD_STATE === "1" && (
            <>
              <div className="sidebar__separator"></div>
              <a
                href="https://hypothesis.readthedocs.io/en/latest/hypofuzz/quickstart.html"
                className="sidebar__link__text"
              >
                <div className={`sidebar__link sidebar__link--cta`}>
                  <span className="sidebar__link__icon">
                    <FontAwesomeIcon icon={faExternalLink} />
                  </span>
                  Start using HypoFuzz
                </div>
              </a>
            </>
          )}
        </nav>
      </div>
      <div className="content">
        <Outlet />
      </div>
    </div>
  )
}
