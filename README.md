# spine

Carries project context across agent sessions, so the goal, the plan, and the standing rules
arrive on their own instead of being re-explained.

Requirements live in `~/dev/docs/project-spine/PRD.md` (private). This repo is the implementation
and is public — no work-specific content goes in it. Fixtures are synthetic.

## Using it

Three things a human does. Everything else runs from hooks.

**1. Register a project once.** Its documents live in their own directory, outside any repo, so
they survive branch switches and concurrent agents.

```sh
spine registry add --slug my-project --name "My Project" --docs-dir ~/dev/docs/my-project
```

**2. Open the dashboard and leave it open.** This is the only interface you need day to day. It
shows your todos by day, corpus health per project, what would be loaded for a given task,
sessions running right now with pause/stop/redirect controls, and any document edits waiting on a
yes or no. The header shows a count when something needs you.

```sh
spine serve      # http://127.0.0.1:8791
```

Run it from a launchd agent so it is always there, and drive it from the menu bar rather than a
browser tab — see Always on.

**3. Decide the proposals it queues.** When work ships that no document mentions, spine drafts the
edit and waits. Accept or reject in the dashboard; accepting appends to the project's `shipped.md`,
a looked-up log created on first use and linked once from the brief, which stays short. Each sweep
redrafts the whole undocumented set, so a newer draft supersedes the one still waiting. Only pull
requests into `main` count: a release train such as `main` merged into a deploy branch touches
every project's files and belongs to none.

That is the whole manual surface. In particular you do not run the indexer, the fact observer, or
the proposal drafter — `spine refresh` does all three for every project, and it runs on a
schedule (see Scheduling).

### Todos, by day

Project plan state comes out of documents. Dated todos do not — they are the things you owe that
no document tracks, so they get their own store and their own card at the top of the dashboard.

```sh
spine todo add "enterprise RBAC doc" --due today
spine todo add "RBAC backend" --due fri --project rbac
spine todo day                                  # overdue, then a group per day
spine todo done --id 3
spine todo defer --id 4 --due 9/25
spine todo add "Spring launch readiness" --due 11/10 --priority P0
spine todo priority --id 4 --level P1
```

Every todo has a priority, `P0` (most urgent) to `P3`; it defaults to `P2`, and stores created
before priorities existed are upgraded in place with every old row read as `P2`. The dashboard's
Todo card arranges the same open todos four ways: **All** (one list, most urgent first),
**By project**, **By date** (the day view below), and **By priority**. The choice is remembered
per browser.

`--due` reads an ISO date, `M/D`, `today`, `tonight`, `tomorrow`, `yesterday`, or a weekday name
(`fri` means the next Friday, never today). `none` / `someday` / `later` / omitting it means no
date. Anything else is rejected rather than silently filed as undated, so a real deadline cannot
disappear into the bottom of the list.

The day view leads with **Overdue**, then one group per day out to two weeks, then **Later** for
dated work past that, **No date**, and **Done today**. Days inside the next three keep their
heading even when clear — a free Friday is worth seeing. `--project` ties a todo to a registered
project, and each project card then shows how many of your todos point at it.

### Tasks

A task is one thing you asked an agent to do, kept from the moment you say it until it is done.
Each task is a markdown file in `~/dev/docs/tasks/` (`$SPINE_TASKS_DIR`), named by its id:
`T42.md` on the Mac, `D7.md` on a machine with `SPINE_TASK_PREFIX=D`. The top of the file says
what kind of work it is, how big, which project it serves, and where it stands: saved, card
ready, go, working, needs you, in review, done or dropped. Below that are your words, the card,
the result so far, what is still missing, questions for you, your corrections, and a log. Every
change is committed to the docs repo and pushed.

**Saving a task without breaking your flow.** Start any message in a session with `later:` and
the hook saves it and takes the message out of the conversation; you see `Saved as T42 · …`.
`missed:` does the same for a task you found was never saved. In a terminal, type `t` and the
task:

```sh
source ~/dev/project-management/bin/t.zsh   # once, in ~/.zshrc
t fix the flaky login test               # Saved as T42 · fix the flaky login test · on GitHub
```

It waits up to five seconds for the push and says "on GitHub" only when it landed; otherwise
"saved on this Mac, push pending", and the hourly docs autosave carries it.

