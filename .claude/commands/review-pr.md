---
description: 本地 review 一个 PR，检查项按 docs/WORKFLOW.md 第 5 节。用法：/review-pr <PR 编号>
argument-hint: <PR 编号>
---

Review PR #$ARGUMENTS of this repo for the person running this command (the reviewer).
Talk to them in Chinese; keep technical terms, code and paths in English.

## 1. Read first, in this order

1. `CLAUDE.md` and `docs/WORKFLOW.md` section 5 (who may approve what, and what a review checks).
2. `gh pr view $ARGUMENTS --json title,body,files,author,reviews,comments,headRefName,baseRefName`
   and `gh pr view $ARGUMENTS --comments`. Inline review comments are not included there; read them with
   `gh api repos/{owner}/{repo}/pulls/$ARGUMENTS/comments --paginate`.
3. The Linear issue named in the PR body: description and all comments. Its done criteria are what the PR must meet.
4. `gh pr diff $ARGUMENTS`; where you need more context, read the files on the PR branch with `git show`.

If an earlier review asked for changes (in a review body or an inline comment), check those items
first, one by one, and say which are done.

## 2. Run the tests on the PR's code

Do not switch branches or touch the reviewer's working tree. Use a temporary worktree:

```bash
git fetch origin "pull/$ARGUMENTS/head"
dir="$(mktemp -d)/pr-$ARGUMENTS"
git worktree add --detach "$dir" FETCH_HEAD
(cd "$dir" && python -m pytest -q)
git worktree remove --force "$dir"
```

Use the Python environment the reviewer normally uses for this repo (`docs/setup.md`). If packages are
missing, say which ones; do not install anything without asking. Tests must not need cloud access; if
some fail only for that reason, say so and do not count it against the PR.

## 3. What to check

- Does the change meet the done criteria in the issue and the PR?
- No keys, passwords, tokens, connection strings, `.env` files or data files.
- Conventions from `CLAUDE.md`: CIK zero-padded to 10 characters, CUSIP 9 characters upper case,
  ticker upper case, times stored in UTC, units in column names, thresholds only read from `config/signals.yaml`.
- Numbers: when the PR reports counts, are they reconciled against the source, and is it stated what one row means?
- Real bugs: wrong data, double counting, look-ahead in dates, reruns that are not idempotent, errors that are silently skipped.
- Hand-off: if the reviewer uses this output downstream, list the table names, column names, formats and
  row counts, and ask them to confirm these are what they need. Only they can confirm this.

## 4. Show the result, then ask before posting

Sort findings into "必须改" (would produce wrong data, break loading or tests, leak a secret, or fail a
done criterion) and "建议" (everything else; keep it short, skip style nits). Point every finding to
`file:line` and say how to fix it. Show this to the reviewer first.

Then propose one verdict and **post nothing until the reviewer says yes**:

- Get the reviewer's login with `gh api user --jq .login`.
- The reviewer is the PR author: `--comment` only (GitHub does not let authors approve their own PR).
- The PR touches a shared interface (category 1): `CLAUDE.md`, `docs/WORKFLOW.md`, `docs/data_model.md`,
  `config/`, `.github/`, `.claude/`, or SQL that creates or alters a table or view. If the reviewer is not
  `Frank-357`: `--comment` only, ending with "这个 PR 改了共用接口，按 WORKFLOW 第 5 节要 @Frank-357 approve。"
- Otherwise: at least one "必须改" means `--request-changes`; none means `--approve`.

Post with one `gh pr review $ARGUMENTS --approve | --request-changes | --comment --body "..."` call.
Start the body with "**Review（`/review-pr`）**" and end with one line on what was not verified (for
example, cloud-side numbers that were not re-run).

After a request for changes, follow `docs/WORKFLOW.md` section 5 "review 要求修改时": one line plus
the PR link on the Linear issue, mentioning the author, and move the issue back to In Progress.

Never push, commit, edit files, merge or close the PR, and never print secrets.
