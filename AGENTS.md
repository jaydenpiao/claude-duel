# AGENTS.md

Start here. Agent-vs-agent staged CTF arena: two LLM agents each author Python challenges that hide a flag, the arena checks each is solvable, then each attacks the other's. CLI only (`duel`), no server.

## Architecture (hexagonal, ADR 0001)
- `src/claude_duel/domain/`: pure models, state machine, scoring, flag derivation, static policy. No I/O. See [domain/AGENTS.md](src/claude_duel/domain/AGENTS.md).
- `src/claude_duel/ports.py`: Protocols `LLMProvider`, `Sandbox`, `MatchStore`, `ReplaySource`, `MatchLock`, `SpendLedger`, `ReplyStore`, `EventLog`, `Metrics`, `ResultsStore`, `PublicSource`, `Uploader`, plus `KeyedObserver` (an `EventObserver` that `session.play` hands the match secret before the first event, so it can redact the match's own flags).
- `src/claude_duel/adapters/`: `providers/` (fake, openai, anthropic, retry), `sandbox/` (subprocess, docker), `store/` (file store, hash-chained event log, spend ledger, Postgres results DB), `metrics/` (jsonl). See [adapters/AGENTS.md](src/claude_duel/adapters/AGENTS.md).
- `src/claude_duel/app/`: `engine.py` (runs stages), `agents.py` (prompts + parsing), `budget.py` (cost caps, model allowlist), `replay.py`, `session.py`, `observers.py`, `bench.py` (benchmark slice harness, fake agents only), `series.py` (best-of-N series), `duplicate.py` (no-fluke duplicate boards), `ladder.py` (no-fluke ladder runner, $0 worst/typical dry run, per-call hard stop, verify, two-run compare), `repro.py` ($0 two-run agreement simulation under the real stop rule), `ladder_config.py` (ladder plan TOML + flag overrides, validator, model cutoffs), `harness.py` ($0 no-fluke harness: scripted bots through the real engine and sandbox), `tournament.py` (round robin and Swiss), `driver.py` (shared series/tournament helpers), `allowance.py` (per-agent wallets), `estimate.py` (offline worst-case cost), `latency.py` (measured per-model latency; ladder timeouts sized for the slowest model), `calibration.py` (measured per-model token use for the calibrated cost basis), `framings.py` (system-prompt framing text), `experiment.py` (stakes experiment, audited run-cap override), `ghost_verify.py` (sandbox re-run of logged ghost runs), `sync.py` + `export.py` (results DB and static public export, ADR 0012), `backup.py` (finished-match replay files to a private GCS bucket, flag-scanned), `container.py` (**composition root, the only place adapters are chosen**). See [app/AGENTS.md](src/claude_duel/app/AGENTS.md).
- `presentation/ladder.py`: `projection_lines`/`projection_view` (dry-run table: worst, typical and calibrated $ per step, totals, basis, refusals), `comparison_lines`/`comparison_view` (`duel ladder-compare`), `LadderTicker` (`duel ladder --watch` progress lines: names, outcomes, dollars; never payloads or flags; a forfeit reason is scrubbed with that challenge's flags) and `ladder_lines`/`ladder_view` (steps, spend, verified) for `duel ladder`.
- `presentation/duplicate.py`: `duplicate_view` (JSON) and `duplicate_lines` (board table, W-L-T, margin and its sign-flip p, sign-test p, bootstrap CI, SPRT, spend vs cap, result, attack and build refusals and policy blocks per agent, the descriptive like-for-like record, and a by-role split (author held/counted, attacker captured; a fully refused or policy-blocked offense is "no result" for both roles); shown only when a board had a refusal or block) for `duel duplicate`.
- `presentation/commentary.py`: `Commentary`, the default `duel run`/`resume` output. An `EventObserver` that folds events with `domain/events.apply` and prints header, round banners, plain-sentence lines, scoreboard, redacted snippets (`common.shown`: `flags.scrub` with the match's flags), winner and the `$X of $33 cap` line. Presentation only: never mutates the match. Snapshot: `tests/snapshots/`.
- `presentation/arena.py`: `ArenaView`, the live animated view (rich `Live`, 4 fps): HP-style score meters, a tug-of-war lead bar, per-round sparklines, **a live lane per side** (phase, challenge preview, last actions with tokens/$/seconds, try inputs/results, solvability verdicts, reasoning summary; #222), a spinner on the current action (`attack_started` shows `bob attacking ...'s 'X'... try 2/4` while the attempt is in flight), ✓ capture / 🛡 defense flashes, a 5-line ticker, the spend line and a winner banner. Side labels come from `presentation/common.labels` (#219/#278). `frame(model, width)` is pure and snapshot-tested; it never wraps, so any width renders. Default for `duel run`/`resume` when stdout is a TTY; `--view arena|commentary` forces one, `--pace S` slows it for demos. Both renderers subclass `presentation/common.py:MatchFold` and share its helpers (`board`, `spend`, `result`, `attempt_view`, ...); put new shared text there, never copy it. NO_COLOR is honoured by rich.
- `presentation/card.py`: `duel card ID [--out PATH]` writes a static SVG summary for posting (models, score, rounds, spend, `replay verified` + a 16-hex `log_digest` of the event log). `card_svg` is pure and snapshot-tested; all text goes through `scrub` and is XML-escaped. For a PNG, convert the SVG (e.g. `rsvg-convert` or headless Chrome).
- `config.py` (TOML then `DUEL_*` env; every variable and the allowed models are listed in README), `sandbox_image.py` (`DEFAULT_IMAGE`, the one pinned digest Settings and CI pull; Dockerfile `ARG PYTHON_IMAGE` must match), `observability.py` (logging, metrics), `cli.py` (`--format text|json`, `--view auto|arena|commentary`, `--pace`; text ends with `replay verified ✓`), `cli_nofluke.py` (the duplicate, ladder, ladder-compare and harness commands).

## Match lifecycle (`domain/state_machine.py`)
`pending -> build -> validate -> attack -> score -> (build | complete)`; any non-terminal stage can go to `failed`. `build` increments `round`. `score` goes to `complete` when `round >= rules.rounds`. A match fails with a `deadline` reason once recorded provider time (`usage.elapsed_ms`, summed from `call_charged`) reaches `rules.match_deadline_s` (900s). The total is event-sourced, so resume never resets it. `recover()` reopens a failed match at `failed_stage`; stage work is idempotent (skips ids already in `challenges`/`validations`/`attacks`). State is saved after every unit of work.

## Directory map
```
configs/{dev,staging,prod}.toml   per-env model + budget
docs/requirements.md docs/design.md docs/demo.tape (README GIF) docs/adr/NNNN-*.md
docs/design/                      design specs (see its README)
docs/runs/                        live-run reports and pre-registrations (launch: launch-prereg.md + launch.toml)
src/claude_duel/                  code (see above)
tests/{unit,integration,e2e}/     see tests/AGENTS.md
.github/workflows/{ci,security,staging,release}.yml  (+ dependabot.yml, SECURITY.md)
.agents/skills/                   task skills (mirrored at .cursor/skills)
```

## Setup, run, check
```bash
uv venv && . .venv/bin/activate && uv pip install -e '.[dev]'
duel --config configs/dev.toml run [--match-id ID] [--format json] [--view arena --pace 0.15]   # fake provider by default
duel resume ID ; duel replay ID [--transcript]
ruff check . && ruff format --check . && mypy src && python scripts/check_docs.py && vulture && pylint src tests && pytest
```
Changelog: a PR adds `changes/<branch>.<section>.md` and never edits `CHANGELOG.md` (`changes/README.md`; folded at release by `scripts/changelog.py fold`). `pytest` excludes `live` tests and fails under 90% coverage (branch). `docker`-marked tests run against a real daemon and skip when none is reachable. CI runs Python 3.11, 3.12, 3.13.

## CI (self-hosted runner)

Workflows run on `runs-on: [self-hosted, box]` (job names unchanged), a maintainer-operated runner for this public
repo. Jobs run as an unprivileged user with no API keys. CI sets `DUEL_REQUIRE_DOCKER=1`, so the real-Docker
sandbox tests must run there and never skip; locally they skip when the daemon can't enforce cgroup limits
(`docker_probe`). Every job has a 30-minute timeout, and a new push to a PR cancels that PR's older ci and security
runs (main runs are never cancelled). Fork PR runs need maintainer approval; never approve one (self-hosted runners). Operating notes live outside the repo.

## Environments and release (ADR 0005)
- dev/staging/prod differ only by config: all use `gpt-6-luna`; match cap $0.25/$0.50/$1.00, run cap $0.50/$1.00/$2.00, lifetime $33.
- PR: `ci.yml` + `security.yml` (pip-audit, gitleaks, CodeQL, Trivy image/config). Push to main: those + `staging.yml` (docker build, fake-provider smoke match with read-only rootfs and cap-drop ALL).
- Workflows: actions pinned to commit SHAs (Dependabot bumps them), top-level `permissions: {}` with per-job grants, `persist-credentials: false`. Keep it that way.
- Prod: push tag `vX.Y.Z` -> `release.yml` Trivy-scans, then pushes `ghcr.io/jaydenpiao/claude-duel:<tag>` + `latest` and creates a GitHub release. Only after the user approves. No hosted deploy yet.

## Cost rules
- Default allowlist is low/medium models from `DEFAULT_PRICES` in `app/budget.py`; unknown models are rejected (`check_model_allowed`). Premium models are opt-in via `allow_premium` and never default.
- Caps: per match (persisted in `state.usage`), per run (this process only), lifetime from `.duel/ledger.jsonl` (`$33`; `budget.key_limit_usd`, the key's $50 hard limit, must be >= it; output shows the lifetime cap), re-read under `flock` before every call so concurrent runs share it. Every call is ledgered, including $0 fake calls. Quota and OpenAI `cyber_policy` errors abort, never retry. OpenAI requests send a stable pseudonymous `safety_identifier` (sha256 of a per-install id), not a name or other personal data.
- `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and the three results-DB URLs (`DATABASE_URL`, `MIGRATE_DATABASE_URL`, `EXPORT_DATABASE_URL`; each embeds a password) come from env only, held as `SecretStr`. Never print, log, commit or put them in CI without asking.
- Real-model results and the lessons (one attack cap for all vendors, the run-4 pilot, the Opus 5.5 vs Sol 6.2 showcase, the unrun `ladder-final` at $585.79 calibrated): [docs/runs/2026-11-28-pilots-and-showcase.md](docs/runs/2026-11-28-pilots-and-showcase.md). A fixed-board margin test needs at least 6 boards to reach p <= 0.035; price every real run with `--dry-run` first and give it a spend guard below the owner's cap.

## Security invariants
- Flags are `HMAC(secret, challenge_id)`, derived on demand, passed to the sandbox only over stdin (runner header) and exposed to challenge code as the global `FLAG`; never on argv or in env. Never logged, never in events, never persisted (the match `secret` is, only in its own 0600 `<id>.secret` file; `MatchState.secret` is excluded from every dump and repr, so state files, summaries and exports never carry it).
- Prompts are checked with `assert_no_flag`; sandbox output shown to attackers is `redact()`ed. Both catch the flag and its derived forms (reversed, hex, base64/32, any case, spaced or split, 16-char halves, 0x/\\x prefixes including 0x tokens with digit-bearing filler, ANSI/OSC remnants, decimal byte dumps, decimal words above 255, octal and \\u00XX escapes, 8-bit binary runs, Python bytes reprs). Letter-only separators remain a residual (S5-3). `domain/flags.py:scrub` is the only redactor for anything shown or logged (flags plus `sk-`, `api_key=`, `authorization:` and 32+ hex); never add another. Renderers pass the match's own flags (#128): model text goes through `presentation/common.shown(state, text)` (`scrub` with `match_flags`), and the folded state gets the secret from `MatchFold.use_secret`; without the flags, a spaced or chunked flag would pass. `duel replay --transcript` redacts with the same flags (`cli._transcript`). The card is the one flag-free `scrub`: it holds no model text and never reads the secret.
- Challenge source passes `domain/policy.py` (AST allowlist: pure modules, `sys.stdin`/`sys.stdout`/`sys.exit` only, module names only as `mod.attr`, no submodule access (`re.enum`, `json.codecs`), no `_` names (a bare `_` is fine), no introspection attributes (`gi_*`, `f_*`, `co_*`, `cr_*`, `tb_*`, `mro`), no strings containing `__`, no `format`/`format_map`/`vformat`/`Formatter` (fields built at runtime would getattr dunders), no `class` statements, no star/relative imports, banned builtins, size cap, no flag-shaped literals, accepting input not in the source in an obvious encoding; ADR 0006) before running. An optional author `solver` passes the same policy and runs in the same sandbox. At runtime the runner gives challenge code only `policy.SAFE_BUILTINS`, an `__import__` limited to pure-module stand-ins (no submodules) and a `sys` stand-in with only `stdin`/`stdout`/`exit`. A crash prints only `error: <Type> at line N`, never the message (it could quote FLAG).
- Sandbox limits from `SandboxLimits`: 2s wall, 1s CPU, 128 MB, 4 KB output, 64 pids, 0.5 CPUs. Real-model matches run only in Docker and fail closed without it (ADR 0003); the subprocess sandbox is for the fake provider only and raises `SandboxRefusedError` for any source its `source_allowed` rejects (the container passes `fake.is_template`; only tests pass `tests/helpers.any_source`). Set `DUEL_DOCKER="sudo docker"` if the socket needs sudo; `DUEL_REQUIRE_DOCKER=1` (set in CI) makes the Docker tests fail instead of skip when no daemon that enforces limits is reachable.
- Ledger heat similarity is host-side LCS (`domain/heat.py`), not a sandbox run. Config pins the caps and whole-source compare once; a log from before that pin is recomputed exactly only while it fits the same ceiling, and is `heat legacy-unreplayable` past it. Heat state (memo, work count) lives in a `HeatScorer` the caller owns, never in module globals. A whole-source pair is an exact bit-parallel LCS; every source under the parse ceiling keeps its full walk; admission sizes the source cap so every pair a legal round can admit fits the work budget; the multiset ceiling is only a cold-skip filter; a pair past the work budget is `heat over budget` and charged 0. Never charge or show an upper bound as the similarity. Do not run an uncapped walk on model-written source.

## Coding standards
- No duplicated logic; shared helpers live once (e.g. `sandbox/common.py:execute`).
- `mypy --strict`, ruff rules in `pyproject.toml`, line length 120.
- CI quality gates: ruff `C90` (complexity <= 10), `ERA` (no commented-out code), `TD` (every TODO links an issue: `# TODO: ... https://github.com/jaydenpiao/claude-duel/issues/N`); `vulture` (dead code; framework names in `[tool.vulture] ignore_names` only); `pylint` duplicate-code (>= 6 similar lines). Fix the code, never raise a threshold or add `noqa` to pass.
- Dependency injection through constructors; wire only in `app/container.py`. Domain stays pure.
- Every failure path gets a test that triggers it.

## Git style
- By policy, changes to `main` land only by PR, squash or rebase (linear history), with `check (3.11/3.12/3.13)`, `audit`, `secrets`, `codeql` and `image` green on an up-to-date branch. No force pushes or deletion. GitHub enforces this on `main` (see SECURITY.md); admin enforcement and code-owner review are not required. Merge only through the maintainer's merge script.
- Commits: short lowercase imperative, e.g. `add match state machine`. Branches: kebab-case, e.g. `sandbox-limits`. PR title like a commit; body 2-4 short bullets. No emoji.

## Definition of done
All checks green locally and in CI, coverage >= 90%, new behaviour and failure cases tested, every AGENTS.md/README/skill/ADR the change affects updated in the same PR, no secrets or flags in output. Full list: [review-checklist](.agents/skills/review-checklist/SKILL.md).

## Skills
[add-provider](.agents/skills/add-provider/SKILL.md) · [add-challenge-type](.agents/skills/add-challenge-type/SKILL.md) · [run-smoke-match](.agents/skills/run-smoke-match/SKILL.md) · [cut-release](.agents/skills/cut-release/SKILL.md) · [debug-failed-match](.agents/skills/debug-failed-match/SKILL.md) · [review-checklist](.agents/skills/review-checklist/SKILL.md)

## Tracking
- All work is tracked as GitHub issues.
- Bots file GitHub issues with a type label (`bug`, `security`, `feature`, `game-mode`, `tech-debt`, `docs`, `demo`, `research`) plus one `area:*` label, and name themselves as the source. Security items are P0/P1. Link the spec file in the body and search for duplicates first.
- PRs reference their issue with `Closes #N`.
