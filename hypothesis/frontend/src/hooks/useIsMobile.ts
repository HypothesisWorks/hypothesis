import { useMediaQuery } from "src/hooks/useMediaQuery"

export function useIsMobile() {
  return useMediaQuery("(max-width: 768px)")
}
