- Re-pinned the sandbox and app image `DEFAULT_IMAGE` (`python:3.12-slim`) to
  `5b5fe80` (S17-4 runtime). A fresh Trivy scan of the raw base drops fixable HIGH
  issues from 8 to 7 (zlib CVE-2026-85091 is gone). OpenSSL is still 3.5.9 (short of
  `3.5.10-1~deb13u1`) and libzstd is still unpatched, so the Dockerfile upgrade step
  stays. This is not a switch to Docker Hardened Images or Chainguard.
