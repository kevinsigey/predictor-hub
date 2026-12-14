#!/usr/bin/env bash
# Read CodeRabbit's findings on a PR BEFORE merging it.
#
#   scripts/coderabbit.sh Kevocado/NBA_Predictor 18        # Critical/Major that are still open
#   scripts/coderabbit.sh Kevocado/NBA_Predictor 18 --all  # everything, including Minor and addressed
#
# Exit status: 0 = no unaddressed Critical/Major finding, 2 = at least one, 1 = usage/API error or CodeRabbit
# refused the review (review/rate limit notice), so nothing was reviewed.
# Chainable:  scripts/coderabbit.sh R N && gh pr merge N -R R --merge --match-head-commit SHA
#
# A finding CodeRabbit marks "Addressed in commit ..." is shown as ADDRESSED and does not fail the
# gate, and neither does one where CodeRabbit ITSELF replied in the thread with "Review thread resolved"
# (it posts that only after re-checking the code), nor one marked "Confirmed as addressed by @user" whose review
# thread CodeRabbit itself resolved. A reviewer's own "verified" reply does not clear it. Any API failure exits 1.
# For a Critical/Major, check the fix rather than trusting the marker.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=${1:-}; PR=${2:-}; MODE=${3:-}
[ -n "$REPO" ] && [ -n "$PR" ] || { echo "usage: $0 owner/repo pr-number [--all]" >&2; exit 1; }
# Fail closed: a 503 or a partial page makes gh exit non-zero, and that must never read as "0 unaddressed".
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
gh api "repos/$REPO/pulls/$PR/comments?per_page=100" --paginate > "$TMP/comments.json" 2> "$TMP/err" \
  || { echo "GitHub API failed reading review comments: $(head -c 300 "$TMP/err")" >&2; exit 1; }
# Thread state, for CodeRabbit's "Confirmed as addressed by @user" marker: it counts only on a thread CodeRabbit resolved.
# ponytail: first 100 threads only; paginate if a PR ever has more.
gh api graphql -F owner="${REPO%%/*}" -F name="${REPO#*/}" -F pr="$PR" -f query='
  query($owner:String!,$name:String!,$pr:Int!){repository(owner:$owner,name:$name){pullRequest(number:$pr){
    reviewThreads(first:100){nodes{isResolved resolvedBy{login} comments(first:1){nodes{databaseId}}}}}}}' \
  --jq '[.data.repository.pullRequest.reviewThreads.nodes[] | {comment_id: .comments.nodes[0].databaseId,
         resolved: .isResolved, resolved_by: .resolvedBy.login}]' > "$TMP/threads.json" 2> "$TMP/err" \
  || { echo "GitHub API failed reading review threads: $(head -c 300 "$TMP/err")" >&2; exit 1; }
# The PR-level comments carry CodeRabbit's review/rate-limit notice when it refused to review (read by the report).
gh api "repos/$REPO/issues/$PR/comments?per_page=100" --paginate > "$TMP/pr_comments.json" 2> "$TMP/err" \
  || { echo "GitHub API failed reading PR comments: $(head -c 300 "$TMP/err")" >&2; exit 1; }
gh api "repos/$REPO/pulls/$PR/reviews?per_page=100" --paginate > "$TMP/reviews.json" 2> "$TMP/err" \
  || { echo "GitHub API failed reading reviews: $(head -c 300 "$TMP/err")" >&2; exit 1; }
python3 "$HERE/lib/coderabbit_report.py" "$MODE" "$TMP/threads.json" "$TMP/pr_comments.json" "$TMP/reviews.json" < "$TMP/comments.json"
