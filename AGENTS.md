# AGENTS.md

Instructions for coding agents working in this repository. Keep this file current: when a file's purpose or a rule changes, update it in the same commit.

## What this repository is

The shared home of airlock, rosetta, transponder and logbook. `CONTRACT.md` is the agreement between the four projects, and `docs/scale.md` explains its scale, limits and usage event rules in detail. `docs/assets/` holds the README art. `docs/plans/` holds the plan for each piece of work, with the issue number of every task. `contributing/` is the kit each project copies to its own root: CONTRIBUTING.md, AGENTS.md template, issue and pull request templates, CI workflows, `.golangci.yml`, `.testcoverage.yml`, `Makefile`, `ruleset.json` and `scripts/setup-repo.sh`.

## The stack and the end-to-end test

- `deploy/compose/compose.yaml` runs all four, plus Jaeger. `Dockerfile` next to it builds any project from its GitHub repository at a tag or branch (`PROJECT`, `REF`), since not every project publishes an image yet. The released tags are the defaults in `compose.yaml`; `AIRLOCK_REF`, `ROSETTA_REF`, `TRANSPONDER_REF` and `LOGBOOK_REF` override them.
- One YAML file per project sits next to it. Keys are public demo keys. `transponder-seed` runs transponder's own `sim seed` for the `tp_demo_*` keys, and `logbook-seed.sh` makes the logbook key airlock uses and keeps it in the `keys` volume.
- `e2e/` is its own Go module, built only with `-tags e2e`. It talks to the running stack over its localhost ports and reads airlock's audit records and logbook's request logs with `docker compose logs`.
- A step a project can't do yet is `t.Skip` with the link to every issue it waits on, kept in the `gap*` constants in `e2e/diagram_test.go`. A skip that depends on what the stack shows, such as airlock listing no logbook tools, checks for the known cause and fails otherwise. Once every issue a skip names is closed, replace the skip with the check it stands for, in the same change that bumps the project's tag. Deleting the `t.Skip` line alone leaves a subtest that passes while checking nothing.
- `.github/workflows/e2e.yml` runs the stack and the test on pull requests, on main and every night. The nightly run also builds every project from main. A pull request that changes only Markdown, `docs/` or `contributing/` skips it.
- `.github/workflows/review.yml` posts a code review on a pull request when the owner asks for one in a comment, with drafts for up to three issues it found in code the pull request does not touch; the owner opens the ones worth keeping. `.github/scripts/review.py` makes one Messages API call with no tools and writes the comments to `_review/`; a later step posts them with the Claude App token from `.github/scripts/app-token.sh`, or with the workflow token where the app is not installed. On the owner's own pull requests, never on forks, a comment can also ask it to fix what the review found or to merge main into the branch. `.github/scripts/change.py` runs that as a Messages API tool loop whose tools stay inside the checkout and run only fixed go commands, as a separate unix user with an empty environment so the code under test cannot reach the job's tokens; later steps commit, refuse workflow changes and leftover conflict markers, and push with the Claude App token so CI runs on the new commit. The four repositories call it from `contributing/.github/workflows/review.yml`, so the review settings live here only.

Commands, each from the repository root:

```shell
docker compose -f deploy/compose/compose.yaml up --build --wait
go -C e2e test -tags e2e -count=1 -v ./...
docker compose -f deploy/compose/compose.yaml down --volumes
```

When a project releases, bump its default tag in `compose.yaml` and in the README table if a port or key changed.

## Rules

- A change to `CONTRACT.md` affects all four projects. Say in the commit message what changed, and tell each project's maintainer.
- When `contributing/` changes, the four repositories need the same change.
- Action versions in the workflows are pinned to commit SHAs, with the tag in a comment. Keep both in step.
- Commit after every change, with a Conventional Commits message, and push it.
- Never mention AI, assistants or code generation in docs, commit messages, pull requests or issues. Never add `Co-Authored-By`, `Generated with` or similar trailers.
- No em-dashes.
