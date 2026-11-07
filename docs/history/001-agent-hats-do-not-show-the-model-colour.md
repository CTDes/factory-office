---
job: "001-agent-hats-do-not-show-the-model-colour"
kind: "ticket"
issue: 1
title: "Agent hats do not show the model colour"
pr: 2
stage: "done"
risk: "medium"
surfaces: ["ui"]
rounds: 3
created: "2026-11-02T18:51:58+01:00"
updated: "2026-11-03T15:46:57+01:00"
---

# #1 Agent hats do not show the model colour

`001-agent-hats-do-not-show-the-model-colour` · ticket · stage done · risk medium · surfaces ui · 3 rounds · PR #2

## Issue

```text
### Body

## Problem
In the office, an agent's hat should show the model of the job it works on
(haiku / sonnet / opus). It does not, in two cases:

1. The planner's hat is never the model colour: `office.js` takes the hat from
   `job.models[role]`, but job.json only has `builder` and `reviewer` models.
   It falls back to the role colour, so it is blue on a blue shirt.
   Same for a spec's final reviewer.
2. A builder on sonnet: the sonnet hat (#f2b84b) is almost the same colour as
   the builder's shirt (#e08a3c), so it looks wrong.

## Expected
- The hat's model comes from a pure function in `web/model.js`, tested in
  `tests/js/`: `claim.model` when the job's claim has it, else
  `models[role]`; unknown model → a neutral colour that is not any role's
  shirt colour.
- No model colour can be confused with a shirt colour, and the legend matches.
```

## Plan

**DECISION:** ACCEPT · **RISK:** medium · **SURFACES:** ui

### Scope

Fix how the office picks and draws an agent's hat colour.

1. Move the "which model is this agent on" decision out of `office.js` and into a new pure,
   exported function in `src/factory_office/web/model.js` (for example `hatModel(job, role)`):
   - if the job's claim has a non-empty `model` field (`job.claim.model`), return it;
   - else return `job.models[role]` if it is present;
   - else return `null` (unknown).
   `normalizeJob` already keeps `claim` as-is, so `claim.model` travels through untouched
   (unknown fields are accepted, per CLAUDE.md; the event format itself is not changed).
2. Move the hat and shirt palettes the office uses into `model.js` as exported constants (role
   shirt colours for planner, builder, reviewer, boss; model hat colours for haiku, sonnet, opus;
   one neutral "unknown model" colour; the existing idle colour), and expose a pure function that
   maps a job + role to a hat colour (for example `hatColor(job, role)`): known model -> that
   model's colour, unknown/missing model on a job -> the neutral colour, no job -> idle colour.
   `office.js` draws with these instead of its local `ROLE`/`MODEL` tables and the inline lookup
   at the agents loop.
3. Change the model colours so that none can be confused with a shirt colour (sonnet `#f2b84b` vs
   builder `#e08a3c` today). "Confused" is made measurable in C6.
4. Update the legend (`web/index.html` swatches and `web/office.css` `.sw.*` rules) so each model
   swatch uses exactly the new model colour, and the role swatches match the shirt colours. Add
   a legend entry for the neutral "unknown model" hat.

Out of scope: changing event or `job.json` semantics, the store, the server, the Python side.

### Acceptance criteria

- C1: The hat-model function exported by `model.js` returns `claim.model` when the job's claim has
  a `model`, even when `models[role]` holds a different model.
- C2: With no claim, or a claim without `model`, it returns `models[role]` for the given role
  (e.g. `builder` -> `"sonnet"` for `models: { builder: "sonnet" }`).
- C3: It returns `null` (unknown) when neither the claim nor `models[role]` gives a model; a planner
  on a job whose `models` has only `builder` and `reviewer`, with a claim `{ action: "plan",
  model: "opus" }`, gets `"opus"`; a spec in `final-review` with claim `{ action: "final-review",
  model: "sonnet" }` and empty `models` gets `"sonnet"`.
- C4: The hat-colour function returns the model's colour for `haiku`, `sonnet` and `opus`, the
  neutral colour for a job with an unknown or missing model (including an unrecognised string such
  as `"gpt"`), and the idle colour when there is no job. It never returns a role shirt colour.
- C5: The neutral colour is different from every role shirt colour (planner, builder, reviewer,
  boss) and from every model colour.
- C6: Every model colour and the neutral colour are at least 100 apart in RGB Euclidean distance
  from every role shirt colour, and the three model colours are at least 100 apart from each
  other (today sonnet vs builder is about 51, which fails).