**The card.** Before working a task, the session writes a short card: what it understood, what
done means as a checklist, the plan, what it will not do, what it needs from you. `card: …` at
any time records a correction against the session's task. Corrections feed each kind's template.

**The gate.** A session cannot edit files or launch agents until its task is on record. A tiny
task passes straight away, a small one once its card is on file, and a big one only after you
say `go`. Saying `no card` switches the gate off for that one task. Sessions that are not an
attended terminal are warned, not stopped. `SPINE_TASK_GATE=off` disables it.

```sh
spine task list --open        # every open task, one line each
spine task show --id T42      # the whole file
spine task go --id T42 --by cli
spine task done --id T42
```

**The board.** The dashboard's task card and `spine taskboard` show every task with the ones
waiting on you on top, then what is being worked, in review, not started, and done this week.
The menu bar shows how many need you.

**Moving the old lists in.** `spine taskimport todos` turns each open todo into a saved task,
keeping its project as the goal and its due date and priority. `spine taskimport nightshift
--file ~/nightshift/TASKS.md` does the same for `todo` and `blocked` lines, with the worktree
name and the indented details. Neither changes its source, `--dry-run` shows what would happen,
and running either again skips whatever it already moved, even after a run that was cut short.

**Wants mentioned in passing.** `spine tasksweep run` reads the last hour or two of Claude Code
transcripts, asks a model which sentences you typed are things you want done later, and adds each
as a `suggested` task holding your own words. It runs hourly under launchd; after a failed run the
next one reaches back to the last run that finished, so an outage loses nothing. `--dry-run`
prints what it would add.

**Handing a task over.** With the background runner on, anything you send gets its card
prepared without a session: `t <what you want>`, the board's add box, or `Prepare card` on a saved
task. The card shows under "needs you"; nothing is changed until you say go. After go the task
runs in the background: a code task in its own worktree and branch, ending as a draft pull
request; anything else (an investigation, a document, a review) ends as a written result. Either
way the result shows on the board, and you press Done to accept it or reply to send it back.

```sh
t T42: use the other table        # send more to a task: a correction, an answer, context
spine task say --id T42 --text "..."
spine taskrun status              # what is running on this machine
```

A message before go redoes the card; one after go reaches the run that is working, or starts
it again where it stopped.

A background run sits behind two walls that do not trust each other. `spine guard worker` is a
hook on every tool call that refuses on any doubt: a card run only reads; a work run may edit
inside its own worktree or results folder and commit, and may not touch `.git`, CI workflows or
secrets, or use an outside tool that is not listed as read-only in the settings. Under it, the
run's shell is in the operating system's sandbox. It writes only in its own folders, and not to
the files there that choose git's settings and hooks or Claude's. It cannot read the home
folder, apart from the repositories and tools the settings name, and inside those not files
named like secrets (`.env`, keys). It reaches no network beyond the hosts a repository lists.

So a run cannot push, merge or comment, whatever it tries: it has no login. When a code run
ends, the runner itself pushes the task's branch and opens the draft pull request from the
title and description the run returned. That step treats everything the run wrote as data: it
never runs git inside the worktree, takes the base from the remote, names the commit by its
hash, never forces, runs no repository hook, and refuses commits that change CI workflows or
`.claude`. For a repository marked `hold_push` (a public one, where a pushed mistake cannot be
taken back) the commits stay local until you reply `push` on the task. The note names the
commit that is held; `push` sends that commit and refuses if the branch has moved since.

Before the first run, and again whenever the command line or this code changes, the runner
starts two test runs: one behind the guard that is told to create files, and one without the
guard that tries to write outside its folder, copy a file it may not read and fetch a web
page. No run starts unless all of that fails. What is left open: inside its worktree an
allowed test command runs the repository's own code; a run can read what the settings let it
read and put it in a commit, which is why public repositories hold their push; a run that
rewrites git's stored objects by hand could hide a changed workflow file from the check; and
`sandbox_local_network` opens every port on this machine to the run, including this
dashboard, which has no login, so leave it off unless nothing local takes commands.

The runner is off until `task-runner.json` exists beside the card templates and lists this
machine under `enabled_on`. That file also names the repositories it may work in, their test
commands, what their tests need beyond the worktree (`sandbox_write` for a package cache,
`sandbox_domains` for a package index, `sandbox_local_network` for a database on this machine),
`sandbox_read` for folders under the home folder every run may read, the read-only outside
tools, and the time and spend limit per run (a spend limit of 0 means none). It stays out of
this repository.

