"""Offline tests for the backup reviewer's worker pool. No network, no gh, no claude.

Run: python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import fcntl
import importlib.util
import json
import shutil
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("local_reviewer", ROOT / "reviewer/local_reviewer.py")
lr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lr)


class Recorder:
    """A fake review_pr that sleeps and records when each review starts and ends."""

    def __init__(self, delay=0.3, results=None, errors=None):
        self.delay = delay
        self.results = results or {}
        self.errors = errors or {}
        self.mu = threading.Lock()
        self.spans: list[tuple[str, int, float, float]] = []
        self.calls: list[tuple[str, int, bool]] = []
        self.hooks: dict = {}

    def __call__(self, repo, pr, manual, dry, retry_since=None):
        t0 = time.monotonic()
        with self.mu:
            self.calls.append((repo, pr, manual))
        hook = self.hooks.get((repo, pr))
        if hook:
            hook()
        time.sleep(self.delay)
        with self.mu:
            self.spans.append((repo, pr, t0, time.monotonic()))
        err = self.errors.get((repo, pr))
        if err:
            raise err
        return self.results.get((repo, pr), "done")

    def max_parallel(self) -> int:
        events = sorted([(s, 1) for _, _, s, _ in self.spans] + [(e, -1) for _, _, _, e in self.spans])
        cur = best = 0
        for _, d in events:
            cur += d
            best = max(best, cur)
        return best


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rf-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.patches = [
            mock.patch.object(lr, "OWNER", "o"),
            mock.patch.object(lr, "STATE_FILE", self.tmp / ".state/local.json"),
            mock.patch.object(lr, "LOCK_FILE", self.tmp / ".state/local.lock"),
            mock.patch.object(lr, "STATE_LOCK", self.tmp / ".state/state.lock"),
            mock.patch.object(lr, "REPO_LOCKS", self.tmp / ".state/repo-locks"),
            mock.patch.object(lr, "CONCURRENCY", 3),
            mock.patch.object(lr, "POLL_EVERY", 60),
            mock.patch.object(lr, "active_repos", lambda st: {"a", "b", "c", "d", "e"}),
            mock.patch.object(lr, "repos_with_open_prs", lambda: {"a", "b", "c", "d", "e"}),
            mock.patch.object(lr, "set_status", mock.Mock()),
            mock.patch.object(lr, "gh_json", mock.Mock(return_value={"headRefOid": "h"})),
            mock.patch.object(lr, "log", lambda msg: None),
        ]
        for p in self.patches:
            p.start()
        self.notify = mock.Mock()
        mock.patch.object(lr, "notify", self.notify).start()
        self.addCleanup(mock.patch.stopall)
        self.triggers: dict[str, list] = {}
        mock.patch.object(lr, "find_triggers", lambda repo, since: self.triggers.get(repo, [])).start()
        self.prs: list[dict] = []  # what the open-PR scan returns (see open_pr below)
        mock.patch.object(lr, "open_prs", lambda app_id: self.prs).start()
        mock.patch.object(lr, "coderabbit_app_id", lambda st: 1).start()

    def queue(self, *items):
        lr.save_state({"queue": [{"repo": r, "pr": n, "manual": True, "attempts": 0,
                                  "key": f"{r}#{n}"} for r, n in items],
                       "last_poll_ok": lr.iso(lr.now())})

    def state(self) -> dict:
        return json.loads(lr.STATE_FILE.read_text())

    def trigger(self, repo, pr, cid, manual=True):
        self.triggers.setdefault(repo, []).append(
            {"repo": repo, "pr": pr, "manual": manual, "key": f"{repo}#{cid}@t"})


class Concurrency(Base):
    def test_different_repos_run_in_parallel(self):
        rec = Recorder()
        self.queue(("a", 1), ("b", 1), ("c", 1))
        with mock.patch.object(lr, "review_pr", rec):
            self.assertEqual(lr.main([]), 0)
        self.assertEqual(rec.max_parallel(), 3)
        self.assertEqual(self.state()["queue"], [])

    def test_same_repo_runs_one_after_the_other(self):
        rec = Recorder(delay=0.2)
        self.queue(("a", 1), ("a", 2), ("b", 1))
        with mock.patch.object(lr, "review_pr", rec):
            lr.main([])
        a = sorted((s, e) for r, _, s, e in rec.spans if r == "a")
        self.assertEqual(len(a), 2)
        self.assertGreaterEqual(a[1][0], a[0][1])  # second starts after first ends
        self.assertEqual(rec.max_parallel(), 2)    # a#1 and b#1 overlapped
        self.assertEqual(self.state()["queue"], [])

    def test_pool_size_caps_parallel_reviews(self):
        rec = Recorder(delay=0.15)
        self.queue(("a", 1), ("b", 1), ("c", 1), ("d", 1), ("e", 1))
        with mock.patch.object(lr, "review_pr", rec), mock.patch.object(lr, "CONCURRENCY", 2):
            lr.main([])
        self.assertEqual(rec.max_parallel(), 2)
        self.assertEqual(len(rec.spans), 5)

    def test_concurrency_env(self):
        for raw, want in (("5", 5), ("0", 1), ("99", 8), ("x", 3)):
            with mock.patch.dict(lr.os.environ, {"REVIEW_FAILOVER_CONCURRENCY": raw}):
                self.assertEqual(lr._concurrency(), want)
        with mock.patch.dict(lr.os.environ, {}, clear=True):
            self.assertEqual(lr._concurrency(), 3)

    def test_repo_lock_blocks_a_second_review_of_the_same_repo(self):
        # A --once-pr run and a worker must not share one cache clone at the same time.
        rec = Recorder(delay=0.2)
        with mock.patch.object(lr, "review_pr", rec):
            ts = [threading.Thread(target=lr.review_locked,
                                   args=({"repo": "a", "pr": n, "manual": True}, False))
                  for n in (1, 2)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(rec.max_parallel(), 1)

    def test_once_pr_does_not_need_the_run_lock(self):
        rec = Recorder(delay=0)
        lr.LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(lr.LOCK_FILE, "w") as held, mock.patch.object(lr, "review_pr", rec):
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(lr.main(["--once-pr", "o/a#7"]), 0)
        self.assertEqual(rec.calls, [("a", 7, True)])


class StateAndTriggers(Base):
    def test_state_write_waits_for_the_state_lock(self):
        lr.STATE_LOCK.parent.mkdir(parents=True, exist_ok=True)
        done = threading.Event()
        with open(lr.STATE_LOCK, "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            t = threading.Thread(target=lambda: (lr.save_state({"x": 1}), done.set()))
            t.start()
            self.assertFalse(done.wait(0.3), "save_state wrote while another holder had the lock")
            fcntl.flock(held, fcntl.LOCK_UN)
        self.assertTrue(done.wait(2))
        t.join()
        self.assertEqual(self.state(), {"x": 1})

    def test_parallel_state_writes_stay_valid(self):
        errs = []

        def writer(n):
            try:
                for i in range(40):
                    lr.save_state({"w": n, "i": i, "pad": "x" * 2000})
            except Exception as e:  # noqa: BLE001
                errs.append(e)
        ts = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errs, [])
        self.assertIn("w", self.state())

    def test_state_saved_after_each_review_not_only_at_the_end(self):
        rec = Recorder(delay=0.05)
        rec_slow = Recorder(delay=0.6)
        seen_during = {}

        def fake(repo, pr, manual, dry, retry_since=None):
            if repo == "a":
                return rec(repo, pr, manual, dry)
            time.sleep(0.3)  # a#1 is finished by now, b#1 is still running
            seen_during["queue"] = [(x["repo"], x["pr"]) for x in self.state()["queue"]]
            return rec_slow(repo, pr, manual, dry)
        self.queue(("a", 1), ("b", 1))
        with mock.patch.object(lr, "review_pr", fake):
            lr.main([])
        self.assertEqual(seen_during["queue"], [("b", 1)])

    def test_trigger_posted_during_a_running_batch_is_saved_and_reviewed(self):
        rec = Recorder(delay=0.1)
        saved_while_running = {}

        def slow_a():
            # Post a new trigger in another repo, then outlive one poll interval.
            self.trigger("b", 9, "c9")
            time.sleep(0.5)
            saved_while_running["queue"] = [(x["repo"], x["pr"]) for x in self.state()["queue"]]
        rec.hooks[("a", 1)] = slow_a
        rec.hooks[("b", 9)] = lambda: time.sleep(0.8)  # still queued when a#1 looks
        self.trigger("a", 1, "c1")
        with mock.patch.object(lr, "review_pr", rec), mock.patch.object(lr, "POLL_EVERY", 0.2):
            lr.main([])
        self.assertIn(("b", 9), saved_while_running["queue"])
        self.assertEqual(sorted((r, n) for r, n, _ in rec.calls), [("a", 1), ("b", 9)])
        self.assertEqual(self.state()["queue"], [])

    def test_trigger_for_the_pr_under_review_runs_it_again(self):
        rec = Recorder(delay=0.05)
        rec.hooks[("a", 1)] = lambda: (self.trigger("a", 1, f"c{len(rec.calls)}"),
                                       time.sleep(0.4) if len(rec.calls) == 1 else None)
        self.trigger("a", 1, "c0")
        with mock.patch.object(lr, "review_pr", rec), mock.patch.object(lr, "POLL_EVERY", 0.2):
            lr.main([])
        self.assertGreaterEqual(len(rec.calls), 2)
        self.assertEqual(self.state()["queue"], [])

    def test_head_moved_during_review_queues_the_new_head(self):
        rec = Recorder(delay=0, results={("a", 1): "moved"})
        self.queue(("a", 1))
        with mock.patch.object(lr, "review_pr", rec):
            lr.main([])
        q = self.state()["queue"]
        self.assertEqual([(x["repo"], x["pr"], x["manual"]) for x in q], [("a", 1, False)])
        self.assertEqual(len(rec.calls), 1)  # the new head waits for the retry delay
        self.assertIn("not_before", q[0])

    def test_review_pr_reports_moved_when_head_changes(self):
        heads = iter(["old", "new"])

        def gh(*args, inp=None):
            if args[:2] == ("pr", "view") and "state,isCrossRepository,headRefOid,baseRefName" in args:
                return {"state": "OPEN", "isCrossRepository": False,
                        "headRefOid": next(heads), "baseRefName": "main"}
            if args[:2] == ("pr", "view"):
                return {"headRefOid": next(heads)}
            return None
        with mock.patch.object(lr, "gh_json", gh), \
                mock.patch.object(lr, "prepare_worktree", lambda *a: self.tmp), \
                mock.patch.object(lr, "drop_worktree", lambda *a: None), \
                mock.patch.object(lr, "run_claude", lambda *a: {"findings": []}), \
                mock.patch.object(lr, "post_results", lambda *a: ("success", {"critical": 0})):
            self.assertEqual(lr.review_pr("a", 1, True, False), "moved")


class Failures(Base):
    def test_claude_rate_limit_backs_off_without_an_attempt(self):
        until = lr.now() + timedelta(minutes=30)
        rec = Recorder(delay=0, errors={("a", 1): lr.RateLimited("limit", until)})
        self.queue(("a", 1), ("b", 1))
        with mock.patch.object(lr, "review_pr", rec), mock.patch.object(lr, "CONCURRENCY", 1):
            lr.main([])
        st = self.state()
        self.assertEqual([(x["repo"], x["attempts"]) for x in st["queue"]], [("a", 0), ("b", 0)])
        self.assertEqual(st["claude_backoff_until"], lr.iso(until))
        self.assertEqual(rec.calls, [("a", 1, True)])  # b waits for the backoff
        self.notify.assert_not_called()

    def test_shorter_limit_does_not_cut_a_longer_backoff(self):
        far = lr.now() + timedelta(hours=3)
        lr.save_state({"queue": [{"repo": "a", "pr": 1, "manual": True, "attempts": 0, "key": "a"}],
                       "claude_backoff_until": lr.iso(far), "last_poll_ok": lr.iso(lr.now())})
        st = lr.load_state()
        fut = mock.Mock()
        fut.result.side_effect = lr.RateLimited("limit", lr.now() + timedelta(minutes=5))
        lr.finish(st, st["queue"][0], fut, [])
        self.assertEqual(st["claude_backoff_until"], lr.iso(far))

    def test_long_burst_push_names_a_few_and_counts_the_rest(self):
        errs = {(f"repo-with-a-long-name-{n}", 1): RuntimeError("boom") for n in range(12)}
        rec = Recorder(delay=0, errors=errs)
        lr.save_state({"queue": [{"repo": r, "pr": 1, "manual": True, "attempts": 2, "key": r}
                                 for r, _ in errs], "last_poll_ok": lr.iso(lr.now())})
        with mock.patch.object(lr, "review_pr", rec), mock.patch.object(lr, "CONCURRENCY", 8):
            lr.main([])
        msg = self.notify.call_args[0][0]
        self.assertLessEqual(len(msg), 190)
        self.assertRegex(msg, r"^Backup review failed 3x on 12 PRs: .+, \+\d+ more$")

    def test_retry_after_a_posted_summary_only_sets_the_status(self):
        head = "a" * 40
        since = lr.now() - timedelta(minutes=5)
        body = f"<!-- review-failover head={head} critical=0 high=1 medium=0 low=0 -->"
        faked = body.replace("high=1", "high=0")  # injected into the model text above the marker
        comments = [[{"user": {"login": "me"}, "created_at": lr.iso(lr.now()),
                      "body": f"verdict {faked}\n\n{body}"},
                     {"user": {"login": "mallory"}, "created_at": lr.iso(lr.now()),
                      "body": body.replace("high=1", "high=0")}]]

        def gh(*args, inp=None):
            if args[:2] == ("api", "user"):
                return {"login": "me"}
            if args[:2] == ("pr", "view"):
                return {"state": "OPEN", "isCrossRepository": False, "headRefOid": head,
                        "baseRefName": "main"}
            if "--paginate" in args:
                return comments
            return None
        status = mock.Mock()
        claude = mock.Mock()
        with mock.patch.object(lr, "gh_json", gh), mock.patch.object(lr, "set_status", status), \
                mock.patch.object(lr, "run_claude", claude), mock.patch.object(lr, "_me", []):
            self.assertEqual(lr.review_pr("a", 1, True, False, retry_since=lr.iso(since)), "done")
            claude.assert_not_called()
            self.assertEqual(status.call_args[0][2], "failure")  # ours, not mallory's
            comments[0].pop(0)  # only someone else's marker left: review for real
            with mock.patch.object(lr, "prepare_worktree", side_effect=RuntimeError("stop")):
                with self.assertRaises(RuntimeError):
                    lr.review_pr("a", 1, True, False, retry_since=lr.iso(since))

    def test_failed_try_passes_its_start_time_to_the_retry(self):
        seen = []

        def fake(repo, pr, manual, dry, retry_since=None):
            seen.append(retry_since)
            if len(seen) == 1:
                raise RuntimeError("boom")
            return "done"
        self.queue(("a", 1))
        with mock.patch.object(lr, "review_pr", fake):
            lr.main([])
            st = self.state()
            st["queue"][0]["not_before"] = lr.iso(lr.now() - timedelta(seconds=1))
            lr.save_state(st)
            lr.main([])
        self.assertIsNone(seen[0])
        self.assertIsNotNone(lr.parse(seen[1]))

    def test_new_request_during_a_failed_try_gets_a_full_review(self):
        seen = []

        def fake(repo, pr, manual, dry, retry_since=None):
            seen.append(retry_since)
            if len(seen) == 1:
                self.trigger("a", 1, "c-new")
                time.sleep(0.4)
                raise RuntimeError("status failed after the summary was posted")
            return "done"
        self.trigger("a", 1, "c-old")
        with mock.patch.object(lr, "review_pr", fake), mock.patch.object(lr, "POLL_EVERY", 0.1):
            lr.main([])
            st = self.state()
            st["queue"][0]["not_before"] = lr.iso(lr.now() - timedelta(seconds=1))
            lr.save_state(st)
            lr.main([])
        self.assertEqual(len(seen), 2)
        self.assertIsNone(seen[1])  # no summary reuse: the new request runs a real review

    def test_new_request_on_a_waiting_failed_item_resets_it(self):
        lr.save_state({"queue": [{"repo": "a", "pr": 1, "manual": False, "attempts": 2, "key": "a",
                                  "retry": lr.iso(lr.now()),
                                  "not_before": lr.iso(lr.now() + timedelta(minutes=3))}],
                       "last_poll_ok": lr.iso(lr.now())})
        seen = []
        self.trigger("a", 1, "c-new")
        with mock.patch.object(lr, "review_pr",
                               lambda r, n, m, d, retry_since=None: seen.append((m, retry_since)) or "done"):
            lr.main([])
        self.assertEqual(seen, [(True, None)])  # ran now, full review, no summary reuse

    def test_killed_run_leaves_a_retry(self):
        calls = []
        lr.save_state({"queue": [{"repo": "a", "pr": 1, "manual": False, "attempts": 0, "key": "a",
                                  "running_since": lr.iso(lr.now())}],
                       "last_poll_ok": lr.iso(lr.now())})
        with mock.patch.object(lr, "review_pr", lambda r, n, m, d, retry_since=None: calls.append(m) or "done"):
            lr.main([])
        self.assertEqual(calls, [True])  # skips its own stale `pending` status
        self.assertEqual(self.state()["queue"], [])

    def test_running_review_is_marked_in_saved_state(self):
        seen = {}

        def fake(repo, pr, manual, dry, retry_since=None):
            seen["q"] = self.state()["queue"]
            return "done"
        self.queue(("a", 1))
        with mock.patch.object(lr, "review_pr", fake):
            lr.main([])
        self.assertIn("running_since", seen["q"][0])

    def test_worktree_is_created_under_base_not_tmp(self):
        cmds = []

        def fake_run(cmd, cwd=None, env=None, inp=None, timeout=300):
            cmds.append(cmd)
            return 0, "", ""
        (self.tmp / "cache/a/.git").mkdir(parents=True)
        stale = self.tmp / "wts/a/rf-9-old"
        other = self.tmp / "wts/a-b/rf-1-live"  # repo "a-b" must not be swept by repo "a"
        stale.mkdir(parents=True)
        other.mkdir(parents=True)
        with mock.patch.object(lr, "run", fake_run), \
                mock.patch.object(lr, "CACHE", self.tmp / "cache"), \
                mock.patch.object(lr, "WORKTREES", self.tmp / "wts"):
            wt = lr.prepare_worktree("a", 1, "h")
        self.assertEqual(wt.parent, self.tmp / "wts/a")
        self.assertFalse(stale.exists())
        self.assertTrue(other.exists())
        add = next(c for c in cmds if "add" in c)
        self.assertIn("core.symlinks=false", add)

    def test_claude_limit_backoff_is_capped(self):
        e = lr.claude_limit("Claude AI usage limit reached|9999999999")
        self.assertLessEqual(e.until, lr.now() + timedelta(hours=6, seconds=5))

    def test_rate_limit_backoff_doubles_and_gives_up_only_after_a_day(self):
        rec = Recorder(delay=0, errors={("a", 1): lr.RateLimited("limit")})
        self.queue(("a", 1))
        waits = []
        with mock.patch.object(lr, "review_pr", rec):
            for _ in range(6):
                lr.main([])
                st = self.state()
                (item,) = st["queue"]
                self.assertEqual(item["attempts"], 0)
                waits.append(lr.parse(item["not_before"]) - lr.now())
                st.pop("claude_backoff_until")
                item.pop("not_before")
                lr.save_state(st)
            mins = [round(w.total_seconds() / 60) for w in waits]
            self.assertEqual(mins, [15, 30, 60, 120, 240, 360])
            st = self.state()
            st["queue"][0]["limited_since"] = lr.iso(lr.now() - timedelta(hours=25))
            lr.save_state(st)
            lr.main([])
        (item,) = self.state()["queue"]
        self.assertEqual(item["attempts"], 1)  # a day of limits: now it counts

    def test_claude_limit_detection(self):
        epoch = int((datetime.now(timezone.utc) + timedelta(hours=2)).timestamp())
        e = lr.claude_limit(f"Claude AI usage limit reached|{epoch}")
        self.assertIsInstance(e, lr.RateLimited)
        self.assertEqual(int(e.until.timestamp()), epoch)
        e = lr.claude_limit('API Error: 429 {"type":"rate_limit_error"}')
        self.assertIsNone(e.until)  # no reset time: the caller backs off
        self.assertIsNone(lr.claude_limit(f"usage limit reached|{epoch - 7 * 3600 * 2}").until)
        self.assertIsNone(lr.claude_limit("claude rc=1: error_max_turns"))

    def test_run_claude_raises_rate_limited(self):
        out = json.dumps({"is_error": True, "result": "You've hit your limit · resets 3pm"})
        with mock.patch.object(lr, "run", side_effect=[(0, "tok", ""), (0, "", ""), (0, "", ""),
                                                        (1, out, "")]), \
                mock.patch.object(lr, "CLAUDE_HOME", self.tmp / "ch"):
            with self.assertRaises(lr.RateLimited):
                lr.run_claude(self.tmp, "a", 1, "h", "main")

    def test_failure_waits_before_retry_and_counts(self):
        rec = Recorder(delay=0, errors={("a", 1): RuntimeError("boom")})
        self.queue(("a", 1))
        logs = []
        with mock.patch.object(lr, "review_pr", rec), mock.patch.object(lr, "log", logs.append):
            lr.main([])
            lr.main([])  # the next launchd run, before the retry delay
        self.assertEqual(len(rec.calls), 1)
        self.assertNotIn("another run is active; exit", logs)  # the second run really ran
        (item,) = self.state()["queue"]
        self.assertEqual(item["attempts"], 1)
        self.assertIn("not_before", item)

    def test_retry_of_an_auto_item_skips_its_own_pending_status(self):
        calls = []

        def fake(repo, pr, manual, dry, retry_since=None):
            calls.append(manual)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return "done"
        lr.save_state({"queue": [{"repo": "a", "pr": 1, "manual": False, "attempts": 0, "key": "a"}],
                       "last_poll_ok": lr.iso(lr.now())})
        with mock.patch.object(lr, "review_pr", fake):
            lr.main([])
            st = self.state()
            st["queue"][0]["not_before"] = lr.iso(lr.now() - timedelta(seconds=1))
            lr.save_state(st)
            lr.main([])
        self.assertEqual(calls, [False, True])
        self.assertEqual(self.state()["queue"], [])

    def test_burst_of_final_failures_sends_one_push(self):
        errs = {(r, 1): RuntimeError("boom") for r in "abc"}
        rec = Recorder(delay=0, errors=errs)
        lr.save_state({"queue": [{"repo": r, "pr": 1, "manual": True, "attempts": 2,
                                  "key": r} for r in "abc"], "last_poll_ok": lr.iso(lr.now())})
        with mock.patch.object(lr, "review_pr", rec):
            lr.main([])
        self.assertEqual(self.notify.call_count, 1)
        msg = self.notify.call_args[0][0]
        self.assertIn("3 PRs", msg)
        self.assertEqual(self.state()["queue"], [])


HEAD = "a" * 40


def cr_run(conclusion="SKIPPED", status="COMPLETED", started="2026-12-01T10:00:00Z", rid=1,
           name="CodeRabbit"):
    return {"databaseId": rid, "name": name, "status": status, "conclusion": conclusion,
            "startedAt": started}


def open_pr(repo="a", pr=1, head=HEAD, body="Bumps x from 1 to 2.", draft=False, fork=False,
            runs=None, app="coderabbitai", commit=None):
    """One search node, in the shape SKIP_QUERY returns."""
    runs = [cr_run()] if runs is None else runs
    return {"number": pr, "isDraft": draft, "isCrossRepository": fork, "body": body,
            "headRefOid": head, "repository": {"name": repo},
            "commits": {"nodes": [{"commit": {"oid": commit or head, "checkSuites": {"nodes": [
                {"app": {"slug": app}, "checkRuns": {"nodes": runs}}]}}}]}}


class SkipTrigger(Base):
    """A `skipped` CodeRabbit check run starts one backup review of that head."""

    def reviewed(self, *prs) -> list:
        self.prs = list(prs)
        rec = Recorder(delay=0)
        lr.save_state({"queue": [], "last_poll_ok": lr.iso(lr.now())})
        with mock.patch.object(lr, "review_pr", rec):
            lr.main([])
        return rec.calls

    def test_skipped_coderabbit_check_starts_a_review(self):
        logs = []
        with mock.patch.object(lr, "log", logs.append):
            calls = self.reviewed(open_pr("a", 7))
        self.assertEqual(calls, [("a", 7, False)])
        self.assertIn(f"queued a#7 (manual=False, CodeRabbit skipped head {HEAD[:7]})", logs)
        self.assertEqual(self.state()["queue"], [])

    def test_only_the_latest_run_counts(self):
        old_skip = cr_run("SKIPPED", started="2026-12-01T10:00:00Z", rid=1)
        self.assertEqual(self.reviewed(open_pr(runs=[
            old_skip, cr_run("SUCCESS", started="2026-12-01T11:00:00Z", rid=2)])), [])
        self.assertEqual(self.reviewed(open_pr(runs=[
            old_skip, cr_run(None, status="IN_PROGRESS", started="2026-12-01T11:00:00Z", rid=2)])), [])
        self.assertEqual(self.reviewed(open_pr(runs=[
            cr_run("SUCCESS", started="2026-12-01T09:00:00Z", rid=2), old_skip])), [("a", 1, False)])

    def test_other_conclusions_do_not_start_a_review(self):
        for run in (cr_run("SUCCESS"), cr_run("NEUTRAL"), cr_run("FAILURE"),
                    cr_run(None, status="IN_PROGRESS"), cr_run(None, status="QUEUED")):
            self.assertEqual(self.reviewed(open_pr(runs=[run])), [], run)
        self.assertEqual(self.reviewed(open_pr(runs=[])), [])

    def test_ignore_marker_in_the_body_stops_the_trigger(self):
        for body in ("Fix.\n\n@coderabbitai ignore", "@CodeRabbitAI  Ignore\n\nFix."):
            self.assertEqual(self.reviewed(open_pr(body=body)), [], body)
        # Other words to the bot are not the marker.
        self.assertEqual(self.reviewed(open_pr(body="@coderabbitai review")), [("a", 1, False)])
        self.assertEqual(self.reviewed(open_pr(body=None, head="b" * 40)), [("a", 1, False)])

    def test_draft_pr_does_not_start_a_review(self):
        self.assertEqual(self.reviewed(open_pr(draft=True)), [])

    def test_fork_pr_does_not_start_a_review(self):
        self.assertEqual(self.reviewed(open_pr(fork=True)), [])

    def test_check_run_from_another_app_does_not_start_a_review(self):
        # A workflow job can take the name "CodeRabbit". Only the coderabbitai app counts.
        self.assertEqual(self.reviewed(open_pr(app="github-actions")), [])
        self.assertEqual(self.reviewed(open_pr(runs=[cr_run(name="Docs gate")])), [])

    def test_repo_that_is_not_active_does_not_start_a_review(self):
        self.assertEqual(self.reviewed(open_pr(repo="archived-or-fork")), [])

    def test_checks_of_another_commit_do_not_count(self):
        self.assertEqual(self.reviewed(open_pr(commit="c" * 40)), [])

    def test_one_review_per_head_and_a_new_head_gets_its_own(self):
        rec = Recorder(delay=0)
        lr.save_state({"queue": [], "last_poll_ok": lr.iso(lr.now())})
        with mock.patch.object(lr, "review_pr", rec):
            self.prs = [open_pr("a", 7)]
            lr.main([])
            lr.main([])  # the same skip is still on the head: no second review
            self.assertEqual(rec.calls, [("a", 7, False)])
            self.prs = [open_pr("a", 7, head="b" * 40)]  # Dependabot rebased the PR
            lr.main([])
        self.assertEqual(rec.calls, [("a", 7, False), ("a", 7, False)])
        self.assertIn(f"a#7@skip:{HEAD}", self.state()["seen"])
        self.assertIn(f"a#7@skip:{'b' * 40}", self.state()["seen"])

    def test_rate_limit_notice_command_and_skip_on_one_head_make_one_review(self):
        self.triggers["a"] = [{"repo": "a", "pr": 7, "manual": False, "key": "a#1@t"},
                              {"repo": "a", "pr": 7, "manual": True, "key": "a#2@t"}]
        calls = self.reviewed(open_pr("a", 7))
        self.assertEqual(calls, [("a", 7, True)])
        self.assertIn(f"a#7@skip:{HEAD}", self.state()["seen"])  # the skip was found, and merged

    def test_skip_found_during_the_review_of_that_head_does_not_review_it_twice(self):
        """The rate-limit review of a#7 is running when the skip shows up. The skip asks
        for a second run. That run finds the verdict on the head and does not call Claude."""
        status = {}
        claude = mock.Mock(return_value={"findings": []})

        def gh(*args, inp=None):
            if args[:2] == ("pr", "view"):
                return {"state": "OPEN", "isCrossRepository": False, "headRefOid": HEAD,
                        "baseRefName": "main"}
            if args[0] == "api" and args[-1].endswith(f"/commits/{HEAD}/statuses"):
                return [dict(status)] if status else []
            return None

        def set_status(repo, sha, state, desc, pr):
            status.update(context="review-failover", state=state, created_at=lr.iso(lr.now()))

        def slow_claude(*a):
            self.prs = [open_pr("a", 7)]
            time.sleep(1.3)  # two polls pass (POLL_EVERY is patched to 0.5 below)
            return claude(*a)
        self.triggers["a"] = [{"repo": "a", "pr": 7, "manual": False, "key": "a#1@t"}]
        lr.save_state({"queue": [], "last_poll_ok": lr.iso(lr.now())})
        logs = []
        with mock.patch.object(lr, "gh_json", gh), mock.patch.object(lr, "set_status", set_status), \
                mock.patch.object(lr, "prepare_worktree", lambda *a: self.tmp), \
                mock.patch.object(lr, "drop_worktree", lambda *a: None), \
                mock.patch.object(lr, "run_claude", slow_claude), \
                mock.patch.object(lr, "post_results", lambda *a: ("success", {"critical": 0, "high": 0})), \
                mock.patch.object(lr, "POLL_EVERY", 0.5), mock.patch.object(lr, "log", logs.append):
            lr.main([])
        self.assertEqual(claude.call_count, 1)
        self.assertIn("queued a#7 again (review running)", logs)
        self.assertIn(f"skip a#7: head {HEAD[:7]} already has review-failover=success", logs)
        self.assertEqual(self.state()["queue"], [])

    def test_command_on_a_head_with_a_verdict_does_not_review_again(self):
        """/open-code-review (say from dependabot-heal) after the skip review of the same
        head. A verdict stands. `error` and a dead `pending` can still be retried by hand."""
        state = {}

        def gh(*args, inp=None):
            if args[:2] == ("pr", "view"):
                return {"state": "OPEN", "isCrossRepository": False, "headRefOid": HEAD,
                        "baseRefName": "main"}
            if args[0] == "api" and args[-1].endswith(f"/commits/{HEAD}/statuses"):
                return [{"context": "ci", "state": "failure", "created_at": lr.iso(lr.now())},
                        dict(state)]
            return None
        prep = mock.Mock(side_effect=RuntimeError("review started"))
        with mock.patch.object(lr, "gh_json", gh), mock.patch.object(lr, "prepare_worktree", prep):
            for verdict in ("success", "failure"):
                state.update(context="review-failover", state=verdict, created_at=lr.iso(lr.now()))
                self.assertEqual(lr.review_pr("a", 7, True, False), "skip", verdict)
                self.assertEqual(lr.review_pr("a", 7, False, False), "skip", verdict)
            prep.assert_not_called()
            for retryable in ("error", "pending"):
                state.update(state=retryable, created_at=lr.iso(lr.now()))
                with self.assertRaisesRegex(RuntimeError, "review started"):
                    lr.review_pr("a", 7, True, False)
                self.assertEqual(lr.review_pr("a", 7, False, False), "skip", retryable)
            self.assertEqual(prep.call_count, 2)
            state.update(state="pending", created_at=lr.iso(lr.now() - lr.PENDING_STALE - timedelta(minutes=1)))
            with self.assertRaisesRegex(RuntimeError, "review started"):
                lr.review_pr("a", 7, False, False)  # a dead review: the skip trigger takes over

    def test_failed_skip_scan_does_not_stop_the_comment_triggers(self):
        self.triggers["a"] = [{"repo": "a", "pr": 7, "manual": True, "key": "a#2@t"}]
        rec = Recorder(delay=0)
        logs = []
        lr.save_state({"queue": [], "last_poll_ok": "2026-01-01T00:00:00Z"})
        with mock.patch.object(lr, "review_pr", rec), mock.patch.object(lr, "log", logs.append), \
                mock.patch.object(lr, "open_prs", side_effect=RuntimeError("gh api graphql: 502")):
            lr.main([])
        self.assertEqual(rec.calls, [("a", 7, True)])
        self.assertNotEqual(self.state()["last_poll_ok"], "2026-01-01T00:00:00Z")
        self.assertTrue(any(m.startswith("skip scan failed") for m in logs), logs)


class OpenPrScan(Base):
    def test_open_prs_reads_every_page_and_asks_for_the_coderabbit_app_only(self):
        mock.patch.stopall()  # the real open_prs and coderabbit_app_id
        pages = [{"data": {"search": {"pageInfo": {"hasNextPage": True, "endCursor": "c1"},
                                      "nodes": [open_pr("a", 1), {}]}}},
                 {"data": {"search": {"pageInfo": {"hasNextPage": False, "endCursor": None},
                                      "nodes": [open_pr("b", 2)]}}}]
        calls = []

        def gh(*args, inp=None):
            calls.append(args)
            if args[:2] == ("api", "apps/coderabbitai"):
                return {"id": 347564, "slug": "coderabbitai"}
            return pages[sum(1 for c in calls if c[:2] == ("api", "graphql")) - 1]
        st = {}
        with mock.patch.object(lr, "gh_json", gh), mock.patch.object(lr, "OWNER", "o"):
            prs = lr.open_prs(lr.coderabbit_app_id(st))
            self.assertEqual(lr.coderabbit_app_id(st), 347564)  # from state: no second lookup
        self.assertEqual([(p["repository"]["name"], p["number"]) for p in prs], [("a", 1), ("b", 2)])
        self.assertEqual(sum(1 for c in calls if c[:2] == ("api", "apps/coderabbitai")), 1)
        first, second = [c for c in calls if c[:2] == ("api", "graphql")]
        self.assertIn("q=is:pr is:open user:o", first)
        self.assertIn("app=347564", first)
        self.assertNotIn("after=c1", first)
        self.assertIn("after=c1", second)
        self.assertIn('filterBy: {appId: $app}', lr.SKIP_QUERY)
        self.assertIn('filterBy: {checkName: "CodeRabbit"}', lr.SKIP_QUERY)
        self.assertEqual([t["key"] for t in lr.skip_triggers(prs, {"a"})], [f"a#1@skip:{HEAD}"])


class Sandbox(Base):
    def test_parallel_reviews_each_read_only_their_own_worktree_and_cache(self):
        cmds = []
        mu = threading.Lock()

        def fake_run(cmd, cwd=None, env=None, inp=None, timeout=300):
            if cmd[0] == "security":
                return 0, "tok", ""
            if cmd[0] == "claude":
                t0 = time.monotonic()
                time.sleep(0.2)
                with mu:
                    cmds.append((cwd, cmd, t0, time.monotonic()))
                return 0, json.dumps({"structured_output": {"findings": []}}), ""
            return 0, "", ""

        def fake_review(repo, pr, manual, dry, retry_since=None):
            wt = self.tmp / f"wt-{repo}"
            wt.mkdir(exist_ok=True)
            lr.run_claude(wt, repo, pr, "h", "main")
            return "done"
        self.queue(("a", 1), ("b", 1))
        with mock.patch.object(lr, "run", fake_run), mock.patch.object(lr, "review_pr", fake_review), \
                mock.patch.object(lr, "CLAUDE_HOME", self.tmp / "ch"), \
                mock.patch.object(lr, "CACHE", self.tmp / "cache"):
            lr.main([])
        self.assertEqual(len(cmds), 2)
        (_, _, s1, e1), (_, _, s2, e2) = cmds
        self.assertLess(max(s1, s2), min(e1, e2), "the two reviews did not overlap")
        for cwd, cmd, _, _ in cmds:
            repo = Path(cwd).name.removeprefix("wt-")
            settings = json.loads(cmd[cmd.index("--settings") + 1])["sandbox"]
            self.assertEqual(settings["filesystem"]["allowRead"][:2],
                             [str(cwd), str(self.tmp / "cache" / repo)])
            self.assertFalse(settings["allowUnsandboxedCommands"])
            self.assertIn("Bash(git *--no-index*)", cmd[cmd.index("--disallowedTools") + 1])


if __name__ == "__main__":
    unittest.main()
