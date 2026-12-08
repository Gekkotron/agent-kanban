# Kanbot bootstrap (T-325) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Create the public `Gekkotron/Kanbot` repo with a tested Rust scaffold and its
public docs. Then register it in super.engineering and put phases 2 to 9 of the
rewrite on a new `kanbot` board project as cards.

**Architecture:** This plan covers phase 1 only. Phases 2 to 9 are separate subsystems,
and each card's worker writes its own plan from the design. The scaffold fixes the
binary's command-line contract and the repo's conventions, but builds no feature.

**Tech Stack:** Rust 1.99 stable (edition 2024), clap 4 (derive), assert_cmd +
predicates for CLI tests, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-08-rust-rewrite-design.md` (approved by the
human 2026-12-08), with appendices A and B in the same folder.

## Global Constraints

- Repo `Gekkotron/Kanbot`, **public**, MIT. Product name "Kanbot"; crate and binary
  `kanbot` (lowercase, as cargo requires).
- LICENSE copyright lines, in this order: `Copyright (c) 2026 agent-kanban contributors`
  and `Copyright (c) 2026 Gekkotron`.
- Authorship Gekkotron everywhere:
  - `Cargo.toml` `authors = ["Gekkotron <60887050+Gekkotron@users.noreply.github.com>"]`
  - commits with `git -c user.name=Gekkotron -c user.email=60887050+Gekkotron@users.noreply.github.com`
  - commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`
- Nothing in the new repo names the fork's upstream owner, contains a home path
  (`/Users/...`), or contains the human's real name. Before every push, run
  `git grep -nE "/Users/|nerkoman|BSPB|julien|huguel"`; it must print nothing.
- GitHub writes use `GH_TOKEN=$(gh auth token --user Gekkotron)`.
- Never merge a PR, never force-push. The scaffold goes through a PR. The only
  commit on `main` not made through a PR is GitHub's own initial commit.
- No Docker. Cargo artifacts stay in the shared `$CARGO_TARGET_DIR`; add no
  per-repo cargo config.

## Review Focus

1. **Private data in public docs.** `docs/BEHAVIOR.md` is derived from appendices that
   name personal paths, the human's tools and identity. Expected: none of them
   survives. Owned by Task 3 (grep step).
2. **Identity hardcoded in the public repo.** The appendices quote `Gekkotron` defaults
   for `KANBAN_GH_USER`/`KANBAN_GIT_*`. The spec makes them env with no public
   default. Expected: BEHAVIOR.md says "no default". Owned by Task 3.
3. **A subcommand missing from the CLI contract.** Later phases fill the subcommands
   in; a missing one means a later card renames things. Expected: `--help` lists all
   seven. Owned by Task 2 test `help_lists_every_subcommand`.
4. **A stub that looks like success.** A not-yet-built subcommand must not exit 0, or
   a script could think it worked. Expected: exit code 2 and a "not built yet"
   message. Owned by Task 2 test `unbuilt_subcommand_fails_loudly`.
5. **Cards started out of order.** The autopilot does not honour blockers. Expected:
   cards are created in Backlog and say which phase must merge first. Owned by
   Task 4.

---

### Task 1: Create the repo and the local checkout

**Files:** none in this repo.

- [ ] **Step 1: Create the repo with GitHub's MIT license and README**

Run: `GH_TOKEN=$(gh auth token --user Gekkotron) gh repo create Gekkotron/Kanbot --public --license mit --add-readme --description "One-binary kanban board for AI coding agents: REST, MCP, autopilot and review & merge."`
Expected: prints `https://github.com/Gekkotron/Kanbot`.

- [ ] **Step 2: Clone it next to the other projects**

Run: `GH_TOKEN=$(gh auth token --user Gekkotron) gh repo clone Gekkotron/Kanbot ~/superconductor/projects/Kanbot`
Expected: `git -C ~/superconductor/projects/Kanbot log --oneline` shows one commit.

- [ ] **Step 3: Check it is not a fork**

Run: `GH_TOKEN=$(gh auth token --user Gekkotron) gh repo view Gekkotron/Kanbot --json isFork,visibility,licenseInfo`
Expected: `isFork:false`, `visibility:PUBLIC`, license MIT.

### Task 2: Scaffold with the CLI contract, CI and conventions (branch `chore/scaffold`)

**Files** (all in the Kanbot checkout):
- Create: `Cargo.toml`, `src/main.rs`, `src/cli.rs`, `tests/cli.rs`
- Create: `.github/workflows/ci.yml`, `.gitignore`, `CONTRIBUTING.md`, `CLAUDE.md`
- Modify: `LICENSE`, `README.md`

