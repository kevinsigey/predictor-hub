"""Summarise CodeRabbit's inline findings for scripts/coderabbit.sh.

stdin: the PR's review comments (gh api JSON). argv[2], optional: a JSON file of review threads,
[{"comment_id": <first comment's id>, "resolved": bool, "resolved_by": login or null}]. argv[3], optional: the
PR-level (issue) comments and argv[4] the PR's reviews: a CodeRabbit review/rate-limit notice with no CodeRabbit
review or summary after it means it did not review, so exit 1.
Anything it cannot read fails closed (exit 1), never clean."""
import json
import re
import sys

mode = sys.argv[1] if len(sys.argv) > 1 else ""
raw = sys.stdin.read().strip()
if not raw:
    # A PR with no comments still returns "[]"; empty means the fetch failed. Never report that as clean.
    print("empty GitHub response; cannot tell whether findings are open", file=sys.stderr)
    sys.exit(1)

# Exact logins only: a substring test would let a human account named e.g. "coderabbit-reviewer" clear a finding.
BOTS = {"coderabbitai", "coderabbitai[bot]"}
is_bot = lambda login: (login or "").lower() in BOTS

THREAD_RESOLVED_BY_BOT = set()
if len(sys.argv) > 2:
    try:
        with open(sys.argv[2]) as f:
            threads = json.load(f)
    except (OSError, ValueError) as e:
        print(f"could not read review threads: {e}", file=sys.stderr)
        sys.exit(1)
    THREAD_RESOLVED_BY_BOT = {t["comment_id"] for t in threads
                              if t.get("resolved") and is_bot(t.get("resolved_by"))}

def pages(raw):
    """`gh api --paginate` concatenates one JSON array per page: "[...][...]"."""
    dec, out, i = json.JSONDecoder(), [], 0
    while i < len(raw):
        try:
            obj, end = dec.raw_decode(raw, i)
        except ValueError:
            print("could not parse the GitHub response", file=sys.stderr)
            sys.exit(1)
        out += obj if isinstance(obj, list) else [obj]
        i = end
        while i < len(raw) and raw[i].isspace():
            i += 1
    return out


comments = pages(raw)

# A refused review posts only a notice and no findings: that is "not reviewed", never clean. The notice is a
# heading ("## Review limit reached"), so a summary that merely quotes the phrase does not count. CodeRabbit sometimes
# leaves an old notice standing and reviews into other comments, so a notice counts only if no CodeRabbit review or
# other CodeRabbit comment came after it.
NOTICE = re.compile(r"^[>\s]*#+\s*(Review limit reached|Rate limit exceeded)", re.I | re.M)


def read_pages(path, what):
    try:
        with open(path) as f:
            text = f.read().strip()
    except OSError as e:
        print(f"could not read {what}: {e}", file=sys.stderr)
        sys.exit(1)
    if not text:
        print(f"empty {what} response; cannot tell whether CodeRabbit reviewed", file=sys.stderr)
        sys.exit(1)
    return pages(text)


if len(sys.argv) > 3:
    pr_comments = [c for c in read_pages(sys.argv[3], "PR comments") if is_bot(c.get("user", {}).get("login"))]
    reviews = read_pages(sys.argv[4], "reviews") if len(sys.argv) > 4 else []
    notices = [c for c in pr_comments if NOTICE.search(c.get("body", ""))]
    later = [c.get("updated_at") or "" for c in pr_comments if not NOTICE.search(c.get("body", ""))] + \
            [r.get("submitted_at") or "" for r in reviews
             # a thread reply is filed as a review with an empty body: it is not a review of the code
             if is_bot(r.get("user", {}).get("login")) and (r.get("body") or "").strip()]
    newest = max(later, default="")
    # ISO-8601 UTC strings from GitHub compare in time order.
    standing = [c for c in notices if (c.get("updated_at") or "") >= newest]
    if standing:
        print(f"CodeRabbit did not review this PR (limit notice: {standing[0].get('html_url', '?')}). "
              "Re-trigger after the limit resets.", file=sys.stderr)
        sys.exit(1)

# A finding counts as addressed when the author said so ("Addressed in commit") OR CodeRabbit itself re-checked the code
# in a reply on that thread and resolved it. CodeRabbit posts "Review thread resolved" only when it has done that, so a
# reviewer's own claim ("I verified it") does not clear a Critical/Major by itself.
RESOLVED_BY_BOT = set()
for c in comments:
    if is_bot(c.get("user", {}).get("login")) and c.get("in_reply_to_id") \
            and re.search(r"Review thread resolved", c.get("body", "")):
        RESOLVED_BY_BOT.add(c["in_reply_to_id"])

ORDER = {"Critical": 0, "Major": 1, "Minor": 2, "Trivial": 3, "?": 4}
rows = []
for c in comments:
    if not is_bot(c.get("user", {}).get("login")) or c.get("in_reply_to_id"):
        continue  # only the top-level findings; CodeRabbit's replies are read above
    body = c.get("body", "")
    m = re.search(r"(Critical|Major|Minor|Trivial)", body[:400])
    sev = m.group(1) if m else "?"
    # "Confirmed as addressed by @user" records the author's claim; it counts only if CodeRabbit then resolved the thread.
    confirmed = bool(re.search(r"Confirmed as addressed", body)) and c.get("id") in THREAD_RESOLVED_BY_BOT
    addressed = bool(re.search(r"Addressed in commit", body)) or c.get("id") in RESOLVED_BY_BOT or confirmed
    text = re.sub(r"<details>.*?</details>", "", body, flags=re.S)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    lines = [l.strip() for l in text.splitlines() if l.strip() and not l.strip().startswith(("_", "<"))]
    summary = " ".join(lines[:2])[:300] if lines else "(see the comment)"
    where = f"{(c.get('path') or '?').split('/')[-1]}:{c.get('line') or c.get('original_line') or '?'}"
    rows.append((ORDER[sev], sev, addressed, where, summary, c.get("html_url", "")))

rows.sort(key=lambda r: (r[0], r[3]))
blocking = [r for r in rows if r[1] in ("Critical", "Major") and not r[2]]
shown = [r for r in rows if mode == "--all" or r in blocking]
print(f"CodeRabbit: {len(rows)} inline finding(s); {len(blocking)} unaddressed Critical/Major")
for _, sev, addressed, where, summary, url in shown:
    tag = sev + (" ADDRESSED" if addressed else "")
    print(f"  [{tag}] {where}  {summary}\n      {url}")
if not shown and rows:
    print("  (only Minor/Trivial or addressed findings; run with --all to list them)")
sys.exit(2 if blocking else 0)
