// keep this threshold in sync with docs/hypofuzz/features.rst
export function StabilityPill({ stability }: { stability: number | null }) {
  if (stability === null || stability === 1) {
    return null
  }

  const veryUnstable = stability < 0.85
  return (
    <a
      href="https://hypothesis.readthedocs.io/en/latest/hypofuzz/features.html#coverage-stability"
      target="_blank"
      title="Replaying an input sometimes gives different coverage, which makes fuzzing less efficient. Click to learn more."
      className={`pill ${veryUnstable ? "pill__warning" : "pill__neutral"}`}
      style={{ color: "inherit", textDecoration: "none", whiteSpace: "nowrap" }}
    >
      {veryUnstable ? "Very unstable" : "Unstable"}
    </a>
  )
}
