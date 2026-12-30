# spine — rules for agents working in this repo

Read this before the first edit. `README.md` explains what spine is and how the modules fit; this
file is only what a session gets wrong when nobody tells it.

## Before you change anything

- New change, new worktree from the latest `origin/main`. Never edit in the primary checkout.
- This repo is public. No company names, internal project names or people's names from work in
  code, tests, commit messages or PR text.
- A task on the board comes first. `spine task current --session <session id>` shows the task
  saved for the session; the gate uses `SPINE_TASK_ID` instead when it is set. The task gate
  (`hooks/spine-task-gate.sh`) can refuse an edit until that task is on record: a tiny task
  passes straight away, a small one needs its card on file, a big one also needs a go. README,
  "The gate", says which sessions it stops and which it only warns.

## Code

- Constants live only in `src/spine/constants.py` (a module's own `constants.py` where one already
  exists). No literal limits, filenames or phrases elsewhere. A compiled regex at the top of the
  module that uses it is fine.
- Functions are single-purpose, 40 lines at most. Call with named parameters.
- Types over prose. A docstring says what the code does and stops: no design history, no names,
  no dates.
- The main dashboard (`/`) is one self-contained page. Add to it through a `PagePart`
  (`serve/page_part.py`, registered in `serve/page_parts.py`), not by editing the base page. The
  base script exposes `pageHooks` (`rows`, `chips`, `where`, `panel`, `redraw`, `reload`).
  `/reviews` is a separate page with its own renderer; a `PagePart` does not reach it.
- A loader that refreshes the view already on screen does not empty its container before the
  fetch; it swaps the new content in with one `replaceChildren`. A test refuses the literal
  `textContent=''` in the page.

## Tests and lint

- `env -u SPINE_TASK_PREFIX uv run pytest -q`. Record the exit code; do not read a pass off a
  piped tail. Unset `SPINE_TASK_PREFIX` as shown: some sync tests assume the default prefix.
- No test makes a model call.
- `uv run ruff check` on the files you changed. Never run `ruff format`: the repo is not
  format-clean and a format pass buries the real diff.
- Lint findings that main already has (BLE001 in `serve/api.py` and `health/snapshot.py`, RUF022
  in `registry/__init__.py`) are not yours to fix in an unrelated change.

## Shipping

- A push or a PR create is its own shell command, and needs an independent review of the exact
  commit first. Every new commit needs a new review. Never force-push.
- Merge your own PR once the review findings are dealt with, then tick the item in the project's
  tracker and update the task (`spine task step --id <id> --result … --pr …`, then
  `spine task done --id <id>`).
- The installed `spine` may be a snapshot, separate from the checkout (README, "install it
  editable"). After a merge that changes Python code, bring the primary checkout to the new main,
  then restart the dashboard service, or the change is not live. A snapshot install needs a
  reinstall from that checkout before the restart, with the same extras it was installed with
  (`uv tool install --force --reinstall --no-cache --with anthropic .`); an editable install
  needs only the restart. The shell scripts in `hooks/` are linked to the primary checkout and
  need no reinstall.

## When you stop

- Never stop to ask whether to continue. If you must stop, put the reason on the task with
  `spine task ask --id <id> --question "…" --required`. A question that lives only in a chat is
  not seen.
- Work you leave unfinished is an open task on the board before you end, one per piece.
- Say what you checked and what you did not (for example: tests pass, not seen in a browser).