**Interfaces:**
- Produces: `cli::Cli` (clap derive) with `command: Command`. Each later phase
  replaces one arm's body with its real entry point. Variants:
  - `Serve`
  - `Mcp`
  - `Review { card: String, mode: ReviewMode }`
  - `Connect { dir: Option<PathBuf>, project: Option<String>, all: bool, user_config: bool, apply: bool }`
  - `Doctor`
  - `Vacuum`
  - `Service { action: ServiceAction }`
- `ReviewMode` is `Button | Auto` (lowercase values `button`/`auto`).
  `ServiceAction` is `Install { env: Vec<String> } | Uninstall | Status`, with
  `--env KEY=VALUE` repeatable.
- `fn run(cli: Cli) -> std::process::ExitCode` in `src/main.rs`. Every arm still
  unbuilt prints `kanbot <name>: not built yet` to stderr and returns `ExitCode::from(2)`.

- [ ] **Step 1: Write the failing CLI tests in `tests/cli.rs`**

```rust
#[test] fn version_prints_name_and_version() {
    Command::cargo_bin("kanbot").unwrap().arg("--version").assert()
        .success().stdout(predicate::str::starts_with("kanbot 0.1.0"));
}
#[test] fn help_lists_every_subcommand() {
    let out = Command::cargo_bin("kanbot").unwrap().arg("--help").assert().success();
    for sub in ["serve", "mcp", "review", "connect", "doctor", "vacuum", "service"] {
        out.stdout(predicate::str::contains(sub));   // re-run per sub if needed
    }
}
#[test] fn unbuilt_subcommand_fails_loudly() {
    Command::cargo_bin("kanbot").unwrap().arg("doctor").assert()
        .code(2).stderr(predicate::str::contains("kanbot doctor: not built yet"));
}
#[test] fn review_rejects_unknown_mode() {
    Command::cargo_bin("kanbot").unwrap().args(["review", "T-001", "later"]).assert()
        .failure().stderr(predicate::str::contains("button"));
}
```

- [ ] **Step 2: Run it**

Run: `cargo test --test cli`
Expected: fails to build (no `Cargo.toml`/binary yet).

- [ ] **Step 3: Write `Cargo.toml`, `src/cli.rs` and `src/main.rs`**

`Cargo.toml`:
- `name = "kanbot"`, `version = "0.1.0"`, `edition = "2024"`, `rust-version = "1.85"`,
  `license = "MIT"`
- `authors` as in Global Constraints
- `description` as in Task 1
- `repository = "https://github.com/Gekkotron/Kanbot"`
- `[dependencies] clap = { version = "4", features = ["derive"] }`
- `[dev-dependencies] assert_cmd = "2"`, `predicates = "3"`

- [ ] **Step 4: Run the tests**

Run: `cargo test && cargo fmt --check && cargo clippy --all-targets -- -D warnings`
Expected: 4 tests pass, no fmt diff, no clippy warning.

- [ ] **Step 5: Write CI, LICENSE, README, CONTRIBUTING, CLAUDE.md and .gitignore**

- `ci.yml`:
  - triggers: `push` to main and `pull_request`
  - matrix: `ubuntu-latest`, `macos-latest`
  - steps: `actions/checkout@v4`, `dtolnay/rust-toolchain@stable` with
    `components: rustfmt, clippy`, `Swatinem/rust-cache@v2`
  - checks: `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`,
    `cargo test`
- `LICENSE`: GitHub's MIT text with the two copyright lines from Global Constraints.
- `README.md`: what Kanbot is (local-first kanban board that AI coding agents drive
  over REST and MCP, starts workers, reviews and merges their PRs), status
  "under construction, see docs/ARCHITECTURE.md", license line.
- `CONTRIBUTING.md` and `CLAUDE.md`, the same rules:
  - the three checks above
  - TDD
  - no source file over about 400 lines
  - every external command goes through `ext/`
  - no home paths or personal names in commits
  - CLAUDE.md adds the board's worker etiquette: PRs only, never merge
- `.gitignore`: `/target`, `.mcp.json`, `.DS_Store`. `.mcp.json` holds local
  paths if a board connect writes one.

- [ ] **Step 6: Grep for private data, commit, push, open the PR**

