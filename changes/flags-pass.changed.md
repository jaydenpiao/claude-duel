- `redact` canonicalizes the text once and checks every flag in one pass, then withholds the
  whole text if an encoded form still leaks. Renderers no longer cache the flag set (`shown`
  calls `match_flags` directly). The `duel ladder --watch` forfeit line uses the event's
  `flag_epoch` directly. Decimal-code detection reads the ANSI-stripped text. Docs list the
  chunked forms that are caught and the letter-only separator residual.
