import { useEffect, useState } from "react"

export function useMediaQuery(query: string) {
  const [matches, setMatches] = useState(false)

  useEffect(() => {
    function checkIfMatches() {
      setMatches(window.matchMedia(query).matches)
    }
    checkIfMatches()
    window.addEventListener("resize", checkIfMatches)
    return () => window.removeEventListener("resize", checkIfMatches)
  }, [query])

  return matches
}