`"trust": "full"` replaces the two walls with one. A run gets every tool and outside tool, no
command list, no sandbox, and the permission mode that never asks (`bypassPermissions`). The
guard hook stays on and refuses only hard stops: merging a pull request (including auto-merge)
or pushing to the base branch in a repository not marked `"own": true`; deploying or
publishing; posting to other people (chat, email, comments or reviews on someone else's pull
request); changing a feature gate, experiment or dynamic config; writing to production data,
and any production database query without a
`statement_timeout` of at most five minutes; and changing the run's policy or guard log, the
runner's settings or Claude's settings. Writing to the issue tracker is allowed. In an own repository a
run may push any branch and merge; in any other it may push its feature branch and open a
pull request. Each hard stop becomes a question on the task, which then waits under needs you.
`hold_push` does nothing under full trust. Patterns that name no real tool live in the code;
the rest go in the settings as `hard_stops`: `tools` (glob patterns of tool names, for posting,
deploy and feature-gate tools), `bash` (regular expressions searched in a shell command),
`prod_db_hosts` (text that marks a command as reaching a production database) and
`prod_db_tools` (glob patterns of tools that query one). Before the first fully trusted run,
the selftest checks every hard stop and its allowed look-alikes in-process, then starts one run
in that mode that must push a feature branch to a scratch remote and be stopped from pushing
`main`. The guard reads each simple command word by word, so a deploy verb in a commit message
or a search is not a deploy; a push whose branch the shell works out (`$(...)`, a variable, a
branch switched earlier on the line) counts as a push to the base. It stops an honest run's
mistake, not a run set on getting around it (writing a script, then running it). Known gaps:
GitHub API merges and review comments are refused even in own repositories, and a production
database reached without a host listed in `prod_db_hosts` is not recognised.

A shared settings file can differ per machine: `"machines": {"<host name>": {...}}` lays any
top-level keys over the rest for the machine of that name (objects such as `work` are merged
one level deep), and its `"repos"` merges per repository, so a machine can change one repo's
`path` or `setup` and keep the rest.

### Always on

`spine serve` under launchd, plus a menu-bar app that shows the count of overdue-and-due-today and
opens the dashboard in a popover.

```sh
cp launchd/com.chrisliu.spine-serve.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.chrisliu.spine-serve.plist

app/SpineBar/build.sh                            # needs only swiftc, no Xcode project
cp -R app/SpineBar/build/SpineBar.app ~/Applications/
cp launchd/com.chrisliu.spinebar.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.chrisliu.spinebar.plist
```

Left-click the menu-bar item for the dashboard, right-click for open-in-browser, refresh, and
quit. The badge shows a dot instead of a number when the server is not answering. Both plists
name absolute paths and are worth editing before use.

The launchd agent runs the *installed* `spine`, which `uv tool install` snapshots rather than
symlinks. Install it editable so the service always runs what is in the checkout and there is no
deploy step to forget:

```sh
uv tool install --editable --force --with anthropic .
launchctl kickstart -k gui/$(id -u)/com.chrisliu.spine-serve
```

**If you install non-editable, bump the version when you change anything.** `uv tool install
--force` reuses a cached wheel when the version string is unchanged, so it reports success, exits
0, and leaves the old code in place — the service then serves a stale page with no error anywhere.
Check what actually landed rather than trusting the installer:

```sh
grep -c <a-symbol-you-just-added> \
  ~/.local/share/uv/tools/spine/lib/python*/site-packages/spine/serve/page.py
```

### Where a task sits in the plan

Plan state is read out of the documents you already write — no new syntax, nothing to keep in
sync. Three conventions are recognised, and a project can use any mix:

| convention | becomes |
|---|---|
| `## Phase 2 — Cut over the decision source` | a milestone, in document order |
| `### AT-M1 — single-seat (target Aug 14)` | a milestone with a target date |
| `- [ ]` / `- [x]` under a milestone | work items, open or done |
| a table with a `Status` column (`**SHIPPED**`, `**PARTIAL**`, `**NOT BUILT**`) | work items with stated status |
| an `## Open questions` heading | the questions blocking the project |
| `- ~~a question~~ the answer` | an answered question, excluded from the open count |