Run the Global Constraints grep (empty output), then:
```bash
git switch -c chore/scaffold && git add -A
git -c user.name=Gekkotron -c user.email=60887050+Gekkotron@users.noreply.github.com commit -m "chore: scaffold the kanbot binary, CI and conventions ..."
GH_TOKEN=$(gh auth token --user Gekkotron) git push -u origin chore/scaffold
GH_TOKEN=$(gh auth token --user Gekkotron) gh pr create --repo Gekkotron/Kanbot --base main ...
```
Expected: PR URL; `gh pr checks --watch` green on both OSes.

### Task 3: Public docs `docs/ARCHITECTURE.md` and `docs/BEHAVIOR.md` (same branch, own commit)

**Files:** Create `docs/ARCHITECTURE.md`, `docs/BEHAVIOR.md` in the Kanbot checkout.

**Interfaces:**
- Produces: the two documents every phase card points at. ARCHITECTURE.md section
  headings, which the cards cite:
  - Goals
  - Layout
  - Data and configuration
  - Schema v14
  - Dispatcher
  - Sync, cleanup, review
  - Live updates
  - MCP
  - Browser
  - Testing
  - Delivery
- BEHAVIOR.md keeps appendix A's and B's numbering.

- [ ] **Step 1: Write ARCHITECTURE.md** from the spec's Intent, Goals, Non-goals,
  What is cut, What stays, Design, Testing and Delivery. Leave out:
  - the anti-goal about fork traces and every mention of the fork
  - the human's machine measurements (keep the targets as plain numbers)
  - "Calls made by the worker", "How the work is organized" and the human-specific
    switch-over steps
- [ ] **Step 2: Write BEHAVIOR.md** from appendices A and B. Rules:
  - Keep every command line, constant, JSON shape and message text.
  - Replace Python module paths (`kanban_ui/...`) with the feature name.
  - State `KANBAN_GH_USER`, `KANBAN_GIT_NAME` and `KANBAN_GIT_EMAIL` as having no
    default.
  - Drop the sections for cut features (rules engine details, webhooks, inbox,
    LLM tick).
  - Title it "Compatibility contract: existing databases and clients".
- [ ] **Step 3: Check**

Run: `git grep -nE "/Users/|nerkoman|BSPB|julien|huguel|Gekkotron" docs/`
Expected: no output. The worker identity lives only in the human's service env.

- [ ] **Step 4: Commit and push to the same PR.**

### Task 4: Register in super.engineering, create the board project and the phase cards

**Files:** none (app state and board writes; actor header `X-Kanban-Actor: claude:T-325`).

- [ ] **Step 1: Add the checkout to the OnGoing workspace**

Run: `se workspace add 1d4ad629-8b82-45d7-af80-9cee8a9363d3 --project ~/superconductor/projects/Kanbot --json`
Expected: once the background add finishes, `se workspace list --json` lists a
primary item with path `.../projects/Kanbot`.

- [ ] **Step 2: Create the board project**

`POST /api/projects` with:
- `id: "kanbot"`, `name: "Kanbot"`
- `path: <abs checkout path>`
- `description`: one line from README
- `goal`: "One Rust binary that replaces agent-kanban: lower memory and CPU, fully
  tested, easy install; drop-in for the existing tasks.db, REST API and MCP tools.
  Follow docs/ARCHITECTURE.md."

Expected: 201. `GET /api/projects` shows it with no autopilot `problem`.

- [ ] **Step 3: Create eight Backlog cards**, one per delivery phase 2 to 9, titled
  `Kanbot phase N: <phase name>`. Each card has:
  - **Description:** what the phase covers (spec "Delivery" item), the
    ARCHITECTURE.md and BEHAVIOR.md sections to read, and
    `Start only after phase <M> is merged.`
  - **Acceptance:**
    - its tests listed in ARCHITECTURE.md "Testing" for that area
    - CI green
    - no file over about 400 lines
  - **Blockers** (informational): 3←2, 4←3, 5←2, 6←2, 7←2, 8←3, 9←4,5,6,7,8.
- [ ] **Step 4: Comment the card list on T-325.**

### Task 5: Close out T-325 in this repo

**Files:** Modify `docs/superpowers/specs/2026-12-08-rust-rewrite-design.md` (name: repo
`Gekkotron/Kanbot`, product "Kanbot", binary `kanbot`).

- [ ] **Step 1: Update the spec's name lines, then commit with this plan.**
- [ ] **Step 2: Open the PR on the fork**

Run: `GH_TOKEN=$(gh auth token --user Gekkotron) gh pr create --repo Gekkotron/agent-kanban --base main ...`
Expected: PR URL. CI there is pytest and docs-only, so green.

- [ ] **Step 3: Link both PRs on T-325, move it `in_progress → testing`** with what
  changed, how it was verified, and the CI results.
