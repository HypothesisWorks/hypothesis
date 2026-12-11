// The page whose url names the project to fuzz. That's usually our own, but
// we might be in a frame on a page which passes its url on to us, like the
// demo on the Hypothesis website.
export function hostWindow(): Window {
  try {
    if (window.top !== null && window.top.location.origin === window.location.origin) {
      return window.top
    }
  } catch {
    // a page from elsewhere, which we can't read or navigate
  }
  return window
}

// A link to the host page with these url parameters, to use with target="_top".
export function hostHref(search: string = ""): string {
  return hostWindow().location.pathname + search
}
