- The flag guard and `redact` also catch octal byte escapes, `\u00XX` escapes, 8-bit binary
  bytes, decimal integers above 255 as zero-padded hex words, OSC separators, and `0x` chunks
  with digit-bearing filler (S26-1). `_bytes_repr_hex` ignores SyntaxWarning from invalid
  escapes in model text (S26-2). Letter-only separators remain a residual (S5-3).
