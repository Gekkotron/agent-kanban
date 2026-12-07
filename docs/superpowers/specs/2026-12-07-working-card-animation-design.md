# Working-card animation (T-316) — design

## Intent

Make it obvious at a glance which cards have work running on them right now.
The card asked for "an infinite progress bar or horizontal bar, propose the best
design". After seeing four animated mockups, the user picked a light that traces
the card's border, at the "D1" size.

## What animates

A card animates **only while work is running on it**. The column it sits in does
not matter (user's choice). The card is "working" when any of these is true:

- a board job is running (`t.running` is non-empty: the `▶ agent` / `🔍 review` chip),
- a kanban worker is running (`t.worker.started` is set: the `⏱` chip),
- a Claude session reports `working` (`t.agent.state === "working"`) **and** the
  report is not stale (`!agentStale(t.agent)`).

An In progress card with nothing running stays still. A Testing card with a
review running does animate.

**Stale (user's choice, option S2).** When a session last reported `working`
but the report is stale (older than `STALE_MS`, 5 minutes), and no job or worker
is running, the card shows a **still, full amber ring** (`#d97706`, about 70%
opacity, 2px) instead of the moving light. It means "this said it was working,
but we've lost track: check on it". A running job or worker wins over a stale
report: that card shows the moving light.

## Look (D1)

- A 2px ring on the card's edge, with a comet of light travelling clockwise
  around it: transparent for most of the loop, fading in to `#A9C6FA` and then
  to the In progress blue `#2F6FE0`.
- One lap takes 2.6s, at linear speed, forever.
- No glow, no change to the card's size or layout.

## Approaches

1. **Overlay ring (chosen).** `.card.is-working::before` is an absolutely
   positioned layer over the card's border box. It is masked to a 2px ring
   (`mask` + `mask-composite: exclude`, plus `-webkit-mask-composite: xor`) and
   painted with a `conic-gradient` whose start angle animates through a
   registered `@property` angle. The ring is transparent except for the light,
   so theme backgrounds and the red HIGH/CRIT stripe stay untouched. One rule
   covers every theme.
2. **Replace the card border** with layered `padding-box` / `border-box`
   backgrounds (the mockup's trick). Rejected: it repaints the card background,
   so every theme needs its own override, and it hides the priority stripe while
   the card runs.
3. **SVG outline injected per card.** Rejected: extra markup on every live
   re-render, and no gain over CSS.

## Constraints and decisions

- **Live re-renders.** `render()` rebuilds every card on each board reload, which
  would snap the light back to its start several times a minute. *My call:* set
  a negative `animation-delay` from `Date.now() % 2600` when building the card,
  so every working card stays on one shared clock and the light never jumps.
- **Clipped corners.** Cyberpunk and Horizon cut card corners with `clip-path`,
  so the light briefly disappears at the cut corner. The user accepted this.
- **Reduced motion.** Under `prefers-reduced-motion: reduce`, nothing moves.
  *My call:* show a still 2px ring in the In progress blue at about 60% opacity,
  so the "working" signal is still there. The stale amber ring is already
  still, so it doesn't change.
- **No pseudo-element conflicts.** `.card` uses no `::before` / `::after` today.
  The ring sets `pointer-events: none`, so clicks and drag-and-drop work as
  before.
- **Existing chips stay.** The `▶ agent` chip keeps its pulse. The ring adds to
  it and replaces nothing.

## Non-goals

- No progress percentage, ETA or step count. This is an "it's alive" signal only.
- No new server data. Everything comes from fields the card already has.

## Left to the builder

- Exact keyframe and variable names, and whether the colours go through CSS
  variables so themes can override them later.
- Tests: the "working" check as a small pure function with unit tests, if the
  repo's JS test setup allows it. Otherwise a headless-Chrome check that a
  running card gets `.is-working` and an idle one doesn't.