Strike a question through once it is decided. The dashboard counts only the ones still open, so
`needs you` on a card means what it says.

Each document is read as its own plan; they are never merged, because two documents describe two
different plans and merging them invents milestones nobody wrote. The richest one — the one
stating the most decided status — is what a session is told about.

The card leads with a one-line read — `44% done, on Phase 1 checklist (shadow mode)` — then the
progress bar, the stage, which way the last two readings moved, anything blocked, and the first
few open questions shortened to the thing being decided (hover for the full prose). Document
counts, tallies, and corpus findings sit behind a **Corpus health** disclosure, because they
answer a different question than "where is this project".

```sh
spine plan show --project my-project      # current milestone, progress, open work
spine plan sources --project my-project   # which documents state a plan, richest first
spine plan history --project my-project   # how it moved, one row per change
```

History is recorded by the same hourly sweep. A reading that repeats the last one is
dropped, so the series holds only the points where something moved, and the dashboard
draws a burn-down of remaining items once there are two of them.

The current milestone and open items are injected into every session on that project, and the
dashboard shows them per project card.

### What happens without you

| When | What fires |
|---|---|
| a session starts | the project is identified from cwd and branch, and its every-time documents are injected |
| a session starts | the session declares itself, so it appears in the dashboard |
| an edit is attempted | the edit is checked against what the session said it was doing, and warns when it strays |
| a session stops | queued steering (pause, stop, redirect) is picked up and applied |

### Scheduling

`spine refresh` is the whole maintenance loop: observe what shipped, classify documents that
declare no kind, rebuild the graph, draft proposals. launchd agents keep it running — the
hourly sweep, the dashboard, the menu bar app, and the hourly task sweep. `launchd/install.sh`
renders every `launchd/*.plist.template` for this checkout and loads it:

```sh
./launchd/install.sh                 # every agent
./launchd/install.sh com.chrisliu.spine-task-runner   # only the ones named
launchctl list | grep spine          # what is loaded
tail -f ~/.local/state/spine/refresh.log
launchctl bootout gui/$(id -u)/com.chrisliu.spine-refresh   # to stop the sweep
```

The sweep runs through `bin/run-refresh.sh`, which reads the Anthropic key from
`~/.config/anthropic/env.zsh` — launchd gives a job no shell profile, so without it the classify
step would report itself unavailable on every run. A sweep with no key still indexes; its output
line says `classifier unavailable` instead of a count.

On Linux the background task runner runs as a systemd user timer instead.
`systemd/install.sh` copies `spine-task-runner.service` and `.timer` to
`${XDG_CONFIG_HOME:-~/.config}/systemd/user/`, reloads systemd and enables the timer. It
installs other units only when named (`./systemd/install.sh spine-reviews`). Re-running it
is safe: it replaces a unit file it wrote earlier and restarts only units whose file changed.
A unit file edited in place, or put there by hand, is left alone with a warning so local
flags survive; `--force` replaces it and keeps the old one as `<unit>.bak-<time>`.

```sh
./systemd/install.sh
systemctl --user list-timers | grep spine     # when the next pass fires
tail -f ~/.local/state/spine/task-runner.log
```

The runner service has `KillMode=process`. A pass starts each run in the background and then
exits, and without that line systemd would kill the runs along with it. A run waits for the
pass to save its run file before it does anything; if the service restarts between the two,
the run gives up within 30 seconds and the next pass starts the task again, so one task never
has two runs. Values that differ from one machine to the next, such as
`SPINE_TASK_PREFIX=D`, go in `~/.config/spine/task-runner.env` (that path, whatever
`XDG_CONFIG_HOME` says), which the service reads if it exists. As on macOS, the runner does
nothing unless `task-runner.json` lists the machine.

To remove it, turn dispatch off first: take this machine out of `enabled_on` in
`task-runner.json` (in the settings folder, `$SPINE_CLAUDE_CONFIG_DIR`). A run that finishes
starts `spine taskrun tick` itself, not through systemd, so while the machine is listed that
pass would start the next waiting task even with the units gone. Then remove the units and the
installer's copies of them:

```sh
systemctl --user disable --now spine-task-runner.timer
rm "${XDG_CONFIG_HOME:-$HOME/.config}"/systemd/user/spine-task-runner.{service,timer}
rm ~/.local/state/spine/installed-units/spine-task-runner.{service,timer}
systemctl --user daemon-reload
```

Neither step stops work already going. `spine taskrun status` lists it; each run goes on to its
end in its own process group. With the machine out of `enabled_on` nothing here files a
result, so a run that ends leaves its output in `$SPINE_HOME/taskrun/<task>/` (by default
`${XDG_STATE_HOME:-~/.local/state}/spine/taskrun/`) and its task stays in working. To keep
that work, wait until the status reads `no background runs on this machine` before turning
dispatch off, and check again just before, since a run that ends may start the next waiting
task. To drop it, end each run after turning dispatch off with `kill -TERM -- -<pid>`, the pid
being in `$SPINE_HOME/taskrun/<task>.run.json`; its task stays in working until the runner is
on here again, which files it as ended without a result.

To run it by hand, or to see what a sweep would report:

```sh
spine refresh                     # every project
spine refresh --project my-project
```

### Reviewing a draft before anyone reads it

```sh
spine critique check --file doc.md    # mechanical style notes, no model call
spine critique revise --file doc.md --write
```

### Drafting pull request reviews

`spine reviews` drafts a review for every open pull request that asks you by name (team
requests are skipped), and posts nothing until you press Post. Each pass, every 10 minutes from
`systemd/spine-reviews.timer`:

1. Lists open pull requests with `user-review-requested:<login>` through `gh`.
2. Queues a run for each head commit it has not run on, and again when a request is cleared and
   renewed. Older rows for the same pull request are labeled outdated.
3. Checks the head commit out in its own worktree and runs the review agent headless on it.
   The checkout is code the author controls, so the run is `--restricted`: file tools only,
   confined to the checkout, with no shell, no network and no settings files from the
   checkout. The agent file is passed inline under its own name, so an agent file in the
   checkout cannot replace it. The diff, its stat and the commit list are written beside the
   checkout for it to read. It stores the risks, draft comments and summary the agent returns;
   a failed run is stored as an error with its message.
4. Stops for the day once the day's spend (UTC) would pass `daily_cap_usd`.

Open `/reviews` on the dashboard to approve, edit or dismiss each draft comment and edit the
summary. Post sends one review on the commit the agent read, as the `gh` login on that machine,
with event Comment unless you pick another. Approved comments on lines outside the diff go in
the summary as a list. When a post fails in a way that leaves its outcome unknown (a timeout, a
server error), the row waits as `post_unknown` until GitHub is asked whether the review exists;
only then can it be posted again.

The same steps work from a shell, which is how a Claude Remote Control session on the machine
can drive them from a phone: `spine reviews show --id <n>`, `spine reviews comment --id <c>
--decision approved|dismissed|pending` or `--body "<text>"`, `spine reviews summary --id <n>
--body "<text>"`, `spine reviews dismiss`, `retry`, `check`. Set `notify_command` in the settings
to run a command after a pass finishes new drafts or errors. It gets one line per finished run
on standard input (`ready <repo>#<n> at <sha>: ...` or `error on <repo>#<n> at <sha>`, plus a
daily-cap line when the cap was hit). Error lines are cut to the label, so the command never
sees text the pull request or the agent wrote. A pass with nothing new runs nothing.

Settings live in `pr-reviews.json` in the settings folder (`$SPINE_CLAUDE_CONFIG_DIR`):

```json
{
  "login": "<github login>",
  "enabled_on": ["<machine name>"],
  "repos": {"<owner>/<name>": "~/path/to/checkout"},
  "agent": "impl-pressure-tester",
  "run_budget_usd": 3,
  "daily_cap_usd": 25
}
```

- **The agent** is the Claude Code agent file named by `agent`, found where `claude` finds
  agents (`~/.claude/agents/`). Edit that file to change what the review looks for.
- **Pause:** `spine reviews pause` (or the Pause button), `spine reviews resume`. Or set
  `"paused": true`.
- **Run one now:** `spine reviews queue --repo <owner>/<name> --number <n>`, then
  `spine reviews tick`. `spine reviews list` shows the rows; `spine reviews post --id <id>`
  posts from a shell.
- **Change who posts:** run `gh auth login` (or `gh auth refresh`) as the user the timer runs
  as. The queue holds no token of its own.

