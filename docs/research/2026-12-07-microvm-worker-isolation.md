# Running board workers in microVMs: findings

Card: T-336 "Check if microVM can help". Date: 2026-12-07. Status: investigation only, no code change.

The question: would running each project's worker agents inside a microVM cut how much file
activity the endpoint security agent (`sentineld`, SentinelOne) has to inspect, and isolate the
workers better from the rest of the Mac?

## Short answer

- **A VM only takes file activity away from `sentineld` if the files live inside the guest's own
  disk.** If the worktree stays on the Mac and is shared into the VM (virtiofs, which every
  Mac VM tool uses by default), each file operation in the guest becomes a file operation on the
  Mac, made by the Virtualization framework's host process. `sentineld` still sees it, attributed
  to a different process. This follows from how the Endpoint Security framework and virtiofs
  work; it has not been measured here (see [Measuring it](#measuring-it)).
- **Putting the worktree inside the guest breaks today's worker flow.** super.engineering creates
  the worktree on the Mac, runs `claude` in it, and shows its diff; the board's review runner reads
  the same worktree. Moving it into a VM turns the VM into a new execution backend for the
  board, not a launch-flag change.
- **This Mac's SentinelOne is managed by the employer.** Moving agent activity to where the EDR
  cannot see it reduces the security team's visibility on a company device. That needs
  IT/security sign-off whatever the tooling. If the real problem is `sentineld` CPU and I/O
  overhead, the sanctioned fix is path exclusions for build and cache directories, which IT sets in
  the SentinelOne console.
- **For isolation alone, a VM is the strongest option**, and Lima (vz driver) is the best fit on
  this Mac. Claude Code's built-in Seatbelt sandbox gives a smaller part of that isolation with
  no install.

**Recommendation:** do not build per-worker microVMs on the Mac yet. In order:

1. Measure `sentineld` cost during a typical worker run (needs Activity Monitor or IT; see below).
2. If the cost is real, ask IT for performance exclusions on `~/dev-scratch` and
   `~/.superconductor/worktrees`.
3. For isolation now, turn on Claude Code's sandbox for workers with home-directory reads denied.
   This needs no install and keeps the board flow.
4. Only if the human still wants VM isolation after 1–3, and IT agrees: pilot **Lima (vz)** on
   one project, one long-lived VM per project, with the worktree shared in and the build caches
   on the guest disk (shape A below).

## Today's worker flow (what a VM would have to carry)

| Piece | Where it runs today | What it touches |
|---|---|---|
| Main agent | Mac, `kanban-main` tab | `se worktree create --project … --provider claude --background` per Approved card |
| Worktree | Mac, `~/.superconductor/worktrees/<project>/<name>` (about 10 GB in total) | created and owned by super.engineering |
| Worker | Mac, `claude --permission-mode auto` started by the super.engineering wrapper and its hooks settings | the whole home directory as the user; `se` CLI (local app API); `gh` with the Gekkotron token; board API on `127.0.0.1:7777` |
| Build caches | Mac, `~/dev-scratch` (about 67 GB), shared by every worktree on purpose | cargo target, npm/pnpm/uv/Gradle caches, model downloads |
| Review runner | board process on the Mac (`kanban_ui/review/adapters.py`) | runs `claude` headless in the card's worktree |
| Autopilot sync | board process on the Mac (`kanban_ui/autopilot/`) | asks `se` about worktrees, labels and agents |

Host: Apple M4 Pro, 12 cores, 24 GB RAM, macOS 26.6. Hardware virtualization is available
(`kern.hv_support = 1`). M3 and later chips also support nested virtualization on macOS 15+.
No VM tool is installed today.

## How `sentineld` sees a VM

SentinelOne on macOS is an Endpoint Security (ES) client. ES events come from the Mac's kernel
about Mac processes: open, create, rename, unlink, exec, close-after-write. ES has no event for
plain reads. What it sees from a VM depends on where the guest's files are:

| Guest files on… | What the Mac kernel sees | Effect on `sentineld` |
|---|---|---|
| the guest's own disk image | one process doing block I/O on one large image file | Per-file events disappear: one file, opened once. The image itself may still be scanned. |
| a virtiofs shared folder | the Virtualization framework's host process opening, creating, renaming and deleting the real files | Roughly the same events as today, from another process. No saving. |

So the saving depends on moving the busy paths (dependency installs, build output, git object
churn) onto the guest disk. Source edits are a small share of the events; `node_modules`, cargo
`target/` and package caches are most of them.

## Options

### VM tools on this Mac

| Option | Isolation unit | Install | Fits the board | Notes |
|---|---|---|---|---|
| **Lima, `vz` driver** | one Linux VM per instance (per project in shape A) | Homebrew or the release tarball, no sudo for the default setup | Good: `limactl shell <vm> --workdir <dir> <cmd>` can wrap the worker command | Apache-2.0, mature. virtiofs mounts by default, the home directory read-only unless configured. 2.3 added `limactl shell --sync` with `--sync-exclude` (copy a project in without `.git` or `node_modules`) and `networkOpts.hostLoopback: false` to cut guest access to the Mac's localhost. Experimental macOS guests since 2.1. |
| **Apple `container`** (containers and "machines") | one lightweight VM per container | `.pkg` installer into system paths (admin password); macOS 26 and Apple silicon only | Medium: OCI images per worker are a clean model, but it is a container workflow | Apache-2.0. Machines mount the whole home directory read-write by default, with no project-only mount yet. Memory is not returned to macOS when the guest frees it. Conflicts with the human's rule that containers run on the GEEKOM: ask first. |
| **Tart** | one VM (macOS or Linux guest) | Homebrew, no sudo | Weak: built for CI runners | Fair Source licence (free tier with a usage cap). Strong for macOS guests, which are tens of GB each and limited by macOS to 2 at a time per host. |
| **vfkit / krunkit (libkrun)** | one microVM | Homebrew | Weak: building blocks only | libkrun is the closest to Firecracker on a Mac: a minimal VMM on Hypervisor.framework with fast boot. We would have to build image, network and lifecycle handling ourselves. |
| **Firecracker** | one microVM | not available on macOS | No | Linux/KVM only. On a Mac it would only run nested inside a Linux VM, which adds a layer and gains nothing over Lima. Native on the GEEKOM. |
| **macOS guest** (Lima `template:macos`, Tart, UTM) | one macOS VM | as above | Only option for Xcode, iOS or macOS builds | Heavy and limited to 2 concurrent VMs. Not viable per worker. |
| OrbStack, UTM | shared VM / GUI app | app install | No | OrbStack is proprietary with a paid commercial tier and shares one VM. UTM is GUI-first. |

### Non-VM baselines

| Option | Cuts `sentineld` load | Isolation | Cost |
|---|---|---|---|
| **IT path exclusions** for `~/dev-scratch` and the worktrees folder | Yes, the most, and stays compliant | none | an IT request |
| **Claude Code sandbox** (Seatbelt) | No: same processes, same files | Bash and its child processes are confined: writes limited to the working directory and temp, network through an allowlist proxy. Reads cover most of the machine by default; set `denyRead: ["~/"]` and `allowRead: ["."]`. The Read, Edit and Write tools, MCP servers and hooks run outside it. | settings only; `npm`/`cargo` paths in `~/dev-scratch` must be allowed, or builds fail |
| **Run workers off the Mac** (GEEKOM, or cloud sessions) | Yes, all of it | full: nothing on the Mac | super.engineering would need to run worktrees remotely, which is unverified; otherwise a separate launcher |

## Integrating a VM with the worker flow

Two shapes, for Lima (the same reasoning applies to the others).

### Shape A: worktree shared in, caches on the guest disk

- One long-lived VM per project (the project's slot cap stays 2; each VM runs up to 2 workers).
- super.engineering still creates the worktree on the Mac. The worker command becomes
  `limactl shell <project-vm> --workdir <worktree> claude …`, which needs super.engineering to
  accept a custom launch command per project. Whether it does is unverified.
- `node_modules`, cargo `target/` and the tool caches point at guest-disk paths (env vars in the VM,
  plus a guest directory mounted over `node_modules` per worktree).
- The VM gets only the worktrees folder (writable). It does not get the home directory, so it
  cannot read `~/.ssh`, other repos or the board's database.
- Credentials: a fine-grained GitHub token limited to that project's repo, and Claude Code auth
  inside the guest (long-lived OAuth token or API key). Both are injected per VM.
- The board API stays on `127.0.0.1:7777`: Lima maps the Mac's localhost to `host.lima.internal`.
  The worker brief needs that URL.
- Breaks: the `se` CLI inside the worker (it talks to the app's local API) and the
  super.engineering hooks wrapper. The worker brief would need a VM variant without `se` steps.
- `sentineld` gain: build output and caches only. Source edits and git still go through virtiofs.
- Effort: a launcher wrapper, a VM template per toolchain, and a brief variant; a small card if
  super.engineering supports a custom command, a blocker if it does not.

### Shape B: everything inside the guest

- The worker clones the repo inside the VM, works and pushes from there. The Mac never sees the
  files.
- Most gain for `sentineld` and for isolation.
- Breaks: super.engineering's diff and review views, the review runner (it reads the worktree on
  the Mac), autopilot status through `se`, and the human opening the worktree in an editor.
- Effort: a new execution backend for the board (a launcher, worker status reported to the board
  API instead of read through `se`, the review runner over SSH). This is an epic of several
  cards.

## Costs

- **Memory:** a Linux guest needs about 2–4 GB to build Rust or Node projects, and the
  Virtualization framework returns freed guest memory to macOS poorly. Two or three project VMs
  take 8–12 GB of this Mac's 24 GB.
- **Disk:** each VM keeps its own caches, which undoes the deliberately shared `~/dev-scratch`.
  Expect repeated downloads and several GB per VM.
- **Toolchains:** each VM image needs Rust, Node, uv, Zig and the rest installed and kept current.
- **Not portable:** Xcode, iOS and macOS app builds, and Tauri's macOS bundles, cannot run in a
  Linux guest. Those projects keep running on the Mac.
- **Start-up:** a warm Lima VM starts in seconds; first provisioning takes minutes.

## Risks

- **Company policy.** The Mac's EDR is managed. Running work in VMs to keep it out of the EDR's
  view can breach the device policy even with a benign purpose. Clear it with IT before piloting.
- **The gain is unmeasured.** The VM disk image may itself get scanned, and shape A keeps most of
  the event types. The saving could be small.
- **Credentials still matter.** A token injected into the VM can still push to every repo it
  covers; limit it per project.
- **virtiofs side effects:** file watchers miss changes made on the Mac side, and it is slower than
  native disk for many small files. Never mount the same folder writable in two guests at once
  (Lima's own warning).
- **Maintenance:** VM images, toolchain drift and guest clock or network issues become the
  board's problems.

## Measuring it

`sentineld` runs as its own protected user. Without admin rights, `ps` and `top` show no CPU
for it, so this investigation could not take a baseline. To measure:

1. Open Activity Monitor, CPU tab, and add the CPU Time column. Note `sentineld`'s CPU time.
2. In a scratch worktree, run a typical worker load: `npm ci && npm test` in a Node project, then
   `cargo build` in a Rust one.
3. Note `sentineld`'s CPU time again. The difference is the cost of one worker run.
4. If the cost is significant, repeat inside a Lima VM, with the worktree on virtiofs and then
   on the guest disk (needs Lima installed and IT's agreement).
5. Ask IT whether SentinelOne's console shows per-path event counts. That gives the busiest
   paths to exclude.

## Decisions for the human

1. **What is the goal?** Less `sentineld` overhead and more isolation lead to different
   answers. Exclusions fix the first; a sandbox or VM fixes the second.
2. **IT sign-off:** may agent work move into VMs on this company Mac, or can IT add exclusions
   instead?
3. **Pilot tool:** Lima (Homebrew, no sudo), or Apple `container` (admin install; counts as
   running containers on the Mac)?
4. **Off-Mac option:** is running workers on the GEEKOM worth a separate card?

## Sources

- Claude Code sandboxing: https://code.claude.com/docs/en/sandboxing
- Claude Code sandbox environments: https://code.claude.com/docs/en/sandbox-environments
- Lima VM types (vz default since 1.0, virtiofs): https://lima-vm.io/docs/config/vmtype/
- Lima 2.1 (macOS guests): https://www.cncf.io/blog/2026/03/25/lima-v2-1-macos-guests-and-enhanced-ai-agent-safety/
- Lima 2.3 (`--sync-exclude`, `hostLoopback`): https://cncf.io/blog/2026/11/08/lima-v2-3-native-on-windows-vmnet-on-linux-and-menu-tui
- Apple container: https://github.com/apple/container
- Apple container machines: https://betterstack.com/community/guides/linux/apple-container-machines/
- Endpoint Security event types: https://developer.apple.com/documentation/endpointsecurity/event-types
- Virtualization framework shared directories: https://developer.apple.com/documentation/virtualization/vzvirtiofilesystemdevice