- C7: The legend matches the palette: for each of `haiku`, `sonnet`, `opus` (and the neutral
  entry, and `planner`, `builder`, `reviewer`), `index.html` has a `.sw` swatch with that class
  and the `.sw.<name>` background in `office.css` equals the corresponding exported colour
  (case-insensitive hex compare).
- C8: `office.js` no longer reads `job.models[...]` to pick a hat and has no hard-coded model or
  role colour table of its own (a source-level check in `tests/js/` that it does not contain
  `models[a.role]` and uses the `model.js` exports).
- C9: Existing `tests/js/model.test.js` tests and `factory/checks.sh` still pass.

### Seams

- `src/factory_office/web/model.js` public exports (the `OfficeModel` object / CommonJS module):
  new hat-model and hat-colour functions and the exported palette constants. This is the seam
  `docs/architecture.md` names for office logic ("pure functions ... any renderer reads the office
  through these functions only").
- Tests live in `tests/js/model.test.js` (or a new `tests/js/hats.test.js`), run by
  `node --test tests/js/*.test.js` from `factory/checks.sh`. C7 and C8 read
  `src/factory_office/web/index.html`, `office.css` and `office.js` as text with `fs`, the same way
  the existing test reads the fixture.
- `office.js` is only a consumer: replace the `ROLE`/`MODEL` tables and the hat lookup in `draw`.

### Notes

- `job.claim.model` does not appear in `tests/fixtures/events_v1.jsonl` today (all claims there are
  `null`); tests build jobs with `row(...)` as the existing ones do. Do not hand-edit the fixture.
- The `node` model tests are skipped locally when `node` is missing; CI runs them.
- The 100 RGB-distance threshold is this plan's definition of "cannot be confused"; any palette that
  meets C5-C6 is acceptable. Keep colours readable on the 7-px hat against the dark floor.
- The detail panel's "models" row can stay as it is.
- Risk is medium because `model.js` gains public exports that a future Phaser renderer will rely on.

## Round 1

### Build

**STATUS:** READY

#### Evidence

- C1: tests/js/hats.test.js::hatModel: the claim's model wins over models[role] — claim model beats models[role]
- C2: tests/js/hats.test.js::hatModel: falls back to models[role] without a claim model — no claim or no claim model uses models[role]
- C3: tests/js/hats.test.js::hatModel: unknown is null, and claims cover roles missing from models — null when unknown; planner and final-review claim cases
- C4: tests/js/hats.test.js::hatColor: model, neutral and idle colours — model, neutral ("gpt"/missing), idle, never a shirt colour
- C5: tests/js/hats.test.js::palette: neutral differs from every shirt and model colour — neutral is distinct
- C6: tests/js/hats.test.js::palette: hats are at least 100 RGB apart from shirts and from each other — RGB distance >= 100
- C7: tests/js/hats.test.js::legend: swatches match the palette — index.html classes and office.css backgrounds equal exports
- C8: tests/js/hats.test.js::office.js draws hats through model.js — no models[a.role], no local tables, uses M.hatColor
- C9: tests/js/model.test.js::placeFor: claim means an agent is working — existing tests and factory/checks.sh still pass

### Gate

**GATE:** FAIL · **PROTECTED:** none

#### Summary

- checks.sh: OK
- Protected paths modified or deleted: 0
- Evidence problems: 19

## Round 2

### Build

**STATUS:** READY

#### Evidence

- C1: tests/js/hats.test.js::hat_model_claim_model_wins — claim model beats models[role]
- C2: tests/js/hats.test.js::hat_model_falls_back_to_models_role — no claim or no claim model uses models[role]
- C3: tests/js/hats.test.js::hat_model_unknown_is_null_and_claims_cover_missing_roles — null when unknown; planner and final-review claim cases
- C4: tests/js/hats.test.js::hat_color_model_neutral_and_idle — model, neutral, idle colours, never a shirt colour
- C5: tests/js/hats.test.js::palette_neutral_is_distinct — neutral differs from all colours
- C6: tests/js/hats.test.js::palette_hats_100_rgb_apart — RGB distance at least 100
- C7: tests/js/hats.test.js::legend_swatches_match_palette — legend html and css equal exports
- C8: tests/js/hats.test.js::office_js_uses_model_hat_color — office.js has no local tables, uses M.hatColor
- C9: tests/js/model.test.js::loadState counts finished jobs and keeps live ones — existing tests still pass with checks.sh

### Gate

**GATE:** FAIL · **PROTECTED:** none

#### Summary

- checks.sh: OK
- Protected paths modified or deleted: 0
- Evidence problems: 2

## Round 3

### Build

**STATUS:** READY

#### Evidence

- C1: tests/js/hats.test.js::hat_model_claim_model_wins — claim model beats models[role]
- C2: tests/js/hats.test.js::hat_model_falls_back_to_models_role — no claim or no claim model uses models[role]
- C3: tests/js/hats.test.js::hat_model_unknown_is_null_and_claims_cover_missing_roles — null when unknown; planner and final-review claim cases
- C4: tests/js/hats.test.js::hat_color_model_neutral_and_idle — model, neutral, idle colours, never a shirt colour
- C5: tests/js/hats.test.js::palette_neutral_is_distinct — neutral differs from all colours
- C6: tests/js/hats.test.js::palette_hats_100_rgb_apart — RGB distance at least 100
- C7: tests/js/hats.test.js::legend_swatches_match_palette — legend html and css equal exports
- C8: tests/js/hats.test.js::office_js_uses_model_hat_color — office.js has no local tables, uses M.hatColor
- C9: tests/js/hats.test.js::fixture_jobs_keep_working_with_hats — real fixture events still normalize and place, with hats; model.test.js and checks.sh stay green

### Gate

**GATE:** PASS · **PROTECTED:** none

#### Summary

- checks.sh: OK
- Protected paths modified or deleted: 0
- Evidence problems: 0

### Review

**VERDICT:** PASS

#### Standards
No findings. The hat logic lives in `model.js` and is tested in `tests/js/`, which CLAUDE.md requires. `office.js` only draws, with no inline scripts or styles. No smells worth raising.

#### Spec
No findings. Each criterion is met and has a test in `tests/js/hats.test.js`.
- C1-C3: `hatModel` takes `claim.model` first, then `models[role]`, then `null`.
- C4: `hatColor` returns the model colour, the neutral colour for an unknown or missing model, and the idle colour when there is no job.
- C5-C6: I computed the RGB distances by hand.
  - Haiku is about 111 from the builder shirt, the smallest haiku distance.
  - Sonnet is about 130 from the boss shirt.
  - Opus is about 116 from the planner shirt.
  - Neutral is at least 124 from every shirt.
  - Sonnet and opus are about 107 apart, the closest model pair.
  - All are at or above the 100 threshold.
- C7: The legend swatches in `index.html` and `office.css` match the exported palette, and the unknown entry is added.
- C8: `office.js` no longer has local `ROLE` or `MODEL` tables and calls `M.hatColor`.
- C9: The fixture test is present.
- No extra scope. The diff touches only the web files and the new test.

#### Architecture
No findings. `office.js` reads the office only through `model.js`, and `model.js` imports nothing. The `model.js` description in `docs/architecture.md` is general and does not list exports, so it still holds. [non-blocking] Optionally add "hat and shirt palettes" to that description, because the new exports are a seam a future renderer will rely on.

## Timeline

| Time | From | To | Reason |
| --- | --- | --- | --- |
| 2026-11-02T18:51:58+01:00 | (new) | intake | created from #1 |
| 2026-11-02T18:52:04+01:00 | intake | intake | start plan |
| 2026-11-02T18:52:56+01:00 | intake | build | ACCEPT risk=medium surfaces=ui |
| 2026-11-02T18:52:59+01:00 | build | build | start build |
| 2026-11-02T18:54:45+01:00 | build | gate | READY |
| 2026-11-02T18:54:48+01:00 | gate | gate | start gate |
| 2026-11-02T18:55:05+01:00 | gate | build | GATE FAIL round 1 |
| 2026-11-02T18:55:08+01:00 | build | build | start build |
| 2026-11-02T18:55:59+01:00 | build | gate | READY |
| 2026-11-02T18:56:02+01:00 | gate | gate | start gate |
| 2026-11-02T18:56:18+01:00 | gate | build | GATE FAIL round 2 |
| 2026-11-02T18:56:21+01:00 | build | build | start build |
| 2026-11-02T18:57:01+01:00 | build | gate | READY |
| 2026-11-02T18:57:05+01:00 | gate | gate | start gate |
| 2026-11-02T18:57:21+01:00 | gate | review | GATE PASS |
| 2026-11-02T18:57:25+01:00 | review | review | start review |
| 2026-11-02T18:57:54+01:00 | review | ready | PASS always-human=ui |
| 2026-11-03T15:46:57+01:00 | ready | done | PR #2 merged |
