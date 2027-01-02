import { faArrowLeftLong, faArrowRightLong } from "@fortawesome/free-solid-svg-icons"
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome"
import { useMediaQuery } from "src/hooks/useMediaQuery"
import { getPageItems } from "src/utils/pagination"

interface PaginationProps {
  currentPage: number
  pageCount: number
  onPageChange: (page: number) => void
}

export function Pagination({ currentPage, pageCount, onPageChange }: PaginationProps) {
  console.assert(pageCount > 1)

  // seven items can overflow a phone in portrait, but fit on larger mobile screens
  const isNarrow = useMediaQuery("(max-width: 480px)")
  const pageItems = getPageItems(currentPage, pageCount, isNarrow ? 5 : 7)

  function handlePageClick(page: number | string) {
    if (typeof page === "number" && currentPage !== page) {
      onPageChange(page)
    }
  }

  function handlePrevious() {
    if (currentPage > 0) {
      onPageChange(currentPage - 1)
    }
  }

  function handleNext() {
    if (currentPage < pageCount - 1) {
      onPageChange(currentPage + 1)
    }
  }

  return (
    <div className="pagination">
      <div
        className={`pagination__nav pagination__nav--left ${
          currentPage === 0 ? "pagination__nav--disabled" : ""
        }`}
        onClick={handlePrevious}
      >
        <FontAwesomeIcon icon={faArrowLeftLong} />
      </div>

      {pageItems.map((page, index) => {
        if (page === "ellipsis") {
          return (
            <div key={`ellipsis-${index}`} className=" pagination__ellipsis">
              ...
            </div>
          )
        }

        const isCurrentPage = page === currentPage

        return (
          <div
            key={page}
            className={`pagination__number ${
              isCurrentPage ? "pagination__number--current" : ""
            }`}
            onClick={() => handlePageClick(page)}
          >
            {page + 1}
          </div>
        )
      })}

      <div
        className={`pagination__nav pagination__nav--right ${
          currentPage === pageCount - 1 ? "pagination__nav--disabled" : ""
        }`}
        onClick={handleNext}
      >
        <FontAwesomeIcon icon={faArrowRightLong} />
      </div>
    </div>
  )
}
