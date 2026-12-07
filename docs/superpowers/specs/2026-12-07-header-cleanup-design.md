# Header cleanup — design (T-324)

Status: approved by the user in conversation, 2026-12-07.

## Intent

The board's top bar carries 11 controls; most are used rarely or never.
Keep only what is used daily, and make the agent count read cleanly.

## Decisions (the user's)

| Control | Now | After |
| --- | --- | --- |
| Card density `≡` | button, `d` key, compact style | removed entirely (stored pref ignored) |
| Theme style `◇` (profile) | button, `p` key | picker in Settings; `p` key stays |
| Refresh `↻` | button, `r` key | button removed (live updates); `r` key stays as an offline fallback |
| Snapshot | button | button in Settings |
| Claude CLI `C` | always shown | shown only when signed out or missing, as a red `C!`; click starts login |
| Light/dark `◐` | button, `t` key | unchanged |
| Agents `🤖 4` | emoji + count | activity light + text (below) |

Result: `● [agents] ⚙ ⏸ ◐ [+ Task]`, plus `C!` only when the Claude CLI is unusable.

## Agents button (option A)

A pill with a dot and a word, no emoji:

- `● 4 running`: blue dot (the working-card light's colour), slow pulse.
- `○ idle`: grey dot, still, when nothing runs.
- `● 1 needs you`: amber, as today, when a worker waits on the human (takes precedence).
- `prefers-reduced-motion`: no pulse.

## Approaches considered

- One `⋯` overflow menu for everything occasional: rejected once density and
  refresh went away; two items (Snapshot, theme style) don't justify a menu,
  and Settings already exists.
- Everything into Settings, including light/dark: rejected, light/dark is a
  quick toggle.
- Agents as a monochrome line icon + number (option B): rejected by the user
  in favour of A; it adds a symbol to decode and doesn't change at a glance.

## Left to the builder

- Settings layout for the two new rows ("Appearance": theme style select;
  "Board": Snapshot button), applied immediately, not on Save.
- README / USECASES lines that mention the density toggle are updated.
