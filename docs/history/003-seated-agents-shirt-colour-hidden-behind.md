---
job: "003-seated-agents-shirt-colour-hidden-behind"
kind: "ticket"
issue: 3
title: "Seated agents: shirt colour hidden behind the desk"
pr: 4
stage: "done"
risk: "medium"
surfaces: ["ui"]
rounds: 1
created: "2026-11-03T15:52:14+01:00"
updated: "2026-11-03T16:02:50+01:00"
---

# #3 Seated agents: shirt colour hidden behind the desk

`003-seated-agents-shirt-colour-hidden-behind` · ticket · stage done · risk medium · surfaces ui · 1 round · PR #4

## Issue

```text
### Body

## Problem

When an agent sits at its desk, its shirt colour (the role colour) is hidden.
Only the hat and the face show above the desk, so you can't tell a planner from a
builder or a reviewer while they work.

Cause, in `src/factory_office/web/office.js`: a seated agent is drawn with `y0 = seat.y - 11`
(seats at y 48, so the sprite starts at y 37). The shirt rows start at row 5 of `BODY`,
which is y 42: exactly the desk top (`desk(ctx, x, 42, w)`). The desk is drawn after
the agents, so it covers the whole shirt.

## What I want

Seated agents a little taller (or placed a little higher), just enough for the shirt colour
to show above the desk: about 2 px of shirt. Not much more; they should still look like
they're sitting behind the desk.

## Acceptance

- At every desk seat (planner, both builders, reviewer), at least 2 rows of shirt pixels
  are visible above the desk top, including during the working "bob" frame.
- Agents walking around (coffee, corridors) keep looking the same as now, or very close.
- Hats keep their model colour (issue #1); nothing else in the room moves.
- The seat/sprite geometry this depends on is testable without a canvas (e.g. exported
  from `model.js` or a small pure helper), with a node test that checks the rule above
  for every seat.

## Out of scope

Boss desk, new sprites, Phaser/Tiled.
```

## Plan

**DECISION:** ACCEPT · **RISK:** medium · **SURFACES:** ui

### Scope

Make the role (shirt) colour of an agent seated at a desk visible above the desk top, about 2 px,
including during the working "bob" frame, without changing walking agents or anything else in
the room.

Today, in `src/factory_office/web/office.js`, the sprite top is `fy - 11 + bob`. For seats at
`y = 48` that puts it at 37 (38 when bobbing). The shirt starts at row 5 of `BODY` (y 42/43), and
the desk top is drawn at y 42 after the agents, so it covers the whole shirt. For at least 2 shirt
rows to show above y 42 when `bob = 1`, the seated sprite has to sit about 3 px higher (sprite top
at most 34 with bob 0). The builder chooses how: a seated-only vertical offset, moving the four
desk seats up, or something similar.

The issue requires the geometry the rule depends on to be testable without a canvas. Move it
(or expose it) as pure data and helpers in `src/factory_office/web/model.js`, the office logic
layer under CLAUDE.md: the four desk seats (planner, b0, b1, reviewer), the desk-top y each seat
sits behind, the character sprite rows (`BODY` + `LEGS`) or at least which rows are shirt, and a
pure function that gives the sprite's top y for an agent position, a seated/walking flag and the
bob. `office.js` must read this geometry from `OfficeModel` and must not keep a second copy, so
the test checks what is actually drawn.

