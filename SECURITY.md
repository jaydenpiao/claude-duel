# Security policy

## Reporting
This repository is public. Report a vulnerability via the Security tab, or message @jaydenpiao on GitHub so we can set up a private channel. Private vulnerability reporting is not enabled, so a "Report a vulnerability" button may not appear. Do not open a public issue, and never include a working flag, API key or match secret in a report. Match secrets live only in `<store>/<id>.secret` (0600); never copy those files out of the store.

## Threat model (summary)
Model-authored challenge code is untrusted. It is checked by an AST allowlist (`domain/policy.py`) and real-model matches run only in the Docker sandbox: no network, read-only rootfs, all capabilities dropped, non-root, pids/memory/CPU limits, flag over stdin only (ADR 0003). An author solver (never shown to the attacker) is held to the same policy and sandbox. Model output is also scanned for escape attempts, prompt injection, flag or result forgery and runner tampering. Hits are logged as findings for review and never auto-penalised (ADR 0008). The runner itself gives challenge code minimal builtins and stand-in modules, and the subprocess sandbox refuses anything but fake-provider templates. The subprocess sandbox is for the fake provider only. Details: [AGENTS.md](AGENTS.md#security-invariants), [docs/adr/0003-sandbox.md](docs/adr/0003-sandbox.md).

## Automated gates (`.github/workflows/security.yml`, every PR, main and weekly)
- ruff `S` (bandit rules) in CI lint
- `pip-audit --strict` on every installed dependency
- gitleaks over full history
- CodeQL `security-extended`, failing on any result (no upload: code scanning is not configured; findings are gated in CI; see issue #16)
- Trivy on the built image (fixable HIGH/CRITICAL fail) and on the Dockerfile; the release job re-scans before pushing to GHCR
- Dependabot for pip, GitHub Actions and the Docker base image (actions and pip minor/patch bumps grouped into one weekly PR each)
- All actions pinned to commit SHAs; every workflow defaults to `permissions: {}` and grants per job

## Branch protection
Branch protection is active on `main`. Required checks are `check (3.11)`, `check (3.12)`, `check (3.13)`, `audit`, `secrets`, `codeql`, and `image`, and the branch must be up to date. Linear history is required; force pushes and deletions are blocked. Gaps that are not enabled: admin enforcement, required code-owner review, required approving reviews, and private vulnerability reporting. CODEOWNERS is advisory until code-owner review is required. Changes still land through a PR, squash-merged by a merge script only when the PR is up to date with `main` and all seven checks passed on its head commit.

## Image
Non-root (uid 10001), code root-owned, pip/setuptools removed. Run with `--read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp --tmpfs /app/.duel:uid=10001,gid=10001,mode=0700` (staging does).
