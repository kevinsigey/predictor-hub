import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import path from "node:path";

const script = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "scripts", "lib", "coderabbit_report.py");
import { mkdtempSync, writeFileSync } from "node:fs";
import os from "node:os";
const run = (comments, threads) => {
  const args = [script, ""];
  if (threads) {
    const f = path.join(mkdtempSync(path.join(os.tmpdir(), "cr-")), "threads.json");
    writeFileSync(f, JSON.stringify(threads));
    args.push(f);
  }
  return spawnSync("python3", args, { input: comments === null ? "" : JSON.stringify(comments), encoding: "utf8" });
};

const finding = (id, sev = "Major") => ({ id, user: { login: "coderabbitai[bot]" }, body: `**x** | **${sev}** | **y**\n\nSomething.`, path: "a/b.py", line: 3, html_url: "u" });
const reply = (id, to, body) => ({ id, in_reply_to_id: to, user: { login: "coderabbitai[bot]" }, body });
const human = (id, to, body) => ({ id, in_reply_to_id: to, user: { login: "Kevocado" }, body });

test("an open Major fails the gate", () => {
  assert.equal(run([finding(1)]).status, 2);
});

test("a Major CodeRabbit itself resolved no longer fails the gate", () => {
  assert.equal(run([finding(1), reply(2, 1, "Re-checked.\n\n\u2705 Review thread resolved.")]).status, 0);
});

test("the reviewer saying it is fixed does NOT clear a Major", () => {
  assert.equal(run([finding(1), human(2, 1, "verified fixed, please resolve")]).status, 2);
});

test("a CodeRabbit reply that does not resolve the thread does not clear it", () => {
  assert.equal(run([finding(1), reply(2, 1, "Still not fixed: line 57 writes in place.")]).status, 2);
});

test("only the resolved Major is cleared; another open one still fails", () => {
  assert.equal(run([finding(1), finding(3), reply(2, 1, "Review thread resolved.")]).status, 2);
});

test("replies are not counted as findings", () => {
  const r = run([finding(1), reply(2, 1, "**Critical** words in a reply. Review thread resolved.")]);
  assert.equal(r.status, 0);
  assert.match(r.stdout, /1 inline finding/);
});

test("an empty GitHub response fails closed, not clean", () => {
  assert.equal(run(null).status, 1);
});

const confirmed = (id) => ({ ...finding(id), body: finding(id).body + "\n\n\u2705 Confirmed as addressed by @kevinsigey" });

test("'Confirmed as addressed' plus a thread CodeRabbit resolved clears a Major", () => {
  assert.equal(run([confirmed(1)], [{ comment_id: 1, resolved: true, resolved_by: "coderabbitai[bot]" }]).status, 0);
});

test("'Confirmed as addressed' alone does NOT clear a Major", () => {
  assert.equal(run([confirmed(1)]).status, 2);
  assert.equal(run([confirmed(1)], [{ comment_id: 1, resolved: false, resolved_by: null }]).status, 2);
});

test("'Confirmed as addressed' on a thread a human resolved does NOT clear a Major", () => {
  assert.equal(run([confirmed(1)], [{ comment_id: 1, resolved: true, resolved_by: "kevinsigey" }]).status, 2);
});

test("an unreadable threads file fails closed", () => {
  const r = spawnSync("python3", [script, "", "/nonexistent/threads.json"], { input: JSON.stringify([confirmed(1)]), encoding: "utf8" });
  assert.equal(r.status, 1);
});

// The wrapper, with a fake `gh` on PATH: FAKE_GH_FAIL makes the comments or the threads call fail.
import { chmodSync } from "node:fs";
const gate = path.join(path.dirname(script), "..", "coderabbit.sh");
const runGate = (env) => {
  const dir = mkdtempSync(path.join(os.tmpdir(), "gh-"));
  const gh = path.join(dir, "gh");
  writeFileSync(gh, `#!/bin/sh
case "$2" in */reviews*) [ "$FAKE_GH_FAIL" = reviews ] && exit 1; printf '%s' "\${FAKE_REVIEWS:-[]}"; exit 0;;
  */issues/*) [ "$FAKE_GH_FAIL" = issues ] && exit 1; printf '%s' "\${FAKE_ISSUE_COMMENTS:-[]}"; exit 0;;
  graphql) [ "$FAKE_GH_FAIL" = threads ] && exit 1
  echo '[{"comment_id":1,"resolved":true,"resolved_by":"coderabbitai"}]'; exit 0;; esac  # what gh prints after --jq
[ "$FAKE_GH_FAIL" = comments ] && { echo '[]'; exit 1; }
printf '%s' "$FAKE_COMMENTS"
`);
  chmodSync(gh, 0o755);
  return spawnSync("bash", [gate, "o/r", "1"], { encoding: "utf8", env: { ...process.env, PATH: `${dir}:${process.env.PATH}`, ...env } });
};

test("gate: a failed comments fetch exits 1 even if gh printed '[]'", () => {
  assert.equal(runGate({ FAKE_GH_FAIL: "comments", FAKE_COMMENTS: "[]" }).status, 1);
});

