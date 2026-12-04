/** Decorative farm graphics. All aria-hidden: they carry no information. */

/** Rolling field rows with sprouts, used as a section divider. */
export function FieldBand() {
  return (
    <svg viewBox="0 0 1200 90" preserveAspectRatio="none" aria-hidden="true" focusable="false" className="mt-14 block h-16 w-full md:h-20">
      <path d="M0 40 Q150 10 300 38 T600 34 T900 40 T1200 28 V90 H0Z" fill="#b9dca0" />
      <path d="M0 58 Q180 32 360 56 T720 52 T1080 58 T1200 50 V90 H0Z" fill="#8fc46c" />
      <path d="M0 76 Q200 56 400 74 T800 72 T1200 70 V90 H0Z" fill="#5aa84a" />
      {Array.from({ length: 24 }, (_, i) => (
        <g key={i} transform={`translate(${30 + i * 50} ${72 + (i % 3) * 4})`} fill="#2f7a31">
          <path d="M0 14 q-7 -6 -8 -14 q8 2 8 14z" /><path d="M0 14 q7 -6 8 -14 q-8 2 -8 14z" />
        </g>
      ))}
    </svg>
  )
}

/** Soft wheat/leaf pattern for dark hero backgrounds. */
export function HeroPattern() {
  return (
    <svg aria-hidden="true" focusable="false" className="pointer-events-none absolute inset-0 h-full w-full opacity-[.07]">
      <defs>
        <pattern id="leaf" width="64" height="64" patternUnits="userSpaceOnUse">
          <path d="M32 54 V26 M32 34 q-12 -2 -14 -14 q12 0 14 14z M32 28 q12 -2 14 -14 q-12 0 -14 14z" stroke="#fff" strokeWidth="2" fill="none" strokeLinecap="round" />
        </pattern>
      </defs>
      <rect width="100%" height="100%" fill="url(#leaf)" />
    </svg>
  )
}