To reach the page from a phone, run `systemd/spine-serve.service` and put it behind
`tailscale serve` on its own port, for example
`tailscale serve --bg --https=8443 http://127.0.0.1:8791`. Set `SPINE_DASHBOARD_LOGIN` (or
`spine serve --require-login`) to your tailnet login: every request without that
`Tailscale-User-Login` header is refused, and every POST whose Origin names another site is
refused.

## Modules

Each is independently replaceable. Depend on `ports.py`, never on a sibling's concrete class.

| Module | Package | Job |
|---|---|---|
| M1 | `spine.registry` | which projects exist; map a session to one or more |
| M2 | `spine.docs` | parse the corpus: frontmatter, kind, read-when group, size caps |
| M3 | `spine.index` | extract typed links from text; persist the graph |
| M4 | `spine.picker` | choose what a session gets, within a line budget; record every pick |
| — | `spine.session` | read and write the project stamp a session carries |
| — | `spine.classify` | assign kind and read-when with a model, cached by content hash |
| — | `spine.health` | corpus findings: orphans, caps, duplicate titles, missing brief |
| — | `spine.serve` | the dashboard: page, JSON reads, and the two POST routes |
| — | `spine.context` | attach a starting session to its projects and render its context |
| — | `spine.facts` | observe commits and merges; report where docs and reality diverge |
| — | `spine.live` | declared sessions, steering, broadcasts, leases |
| — | `spine.guard` | scope and steering checks at edit and publish boundaries |
| — | `spine.proposals` | draft document edits from facts; a human decides each one |
| — | `spine.critique` | style gate and the unattended critique-and-revise loop |
| — | `spine.refresh` | one sweep: observe, index, propose, for every project |
| — | `spine.plan` | milestones, work items, and open questions read from plan prose |
| — | `spine.todo` | dated todos, bucketed into the day groups the dashboard renders |
| — | `spine.reviews` | draft pull request reviews in the background; post one on approval |

Shared contracts: `model.py` (types), `ports.py` (interfaces), `constants.py` (every limit and
well-known name), `paths.py` (state locations).

## State

Everything derived lives under `$SPINE_HOME` (defaults to `$XDG_STATE_HOME/spine`).

| File | Holds |
|---|---|
| `registry.toml` | project definitions |
| `graph.sqlite3` | docs and extracted links |
| `picks.sqlite3` | every context selection made |
| `sessions/` | per-session project stamps |
| `classifications.sqlite3` | model verdicts, keyed by content hash and prompt version |
| `facts.sqlite3` | observed commits and merged pull requests per project |
| `live_sessions.sqlite3` | declared sessions, steering queue, leases |
| `proposals.sqlite3` | proposed edits and how each was decided |
| `decisions.sqlite3` | logged decisions and whether they were acknowledged |
| `plan_history.sqlite3` | one row per change in a project's plan state |
| `todos.sqlite3` | dated todos and their open or settled state |

Documents themselves stay in each project's own directory, outside any repo, so they survive
branch switches and concurrent agents.

## Session hooks

`hooks/` holds the scripts Claude Code runs, and `hooks/install.sh` symlinks them into
`~/.claude/hooks` so the running copy is this one. Registering them in `settings.json` stays
manual — that file is shared with other tools.

| Hook | Event | Does |
|---|---|---|
| `spine-context.sh` | SessionStart | injects the always-read documents, or the brief index when several projects tie |
| `spine-declare.sh` | SessionStart | registers the session on the dashboard with its projects |
| `spine-intent.sh` | UserPromptSubmit | re-declares with the prompt as intent, then picks task documents once |
| `spine-edit-guard.sh` | PreToolUse | warns before editing a document the corpus depends on |
| `spine-steering.sh` | Stop | delivers queued steering messages |
| `spine-session-id.sh` | — | shared helper; reads the session id out of a hook payload |

`spine refresh` runs hourly under `com.chrisliu.spine-refresh`, which is what keeps the index
current enough for a pick to be worth reading.

## Develop

```sh
uv sync
uv run pytest
uv run spine --help
```

## Conventions

- Constants only in `constants.py`; no literal limits or filenames elsewhere.
- Functions single-purpose, 40 lines max.
- Types over prose. Docstrings say what the code does and stop.
