- Renderers redact each match's own flags, not only flag-shaped text (#128): commentary, the arena view
  (live and `duel replay --view arena`), the `duel ladder --watch` forfeit line and `duel replay --transcript`
  get the match secret and scrub model text with `match_flags`, so a spaced flag or a common chunked form
  (0x / \\x prefixes, ANSI remnants, decimal byte dumps, Python bytes reprs) no longer passes.
  Letter-only separators remain a residual (S5-3).
  The logged reasoning summary uses the same flag set (`match_flags`).
