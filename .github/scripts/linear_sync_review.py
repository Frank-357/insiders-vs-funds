"""Copy the Claude auto review of a PR into the PR's Linear issue.

Runs in the sync-linear job of .github/workflows/claude-review.yml, after the review job.
That job checks out main only and installs nothing, so the PR's code never runs next to
LINEAR_API_KEY. What the script does:

* finds the latest review by claude[bot] on the PR's current head commit;
* finds the Linear issue from the PR title or branch name (CLO-<n>);
* posts the review as a comment on that issue (once per review);
* if the review requests changes, moves the issue back to In Progress
  (docs/WORKFLOW.md section 5).

Needs GH_TOKEN, REPO, PR_NUMBER, HEAD_SHA, PR_TITLE, HEAD_REF, PR_AUTHOR and
LINEAR_API_KEY in the environment. Without LINEAR_API_KEY it does nothing.
`--dry-run` prints what it would do and never calls Linear.
Standard library only, so it needs no pip install.
"""
import json
import os
import re
import sys
import urllib.request

LINEAR_URL = "https://api.linear.app/graphql"
BOT_LOGINS = {"claude[bot]", "claude"}
# GitHub login -> Linear display name (docs/WORKFLOW.md section 0).
LINEAR_NAME = {
    "Frank-357": "frankzguo",
    "zhenyuaw-mix": "zhenyuaw",
    "xinranliu1010-ship-it": "xinran6",
    "tianrunliao": "liaotianrun",
}
VERDICT = {
    "APPROVED": "approve",
    "CHANGES_REQUESTED": "要求修改",
    "COMMENTED": "只写了意见（这个 PR 改了共用接口，要 Frank approve）",
}
MAX_BODY = 6000


def http_json(url, headers, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


def latest_bot_review(repo, pr, head_sha, gh_token):
    headers = {"Authorization": f"Bearer {gh_token}", "Accept": "application/vnd.github+json"}
    reviews, page = [], 1
    while True:  # reviews come oldest first, 100 per page
        url = f"https://api.github.com/repos/{repo}/pulls/{pr}/reviews?per_page=100&page={page}"
        batch = http_json(url, headers)
        reviews += batch
        if len(batch) < 100:
            break
        page += 1
    mine = [r for r in reviews
            if r["user"]["login"] in BOT_LOGINS and r.get("commit_id") == head_sha]
    return mine[-1] if mine else None


def issue_key(title, ref):
    for text in (title or "", ref or ""):
        m = re.search(r"\bCLO-(\d+)\b", text, re.I)
        if m:
            return f"CLO-{m.group(1)}"
    return None


def linear(query, variables, api_key):
    out = http_json(LINEAR_URL, {"Authorization": api_key, "Content-Type": "application/json"},
                    {"query": query, "variables": variables})
    if out.get("errors"):
        raise RuntimeError(f"Linear API error: {out['errors']}")
    return out["data"]


def comment_body(review, pr, author):
    who = LINEAR_NAME.get(author, author)
    text = review.get("body") or ""
    if len(text) > MAX_BODY:
        text = text[:MAX_BODY] + "\n\n…（太长截断了，完整内容看 PR）"
    return (
        f"**Claude 自动 review → PR #{pr}：{VERDICT.get(review['state'], review['state'])}**"
        f"（给 {who}；这条由 GitHub Actions 自动同步，不是 Frank 本人写的）\n\n"
        f"链接：{review['html_url']}\n\n---\n\n{text}"
    )


def main():
    dry = "--dry-run" in sys.argv
    env = os.environ
    repo, pr, head = env["REPO"], env["PR_NUMBER"], env["HEAD_SHA"]
    api_key = env.get("LINEAR_API_KEY", "")
    if not api_key and not dry:
        print("LINEAR_API_KEY not set; skipping the Linear sync.")
        return

    review = latest_bot_review(repo, pr, head, env["GH_TOKEN"])
    if review is None:
        print("No Claude review on the current head commit; nothing to sync.")
        return
    key = issue_key(env.get("PR_TITLE"), env.get("HEAD_REF"))
    if key is None:
        print("PR title and branch name have no CLO-<n>; nothing to sync.")
        return

    body = comment_body(review, pr, env.get("PR_AUTHOR", ""))
    move = review["state"] == "CHANGES_REQUESTED"
    if dry:
        print(f"[dry-run] issue {key}; review {review['id']} {review['state']}; "
              f"move to In Progress: {move}\n\n{body}")
        return

    data = linear(
        """query($id: String!) { issue(id: $id) {
             id state { name }
             team { states { nodes { id name } } }
             comments(first: 100) { nodes { body } } } }""",
        {"id": key}, api_key)
    issue = data["issue"]
    if any(review["html_url"] in (c["body"] or "") for c in issue["comments"]["nodes"]):
        print(f"{key} already has this review; not posting it twice.")
    else:
        linear("""mutation($id: String!, $body: String!) {
                    commentCreate(input: {issueId: $id, body: $body}) { success } }""",
               {"id": issue["id"], "body": body}, api_key)
        print(f"Posted review {review['id']} to {key}.")

    if move and issue["state"]["name"] != "In Progress":
        state = next((s for s in issue["team"]["states"]["nodes"] if s["name"] == "In Progress"), None)
        if state:
            linear("""mutation($id: String!, $state: String!) {
                        issueUpdate(id: $id, input: {stateId: $state}) { success } }""",
                   {"id": issue["id"], "state": state["id"]}, api_key)
            print(f"Moved {key} from {issue['state']['name']} to In Progress.")


if __name__ == "__main__":
    main()
