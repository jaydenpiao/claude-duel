# ADR 0016: model refusal outcome

Status: accepted.

## Context
Anthropic's Messages API can decline to answer with HTTP 200 and `stop_reason` `"refusal"`
(safety classifiers; see [Handling stop reasons](https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons)).
OpenAI's equivalents are a chat `finish_reason` of `"content_filter"`, a non-empty
`message.refusal` (or a `refusal` content part), and on the Responses API a refusal
output part or `incomplete_details.reason == "content_filter"`.

The adapters only treated a token-cap stop as special (`truncated`). A refusal then
looked like a weak or malformed answer: format retries or extra attack tries could
spend more tokens, and an author's challenge could print the engine's refusal
sentinel and end an opponent's attack after one try.

## Decision
A vendor refusal is a typed outcome (`Completion.refused`, `call_charged.refused`,
`AttackAttempt.refused`). Control flow never compares run output to an engine
sentinel; challenge stdout that would equal one is rewritten before it is stored.

- Providers set `Completion.refused`. Every call is still charged (the vendor billed it).
- `call_charged.refused` and `AttackAttempt.refused` are written only when true, the
  same omit-if-absent rule PR 282 used for `round_scored.heat_bound`, so older logs
  stay byte-identical and keep their hash chain. Readers treat a missing field as
  false. Schema version stays 2.
- There is no second paid call in the same try (unlike a truncated reply). The
  refusal body is not parsed as an answer and is not stored.
- Build: the challenge is forfeited immediately (`forfeit_reason` is the stable
  `REFUSED` string; the author pays `invalid_penalty`). Format retries are skipped.
  Since #352 the engine also sets the typed `Challenge.refused` flag (omitted from
  `challenge_built` when false); readers fall back to the `REFUSED` forfeit reason,
  which only the engine writes, for older logs.
- Attack: a refusal is one spent try (`AttackAttempt.refused`). The attack continues
  with the remaining tries. A valid challenge that was not captured still pays its
  defense award.
- Allocate (ledger): even-split fallback, same as an invalid or truncated allocation.
- Difficulty gate: a refused probe is inconclusive, not held and not solved. The
  challenge stays valid and is not marked `probe_solved`.
- Truncation uses the same pattern: `AttackAttempt.truncated` is set only by the engine
  for a twice-truncated attack reply, never from output text (a challenge could print
  the sentinel). Duplicate play scores it like a refusal and counts it per agent on the
  board; it no longer voids the board (truncation rates differ by vendor).
- Replay, the match card, the arena, and the public event projection label a refusal
  when the field is present; matches with none look as they did before.

## Consequences
A model that declines a build is penalized like any other forfeit. A model that
declines an attack spends that try and may still capture on a later one; if it
never captures, the defense award still pays. Old logs replay and rescore
unchanged. Real-model spend is unchanged until a match is actually run; this ADR
adds no vendor calls.

Addendum (S17-3, S18-5): OpenAI's account-level `cyber_policy` block is not a model refusal, but a first block on
an attack call is scored like one in every mode (not only the ladder): the try is spent at $0 (no output, no stake
or clock debit) and never forfeits. A vendor's second block, or a block on any non-attack call, stops the match at
once. In the ladder, `play_ladder` resets the per-vendor counter at the start of each step and a stop pauses the
ladder (`ladder_paused`); the step's decided boards are kept and the next run resumes it. Outside a ladder
(duplicate, series, tournament) the counter lives on the process's `CostBudget`, so the 2nd block from one vendor
anywhere in that process stops the current match.

Addendum (descriptive by-role split): a fully refused or policy-blocked offense is no result for both roles in
`roles()` — the author is not credited a hold or a counted challenge, and the attacker is not credited a miss.
Official board scores still pay the defense award when the attacker never captures. show-1: Opus held 0/10 counted
challenges and captured 1/8, Sol held 7/8 counted challenges and captured 10/10 (was 9/10 when refused offenses still counted as holds).
