export type PageItem = number | "ellipsis"

function range(start: number, end: number): number[] {
  return Array.from({ length: end - start }, (_, i) => start + i)
}

/**
 * The zero-indexed pages to link to, always including the first, current, and last.
 * If there are more than `maxItems` pages, returns exactly `maxItems` items (which
 * must be odd, and at least 5) so that the width is stable when changing page.
 */
export function getPageItems(
  currentPage: number,
  pageCount: number,
  maxItems: number,
): PageItem[] {
  if (pageCount <= maxItems) {
    return range(0, pageCount)
  }

  const lastPage = pageCount - 1
  // how many pages to show on each side of the current page
  const siblings = (maxItems - 5) / 2
  // how many pages to show in an unbroken run from the first or last page
  const edge = maxItems - 2

  if (currentPage + siblings < edge) {
    return [...range(0, edge), "ellipsis", lastPage]
  }
  if (currentPage - siblings > lastPage - edge) {
    return [0, "ellipsis", ...range(pageCount - edge, pageCount)]
  }
  return [
    0,
    "ellipsis",
    ...range(currentPage - siblings, currentPage + siblings + 1),
    "ellipsis",
    lastPage,
  ]
}
