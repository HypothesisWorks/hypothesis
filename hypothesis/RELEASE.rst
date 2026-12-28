RELEASE_TYPE: patch

This patch improves the HypoFuzz dashboard:

- You can now select a region of the coverage graph to zoom in on both axes, using the
  new box-select button or by holding shift while dragging. As before, double click
  to reset.
- Scrolling to zoom the coverage graph is now centered on the cursor, and axis labels are
  no longer rounded to the nearest thousand.
- We show fewer page numbers at once on small screens, so that they always fit within
  the page.
