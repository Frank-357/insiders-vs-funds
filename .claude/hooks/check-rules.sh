#!/bin/bash
# SessionStart hook: tell Claude when the team rules on origin/main are newer
# than this checkout. Runs automatically each time Claude opens in this repo
# (see .claude/settings.json); can also be run by hand.
#
# Read-only: it fetches, but never merges, pulls or touches the working tree.
# Always exits 0 so a network problem never blocks a session.

cd "${CLAUDE_PROJECT_DIR:-.}" 2>/dev/null || exit 0
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || exit 0

RULE_PATHS=(CLAUDE.md docs config .github .claude)
branch=$(git rev-parse --abbrev-ref HEAD 2>/dev/null)

if ! GIT_TERMINAL_PROMPT=0 git fetch -q origin main 2>/dev/null; then
  echo "[规则检查] 连不上 GitHub（git fetch 失败），没法确认规则是不是最新的。提醒用户联网后再检查一次。"
  exit 0
fi

# Changes made on origin/main since this checkout branched off it.
changed=$(git diff --name-only HEAD...origin/main -- "${RULE_PATHS[@]}")
if [ -z "$changed" ]; then
  echo "[规则检查] 本地规则和 origin/main 一致（当前 branch：$branch）。"
  exit 0
fi

echo "[规则检查] origin/main 上的团队规则比本地新（当前 branch：$branch）。"
echo
echo "有变化的文件："
echo "$changed" | sed 's/^/  /'
echo
echo "相关 commit（commit message 里写了为什么改）："
git log --oneline HEAD..origin/main -- "${RULE_PATHS[@]}" | sed 's/^/  /'
echo
echo "给 Claude："
echo "1. 这次对话按 main 上的新版本办事：用 git show origin/main:<文件> 读上面列出的文件，CLAUDE.md 一定要读。"
echo "2. 告诉用户规则有更新，用一两句话说改了什么、为什么。"
if [ "$branch" = "main" ]; then
  echo "3. 问用户要不要 git pull --ff-only。不要自己拉。"
else
  echo "3. 问用户要不要在这个 branch 上 git merge origin/main，把新规则合进来。不要自己合。"
fi
exit 0