test("gate: a failed threads fetch exits 1", () => {
  assert.equal(runGate({ FAKE_GH_FAIL: "threads", FAKE_COMMENTS: JSON.stringify([confirmed(1)]) }).status, 1);
});

test("gate: thread state from GraphQL clears a confirmed Major", () => {
  assert.equal(runGate({ FAKE_COMMENTS: JSON.stringify([confirmed(1)]) }).status, 0);
  assert.equal(runGate({ FAKE_COMMENTS: JSON.stringify([finding(1)]) }).status, 2);
});

test("a human whose login contains 'coderabbit' cannot clear a Major", () => {
  assert.equal(run([confirmed(1)], [{ comment_id: 1, resolved: true, resolved_by: "coderabbit-reviewer" }]).status, 2);
  const impostor = { id: 2, in_reply_to_id: 1, user: { login: "coderabbit-reviewer" }, body: "Review thread resolved." };
  assert.equal(run([finding(1), impostor]).status, 2);
});

test("both CodeRabbit logins count as the bot", () => {
  assert.equal(run([confirmed(1)], [{ comment_id: 1, resolved: true, resolved_by: "coderabbitai" }]).status, 0);
  assert.equal(run([confirmed(1)], [{ comment_id: 1, resolved: true, resolved_by: "coderabbitai[bot]" }]).status, 0);
});

const summary = (body, updated_at = "2026-12-14T10:00:00Z", id = 9) => ({ id, user: { login: "coderabbitai[bot]" }, body, updated_at });
const NOTICE = "> [!WARNING]\n> ## Review limit reached\n> You've used all free OSS reviews for now.";
const review = (submitted_at, body = "## Review comments\n...") => ({ user: { login: "coderabbitai[bot]" }, submitted_at, body });

test("gate: a review-limit notice fails closed even with no findings", () => {
  const r = runGate({ FAKE_COMMENTS: "[]", FAKE_ISSUE_COMMENTS: JSON.stringify([summary("> [!WARNING]\n> ## Review limit reached\n> You've used all free OSS reviews for now.")]) });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /did not review/);
});

test("gate: a rate-limit notice fails closed too", () => {
  const r = runGate({ FAKE_COMMENTS: "[]", FAKE_ISSUE_COMMENTS: JSON.stringify([summary("## Rate limit exceeded\nPlease wait")]) });
  assert.equal(r.status, 1);
});

test("gate: a human quoting the notice does not fail it", () => {
  const quote = { id: 8, user: { login: "Kevocado" }, body: "CodeRabbit said Review limit reached earlier" };
  assert.equal(runGate({ FAKE_COMMENTS: "[]", FAKE_ISSUE_COMMENTS: JSON.stringify([quote, summary("Walkthrough: fine")]) }).status, 0);
});

test("gate: a failed PR-comments fetch exits 1", () => {
  assert.equal(runGate({ FAKE_GH_FAIL: "issues", FAKE_COMMENTS: "[]" }).status, 1);
});

test("gate: a summary that only quotes the phrase (e.g. the PR title) does not fail it", () => {
  const body = "Walkthrough\nThe title \"gate fails on Review limit reached notices\" matches the change.";
  assert.equal(runGate({ FAKE_COMMENTS: "[]", FAKE_ISSUE_COMMENTS: JSON.stringify([summary(body)]) }).status, 0);
});

test("gate: a stale notice is cleared by a CodeRabbit review submitted after it", () => {
  const r = runGate({ FAKE_COMMENTS: "[]", FAKE_ISSUE_COMMENTS: JSON.stringify([summary(NOTICE, "2026-10-27T10:00:00Z")]),
    FAKE_REVIEWS: JSON.stringify([review("2026-10-28T10:00:00Z")]) });
  assert.equal(r.status, 0);
});

test("gate: a stale notice is cleared by a newer CodeRabbit summary comment", () => {
  const r = runGate({ FAKE_COMMENTS: "[]", FAKE_ISSUE_COMMENTS: JSON.stringify([
    summary(NOTICE, "2026-10-27T10:00:00Z", 9), summary("Walkthrough: fine", "2026-10-28T10:00:00Z", 10)]) });
  assert.equal(r.status, 0);
});

test("gate: a notice newer than every review still fails", () => {
  const r = runGate({ FAKE_COMMENTS: "[]", FAKE_ISSUE_COMMENTS: JSON.stringify([summary(NOTICE, "2026-10-28T10:00:00Z")]),
    FAKE_REVIEWS: JSON.stringify([review("2026-10-27T10:00:00Z")]) });
  assert.equal(r.status, 1);
});

test("gate: a failed reviews fetch exits 1", () => {
  assert.equal(runGate({ FAKE_GH_FAIL: "reviews", FAKE_COMMENTS: "[]" }).status, 1);
});

test("gate: a thread reply (an empty-bodied review) after a notice does not clear it", () => {
  const r = runGate({ FAKE_COMMENTS: "[]", FAKE_ISSUE_COMMENTS: JSON.stringify([summary(NOTICE, "2026-12-14T23:41:11Z")]),
    FAKE_REVIEWS: JSON.stringify([review("2026-12-14T23:39:10Z"), review("2026-12-14T23:41:38Z", "")]) });
  assert.equal(r.status, 1);
});