In scope: seated sprite placement for the planner, both builder seats and the reviewer, and
keeping `office.js` behaviour that depends on seat position consistent with the change (`atSeat`,
`sendHome`'s corridor threshold `a.y < 41`, the click hit box in `pick`).

Out of scope: the boss desk and boss sprite, new sprites or palette changes, Phaser/Tiled, and
moving desks, monitors, props, folders or corridors.

### Acceptance criteria

- C1: For every desk seat (planner, b0, b1, reviewer) and for bob 0 and bob 1, computing from the
  geometry exported by `model.js` (sprite top for the seated agent plus the sprite's shirt rows),
  at least 2 shirt rows lie strictly above that seat's desk-top y.
- C2: For every desk seat and for bob 0 and bob 1, at most 3 shirt rows lie above the desk top,
  and no leg or shoe row does, so the agent still looks seated behind the desk.
- C3: For a walking (not seated) agent at any position, the exported sprite-top helper returns
  `round(y) - 11 + bob` as today, and the exported sprite rows match the current `BODY` and both
  `LEGS` frames, so walking agents look the same.
- C4: The exported desk geometry keeps the room where it is: seat x positions 37, 82, 124 and 219,
  and desk top y 42 for those four desks. The boss seat is unchanged at (300, 62).
- C5: `office.js` takes seat and sprite geometry from `OfficeModel`. Its source no longer defines
  its own `BODY`, `LEGS` or desk-seat table, and it still colours hats with `M.hatColor`. This is
  checked by a source test in the style of `office_js_uses_model_hat_color`.

### Seams

- `src/factory_office/web/model.js`: new exports for the seat/desk/sprite geometry and the pure
  sprite-top helper, added to the module's return object next to the existing palette exports.
  This is the public seam the tests use.
- `src/factory_office/web/office.js`: `drawChar`, `SEATS`, the `desk(...)` calls for the four
  worker desks, `atSeat`/`sendHome`/`pick` switch to the exported geometry. It still only draws.
- Tests: a new `tests/js/seats.test.js` (run by `node --test tests/js/*.test.js` in
  `factory/checks.sh`) for C1 to C5, using `require("../../src/factory_office/web/model.js")` and
  reading `office.js` source for C5, like `tests/js/hats.test.js` does.

### Notes

- Name tests `seats_<behaviour>` in snake_case, like the existing hat tests.
- If the seats themselves move up (for example y 48 to 45), check `sendHome` (`a.y < 41` decides
  whether to route via the corridor at y 36) and the coffee path. Agents must still walk through
  the corridor and end up exactly on the seat, and `atSeat` has to keep working.
- The planner's paper prop (`R(ctx, 30, 38, 5, 4, ...)`) and the reviewer's stamp are drawn after
  agents and sit next to their sprites. Raising a sprite by a few px may make a prop overlap one
  sprite column, which is acceptable. The monitors (x 54 and 96) do not overlap any seat column.
- Hat colour logic (issue #1) is untouched. The existing `tests/js/hats.test.js` already covers it.
- Seat `y` is in `docs/architecture.md`'s spirit of "office logic in model.js". No ADR is affected.

## Round 1

### Build

**STATUS:** READY

#### Evidence

- C1: tests/js/seats.test.js::seats_shirt_shows_at_least_two_rows_above_desk — every desk seat, bob 0/1, has >= 2 shirt rows above desk top
- C2: tests/js/seats.test.js::seats_at_most_three_shirt_rows_and_no_legs_above_desk — <= 3 shirt rows and no leg rows above desk
- C3: tests/js/seats.test.js::seats_walking_sprite_top_and_rows_unchanged — walking top is round(y)-11+bob; BODY/LEGS unchanged
- C4: tests/js/seats.test.js::seats_room_geometry_unchanged — seat x, desk top 42, boss seat unchanged
- C5: tests/js/seats.test.js::seats_office_js_uses_model_geometry — office.js has no own BODY/LEGS/SEATS and uses M.hatColor

### Gate

**GATE:** PASS · **PROTECTED:** none

#### Summary

- checks.sh: OK
- Protected paths modified or deleted: 0
- Evidence problems: 0

### Review

**VERDICT:** PASS

#### Standards
No findings. Office logic is in model.js, the renderer only draws, and the tests are named `seats_<behaviour>` in snake_case. The line of `const SEATS`/`DESK_TOP` in model.js is long, but lint does not cover it and it is non-blocking. `spriteTop` takes an unused `x` parameter. [non-blocking]

#### Spec
- C1: Met. With the seated top at 34+bob, the shirt rows above y 42 are 3 for bob 0 and 2 for bob 1.
- C2: Met. At most 3 shirt rows are above the desk and no leg row is (legs start at y 43 or later).
- C3: Met. `spriteTop` for a walking agent returns `round(y) - 11 + bob`, and the BODY and LEGS rows are identical.
- C4: Met. Seat x values are 37, 82, 124 and 219, desk top is 42, and the boss is still at (300, 62).
- C5: Met. office.js no longer defines BODY, LEGS or SEATS, it reads them from `M`, and it still uses `M.hatColor`. The source test covers this.
- Extra scope: none. The seat y values stay at 48, so `atSeat` and `sendHome` (`a.y < 41`) are unaffected. The `pick` hit box was adjusted for seated agents as the plan asked.

#### Architecture
No findings. Geometry now lives in model.js, which is the office logic layer. The dependency direction is unchanged. This adds exports to the front-end module only, not to a documented public interface.

## Timeline

| Time | From | To | Reason |
| --- | --- | --- | --- |
| 2026-11-03T15:52:14+01:00 | (new) | intake | created from #3 |
| 2026-11-03T15:52:22+01:00 | intake | intake | start plan |
| 2026-11-03T15:53:24+01:00 | intake | build | ACCEPT risk=medium surfaces=ui |
| 2026-11-03T15:53:29+01:00 | build | build | start build |
| 2026-11-03T15:54:59+01:00 | build | gate | READY |
| 2026-11-03T15:55:05+01:00 | gate | gate | start gate |
| 2026-11-03T15:55:28+01:00 | gate | review | GATE PASS |
| 2026-11-03T15:55:31+01:00 | review | review | start review |
| 2026-11-03T15:55:59+01:00 | review | ready | PASS always-human=ui |
| 2026-11-03T16:02:50+01:00 | ready | done | PR #4 merged |
