import unittest

from kanban_ui.autopilot.sync import (
    MARKER,
    Snapshot,
    ci_state,
    extract_question,
    plan_card,
    relay_text,
    worker_state,
)

T0 = "2026-12-06T18:00:00+00:00"
T1 = "2026-12-06T18:01:00+00:00"
T2 = "2026-12-06T18:02:00+00:00"
T3 = "2026-12-06T18:03:00+00:00"
T4 = "2026-12-06T18:04:00+00:00"
EMPTY = {"pushed": None, "q_key": None, "q_at": None, "relayed": [],
         "delivered": False, "last_state": None}


def snap(**kw):
    base = dict(card_id="T-1", card_status="in_progress", archived=False,
                worktree="/w/feat-x", state="working", question=None,
                pr_url=None, pr_number=None, ci="none", history=[])
    base.update(kw)
    return Snapshot(**base)


def row(id, ts, actor="user", action="comment", comment="hi"):
    return {"id": id, "ts": ts, "actor": actor, "action": action, "comment": comment}


class CoreTests(unittest.TestCase):
    def test_extract_question(self):
        self.assertEqual(
            extract_question("Done.\nQUESTION FOR HUMAN: Keep 1.234?\nA) yes\nB) no"),
            "Keep 1.234?\nA) yes\nB) no")
        self.assertIsNone(extract_question("nothing"))
        self.assertIsNone(extract_question(None))

    def test_worker_state(self):
        q = "x\n" + MARKER + " x"
        cases = [
            ((None, None), "gone"),
            (({"state": "idle"}, q), "question"),
            (({"state": "review"}, q), "question"),
            (({"state": "idle"}, "done"), "idle"),
            (({"state": "review"}, "done"), "idle"),
            (({"state": "working"}, None), "working"),
            (({"state": "awaiting_approval"}, None), "approval"),
            (({"state": "needs_permission"}, None), "approval"),
            (({"state": "zzz"}, None), "unknown"),
        ]
        for args, want in cases:
            self.assertEqual(worker_state(*args), want, args)

    def test_ci_state(self):
        self.assertEqual(ci_state([]), "none")
        self.assertEqual(ci_state(None), "none")
        self.assertEqual(ci_state([{"conclusion": "SUCCESS"}, {"conclusion": "SKIPPED"}]), "success")
        self.assertEqual(ci_state([{"status": "IN_PROGRESS"}]), "pending")
        self.assertEqual(ci_state([{"conclusion": "SUCCESS"}, {"conclusion": "FAILURE"}]), "failure")
        self.assertEqual(ci_state([{"state": "PENDING"}]), "pending")

    def test_put_only_on_change(self):
        a = plan_card(snap(), dict(EMPTY), T0)
        self.assertIsNotNone(a.put)
        self.assertEqual(a.put["worktree"], "feat-x")
        b = plan_card(snap(), a.memo, T1)
        self.assertIsNone(b.put)

    def test_heartbeat_repush_after_two_minutes(self):
        a = plan_card(snap(), dict(EMPTY), T0)
        self.assertEqual(a.memo["pushed_at"], T0)
        old = dict(a.memo, pushed_at="2026-12-06T18:07:50+00:00")  # 130 s ago
        now = "2026-12-06T18:10:00+00:00"
        self.assertIsNotNone(plan_card(snap(), old, now).put)
        fresh = dict(a.memo, pushed_at="2026-12-06T18:09:30+00:00")  # 30 s ago
        self.assertIsNone(plan_card(snap(), fresh, now).put)

    def test_new_question_posts_comment_once(self):
        s = snap(state="question", question="Keep 1.234?")
        a = plan_card(s, dict(EMPTY), T0)
        self.assertEqual(len(a.comments), 1)
        self.assertTrue(a.comments[0].startswith("❓ Worker asks: "))
        self.assertEqual(a.put["detail"], "Keep 1.234?")
        b = plan_card(s, a.memo, T1)
        self.assertEqual(b.comments, [])

    def test_relay_joins_and_never_repeats(self):
        s = snap(state="question", question="Q?")
        a = plan_card(s, dict(EMPTY), T0)
        hist = [
            row(1, T1, comment="first"),
            row(2, T1, actor="user", action="move", comment="moved"),
            row(3, T2, comment="second"),
            row(4, T2, actor="claude:x", comment="agent"),
            row(0, T0, comment="before"),
        ]
        b = plan_card(snap(state="question", question="Q?", history=hist), a.memo, T3)
        self.assertEqual(
            b.send,
            "Answer from the human (via the board) to your question: first\n\nsecond")
        self.assertEqual(sorted(b.memo["relayed"]), [1, 3])
        self.assertTrue(b.memo["delivered"])
        hist.append(row(5, T3, comment="third"))
        c = plan_card(snap(state="question", question="Q?", history=hist), b.memo, T4)
        self.assertIsNone(c.send)

    def test_relay_text_compares_parsed_times(self):
        memo = dict(EMPTY, q_key="k", q_at="2026-12-06T18:00:00+00:00")
        hist = [row(1, "2026-12-06T19:00:00+01:00", comment="same instant")]
        self.assertEqual(relay_text(snap(history=hist), memo), (None, []))
        hist = [row(2, "2026-12-06T19:00:01+01:00", comment="later")]
        self.assertEqual(relay_text(snap(history=hist), memo), ("later", [2]))

    def test_same_question_new_episode_posts_again(self):
        q = snap(state="question", question="Q?")
        a = plan_card(q, dict(EMPTY), T0)
        b = plan_card(snap(state="working"), a.memo, T1)
        self.assertIsNone(b.memo["q_key"])
        c = plan_card(snap(state="question", question="Q?"), b.memo, T2)
        self.assertEqual(len(c.comments), 1)
        self.assertIsNone(c.send)
        d = plan_card(snap(state="question", question="Q?",
                           history=[row(7, T3, comment="ans")]), c.memo, T4)
        self.assertEqual(d.send, "Answer from the human (via the board) to your question: ans")

    def test_closed_card_status_deleted(self):
        a = plan_card(snap(), dict(EMPTY), T0)
        b = plan_card(snap(card_status="done"), a.memo, T1)
        self.assertTrue(b.delete)
        self.assertIsNone(b.put)
        self.assertEqual(b.memo, EMPTY)
        c = plan_card(snap(archived=True), dict(EMPTY), T1)
        self.assertFalse(c.delete)
        d = plan_card(snap(card_status="testing", state="gone", ci="success"), dict(EMPTY), T0)
        self.assertEqual((d.put["state"], d.put["ci"]), ("gone", "success"))

    def test_notify_on_entering_only(self):
        a = plan_card(snap(state="working"), dict(EMPTY), T0)
        self.assertIsNone(a.notify)
        b = plan_card(snap(state="question", question="Q?"), a.memo, T1)
        self.assertEqual(b.notify, "T-1: worker asks a question")
        c = plan_card(snap(state="question", question="Q?"), b.memo, T2)
        self.assertIsNone(c.notify)
        d = plan_card(snap(state="approval"), c.memo, T3)
        self.assertEqual(d.notify, "T-1: worker needs approval")

    def test_long_question_detail_capped(self):
        q = "x" * 5000
        a = plan_card(snap(state="question", question=q), dict(EMPTY), T0)
        self.assertLessEqual(len(a.put["detail"]), 2000)
        self.assertIn(q, a.comments[0])

    def test_input_memo_not_mutated(self):
        m = dict(EMPTY, relayed=[])
        plan_card(snap(state="question", question="Q?"), m, T0)
        self.assertEqual(m, EMPTY)


if __name__ == "__main__":
    unittest.main()


# ---- runner tests (fake adapters) ----
import json
import os
import tempfile
from unittest import mock

from kanban_ui.autopilot import sync as kanban_sync
from kanban_ui.autopilot.sync import run_once

NOW = "2026-12-06T18:10:00+00:00"
QTEXT = "Done.\nQUESTION FOR HUMAN: Keep it?"


class FakeBoard:
    def __init__(self, cards=None, history=None, fail=()):
        self.cards = cards or {}
        self.hist = history or {}
        self.fail = set(fail)
        self.puts, self.deletes, self.comments = [], [], []

    def task(self, cid):
        if cid in self.fail:
            raise RuntimeError("boom")
        return self.cards.get(cid, {"status": "in_progress", "archived_at": None, "links": []})

    def history(self, cid):
        return self.hist.get(cid, [])

    def put_status(self, cid, status):
        self.puts.append((cid, status))

    def delete_status(self, cid):
        self.deletes.append(cid)

    def comment(self, cid, text):
        self.comments.append((cid, text))


class FakeSe:
    def __init__(self, states=None, texts=None):
        # states/texts: list consumed per call, last value sticks
        self.states = list(states or ["idle"])
        self.texts = list(texts or [QTEXT])
        self.sent = []

    def _pop(self, lst):
        return lst.pop(0) if len(lst) > 1 else lst[0]

    def agent(self, worktree, target):
        s = self._pop(self.states)
        return None if s is None else {"state": s, "stable_target_id": target}

    def last_text(self, worktree, target_id):
        return self._pop(self.texts)

    def send(self, worktree, target_id, text):
        self.sent.append(text)
        return True


class FakeGh:
    def __init__(self):
        self.calls = []
        self.branch_url = None

    def pr(self, url):
        self.calls.append(("pr", url))
        return (7, [{"conclusion": "SUCCESS"}])

    def pr_for_branch(self, worktree, branch):
        self.calls.append(("branch", worktree, branch))
        return self.branch_url


class RunnerBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.memo_path = os.path.join(self.dir, "sync-state.json")
        self.cfg = {"state_dir": self.dir}
        self.notes = []

    def write_state(self, entries, slug="p"):
        with open(os.path.join(self.dir, slug + "-main-agent-state.json"), "w") as f:
            json.dump(entries, f)

    def run_it(self, board, se, gh=None):
        return run_once(self.cfg, board, se, gh or FakeGh(), self.memo_path, NOW,
                        notify=self.notes.append)

    def memo(self):
        with open(self.memo_path) as f:
            return json.load(f)


ENTRY = {"worktree": "/w/feat-x", "target": "terminal:abc"}
HIST = [{"id": 5, "ts": "2026-12-06T18:11:00+00:00", "actor": "user",
         "action": "comment", "comment": "yes keep"}]


class RelayTests(RunnerBase):
    def prime(self, board, se):
        """Run once to post the question, so a later run can relay the human answer."""
        self.write_state({"T-1": ENTRY})
        self.run_it(board, se)

    def test_relay_rechecks_before_send(self):
        for states, texts in [(["idle", "working"], [QTEXT, QTEXT]),
                              (["idle", "idle"], [QTEXT, "x\nQUESTION FOR HUMAN: other?"])]:
            if os.path.exists(self.memo_path):
                os.remove(self.memo_path)
            board = FakeBoard()
            se = FakeSe(["idle"], [QTEXT])
            self.prime(board, se)
            board.hist["T-1"] = HIST
            board.comments.clear()
            se2 = FakeSe(states, texts)
            self.run_it(board, se2)
            self.assertEqual(se2.sent, [])
            self.assertEqual(board.comments,
                             [("T-1", "not delivered: the worker is no longer waiting")])
            self.assertEqual(self.memo()["T-1"]["relayed"], [5])

    def test_relay_sends_when_recheck_passes(self):
        board = FakeBoard()
        self.prime(board, FakeSe(["idle"], [QTEXT]))
        board.hist["T-1"] = HIST
        board.comments.clear()
        se = FakeSe(["idle"], [QTEXT])
        self.run_it(board, se)
        self.assertEqual(len(se.sent), 1)
        self.assertIn("yes keep", se.sent[0])
        self.assertEqual(board.comments, [("T-1", "↪ sent to the worker")])


class RunnerTests(RunnerBase):
    def test_gh_failure_keeps_last_ci_and_still_relays(self):
        self.write_state({"T-1": dict(ENTRY, pr="https://github.com/o/r/pull/7")})
        board = FakeBoard()
        self.run_it(board, FakeSe(["idle"], [QTEXT]))
        self.assertEqual(board.puts[-1][1]["ci"], "success")
        board.hist["T-1"] = HIST
        board.comments.clear()
        gh = FakeGh()
        gh.pr = mock.Mock(side_effect=RuntimeError("gh down"))
        memo = self.memo()
        memo["T-1"]["pushed_at"] = "2026-12-06T17:00:00+00:00"  # force a heartbeat PUT
        with open(self.memo_path, "w") as f:
            json.dump(memo, f)
        se = FakeSe(["idle"], [QTEXT])
        board.puts.clear()
        self.run_it(board, se, gh)
        self.assertEqual((board.puts[-1][1]["ci"], board.puts[-1][1]["pr_number"]), ("success", 7))
        self.assertEqual(len(se.sent), 1)
        self.assertEqual(self.memo()["T-1"]["ci"], "success")

    def test_non_github_pr_link_ignored(self):
        bad = ["-evil", "https://x/pr/2", "https://github.com/o/r/pull/7/files", "http://github.com/o/r/pull/7"]
        for v in bad:
            self.write_state({"T-1": {"worktree": "/w/a", "pr": v}})
            gh = FakeGh()
            board = FakeBoard({"T-1": {"status": "in_progress", "archived_at": None,
                                       "links": [{"type": "pr", "value": v}]}})
            self.run_it(board, FakeSe(["working"], ["x"]), gh)
            self.assertEqual(gh.calls, [], v)
            self.assertIsNone(board.puts[-1][1]["pr_url"])
            os.remove(self.memo_path)

    def test_same_question_reasked_after_answer_is_new_episode(self):
        self.write_state({"T-1": ENTRY})
        board = FakeBoard()
        self.run_it(board, FakeSe(["idle"], [QTEXT]))
        board.hist["T-1"] = HIST
        se = FakeSe(["idle"], [QTEXT])
        self.run_it(board, se)
        self.assertEqual(len(se.sent), 1)
        board.comments.clear()
        again = "Not sure I follow.\nQUESTION FOR HUMAN: Keep it?"
        se2 = FakeSe(["idle"], [again])
        run_once(self.cfg, board, se2, FakeGh(), self.memo_path, "2026-12-06T18:20:00+00:00",
                 notify=self.notes.append)
        self.assertEqual(len([t for _, t in board.comments if t.startswith("\u2753")]), 1)
        self.assertEqual(se2.sent, [])
        board.hist["T-1"] = HIST + [{"id": 6, "ts": "2026-12-06T18:25:00+00:00", "actor": "user",
                                     "action": "comment", "comment": "yes, keep it"}]
        se3 = FakeSe(["idle"], [again])
        run_once(self.cfg, board, se3, FakeGh(), self.memo_path, "2026-12-06T18:30:00+00:00",
                 notify=self.notes.append)
        self.assertEqual(len(se3.sent), 1)
        self.assertIn("yes, keep it", se3.sent[0])

    def test_one_card_error_does_not_stop_others(self):
        self.write_state({"T-1": ENTRY, "T-2": {"worktree": "/w/two"}})
        board = FakeBoard(fail={"T-1"})
        n = self.run_it(board, FakeSe(["working"], ["x"]))
        self.assertEqual([c for c, _ in board.puts], ["T-2"])
        self.assertEqual(n, 1)
        self.assertNotIn("T-1", self.memo())

    def test_se_error_skips_card_but_not_found_is_gone(self):
        self.write_state({"T-1": ENTRY})
        se = FakeSe(["working"])
        se.agent = mock.Mock(side_effect=RuntimeError("timeout"))
        board = FakeBoard()
        self.run_it(board, se)
        self.assertEqual(board.puts, [])
        board2 = FakeBoard()
        self.run_it(board2, FakeSe([None]))
        self.assertEqual(board2.puts[0][1]["state"], "gone")

    def test_pr_source_order(self):
        gh = FakeGh()
        gh.branch_url = "https://github.com/o/r/pull/3"
        links = [{"type": "pr", "value": "https://github.com/o/r/pull/2"}]
        cases = [
            ({"worktree": "/w/a", "pr": "https://github.com/o/r/pull/1", "branch": "b"}, links, "https://github.com/o/r/pull/1"),
            ({"worktree": "/w/a", "branch": "b"}, links, "https://github.com/o/r/pull/2"),
            ({"worktree": "/w/a", "branch": "b"}, [], "https://github.com/o/r/pull/3"),
        ]
        for entry, lnk, want in cases:
            self.write_state({"T-1": entry})
            board = FakeBoard({"T-1": {"status": "in_progress", "archived_at": None, "links": lnk}})
            gh.calls.clear()
            self.run_it(board, FakeSe(["working"], ["x"]), gh)
            self.assertEqual(board.puts[-1][1]["pr_url"], want)
            self.assertEqual(board.puts[-1][1]["ci"], "success")
            self.assertEqual(board.puts[-1][1]["pr_number"], 7)
            os.remove(self.memo_path)

    def test_closed_card_without_push_is_skipped(self):
        self.write_state({"T-1": ENTRY})
        board = FakeBoard({"T-1": {"status": "done", "archived_at": None, "links": []}})
        se = FakeSe(["working"])
        se.agent = mock.Mock()
        self.run_it(board, se)
        self.assertEqual((board.puts, board.deletes), ([], []))
        se.agent.assert_not_called()

    def test_closed_card_with_push_deletes(self):
        self.write_state({"T-1": ENTRY})
        board = FakeBoard()
        self.run_it(board, FakeSe(["working"], ["x"]))
        board.cards["T-1"] = {"status": "done", "archived_at": None, "links": []}
        self.run_it(board, FakeSe(["working"]))
        self.assertEqual(board.deletes, ["T-1"])

    def test_memo_written_atomically(self):
        self.write_state({"T-1": ENTRY, "T-2": {"worktree": "/w/two"}})
        board = FakeBoard()
        real = os.replace
        calls = []

        def crash(src, dst):
            calls.append((src, dst))
            if len(calls) == 2:
                raise KeyboardInterrupt("crash")
            real(src, dst)

        with mock.patch.object(kanban_sync.os, "replace", crash):
            with self.assertRaises(KeyboardInterrupt):
                self.run_it(board, FakeSe(["working"], ["x"]))
        self.assertTrue(all(dst == self.memo_path and src != dst for src, dst in calls))
        self.assertEqual(list(self.memo()), ["T-1"])  # complete JSON, first card only


class FailingBoard(FakeBoard):
    def __init__(self, *a, fail_comment=0, fail_put=0, **kw):
        super().__init__(*a, **kw)
        self.fail_comment, self.fail_put = fail_comment, fail_put

    def comment(self, cid, text):
        if self.fail_comment:
            self.fail_comment -= 1
            raise RuntimeError("comment boom")
        super().comment(cid, text)

    def put_status(self, cid, status):
        if self.fail_put:
            self.fail_put -= 1
            raise RuntimeError("put boom")
        super().put_status(cid, status)


class CheckpointTests(RunnerBase):
    def test_send_then_board_failure_does_not_resend(self):
        self.write_state({"T-1": ENTRY})
        board = FailingBoard()
        self.run_it(board, FakeSe(["idle"], [QTEXT]))
        board.hist["T-1"] = HIST
        board.fail_comment = 1
        se = FakeSe(["idle"], [QTEXT])
        self.run_it(board, se)
        self.assertEqual(len(se.sent), 1)
        se2 = FakeSe(["idle"], [QTEXT])
        self.run_it(board, se2)
        self.assertEqual(se2.sent, [])

    def test_question_comment_not_reposted_after_failure(self):
        self.write_state({"T-1": ENTRY})
        board = FailingBoard(fail_put=1)
        se = FakeSe(["idle"], [QTEXT])
        self.run_it(board, se)
        self.run_it(board, se)
        self.run_it(board, se)
        asks = [t for _, t in board.comments if t.startswith("\u2753")]
        self.assertEqual(len(asks), 1)

    def test_comment_posted_then_later_failure_not_reposted(self):
        self.write_state({"T-1": ENTRY})
        board = FailingBoard()
        board.hist["T-1"] = HIST
        se = FakeSe(["idle"], [QTEXT])
        se.send = mock.Mock(side_effect=RuntimeError("send boom"))
        self.run_it(board, se)  # posts the question, then send fails
        self.run_it(board, FakeSe(["idle"], [QTEXT]))
        asks = [t for _, t in board.comments if t.startswith("\u2753")]
        self.assertEqual(len(asks), 1)


class ProbeTests(unittest.TestCase):
    def run_probe(self, **kw):
        with mock.patch.object(kanban_sync.subprocess, "run", **kw):
            return kanban_sync.Se().probe("/w")

    def test_probe_ok_on_not_found_and_success(self):
        for out in ('{"kind":"cli_error","error":{"code":"not_found"}}', '{"kind":"agents"}'):
            r = mock.Mock(stdout=out, stderr="", returncode=1)
            self.assertTrue(self.run_probe(return_value=r))

    def test_probe_fails_when_unrunnable_or_not_json(self):
        with self.assertRaises(RuntimeError):
            self.run_probe(return_value=mock.Mock(stdout="oops", stderr="x", returncode=1))
        with self.assertRaises(FileNotFoundError):
            self.run_probe(side_effect=FileNotFoundError())
        with self.assertRaises(kanban_sync.subprocess.TimeoutExpired):
            self.run_probe(side_effect=kanban_sync.subprocess.TimeoutExpired("se", 20))


class _both:
    def __init__(self, *patches):
        self.patches = patches

    def __enter__(self):
        for p in self.patches:
            p.__enter__()

    def __exit__(self, *exc):
        for p in reversed(self.patches):
            p.__exit__(*exc)


class RunSyncErrors(unittest.TestCase):
    def _patch(self, probe_exc=None, once_exc=None):
        from unittest import mock

        from kanban_ui.autopilot import sync as S

        class FakeSe:
            def probe(self, root):
                if probe_exc:
                    raise probe_exc

        def once(*a, **k):
            if once_exc:
                raise once_exc
            return 2

        from kanban_ui.autopilot import slots
        stack = mock.patch.multiple(
            S, Se=FakeSe, Gh=lambda: None, Board=lambda b: FakeBoard(), run_once=once,
            config=mock.MagicMock(), urllib=mock.MagicMock())
        return _both(stack, mock.patch.object(slots, "release_finished", lambda task, state_dir: []))

    def test_probe_failure_is_not_reachable(self):
        from kanban_ui.autopilot.sync import run_sync
        with self._patch(probe_exc=OSError("down")):
            self.assertTrue(run_sync().startswith("skip: board or super.engineering not reachable"))

    def test_run_once_failure_is_error(self):
        from kanban_ui.autopilot.sync import run_sync
        with self._patch(once_exc=ValueError("boom")):
            self.assertEqual(run_sync(), "error: ValueError: boom")

    def test_success(self):
        from kanban_ui.autopilot.sync import run_sync
        with self._patch():
            self.assertEqual(run_sync(), "synced 2 card(s)")


# ---- slot reconciliation (MAIN_AGENT.md step 2, done by the sync) ----
from kanban_ui.autopilot import slots as kanban_slots

PR = [{"type": "pr", "value": "https://github.com/o/r/pull/9"}]


class ReconcileTests(RunnerBase):
    def state(self, slug="p"):
        with open(os.path.join(self.dir, slug + "-main-agent-state.json")) as f:
            return json.load(f)

    def test_finished_cards_release_their_slots(self):
        self.write_state({
            "T-1": dict(ENTRY, state="running"),           # testing with PR -> done
            "T-2": {"label": "T-2", "state": "running"},   # blocked -> blocked (no worktree needed)
            "T-3": dict(ENTRY, state="running"),           # uat -> done
            "T-4": dict(ENTRY, state="running"),           # done -> done
            "T-5": dict(ENTRY, state="running"),           # cancelled -> done
        })
        self.write_state({"T-9": dict(ENTRY, state="running")}, slug="q")  # merged: done -> done
        board = FakeBoard({
            "T-1": {"status": "testing", "links": PR},
            "T-2": {"status": "blocked", "links": []},
            "T-3": {"status": "uat", "links": []},
            "T-4": {"status": "done", "links": []},
            "T-5": {"status": "cancelled", "links": []},
            "T-9": {"status": "done", "links": PR},
        })
        got = kanban_slots.release_finished(board.task, self.dir)
        self.assertEqual(sorted(got), [("p", "T-1", "done"), ("p", "T-2", "blocked"), ("p", "T-3", "done"),
                                       ("p", "T-4", "done"), ("p", "T-5", "done"), ("q", "T-9", "done")])
        st = self.state()
        self.assertEqual({k: v["state"] for k, v in st.items()},
                         {"T-1": "done", "T-2": "blocked", "T-3": "done", "T-4": "done", "T-5": "done"})
        self.assertEqual(st["T-1"]["released_by"], "kanban-sync")
        self.assertRegex(st["T-1"]["ended"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(st["T-1"]["worktree"], ENTRY["worktree"])  # the rest of the entry is kept
        self.assertEqual(self.state("q")["T-9"]["state"], "done")
        self.assertEqual(kanban_slots.release_finished(board.task, self.dir), [])  # idempotent

    def test_unfinished_cards_keep_their_slots(self):
        entries = {
            "T-1": dict(ENTRY, state="running"),  # testing without a PR link: worker still on it
            "T-2": dict(ENTRY, state="running"),  # in_progress
            "T-3": dict(ENTRY, state="running"),  # analyst
            "T-4": dict(ENTRY, state="running"),  # approved: kanban-main claims before it moves the card
            "T-5": dict(ENTRY, state="running"),  # board error: keep the slot
            "T-6": dict(ENTRY, state="done"),     # already released
        }
        self.write_state(entries)
        board = FakeBoard({
            "T-1": {"status": "testing", "links": [{"type": "doc", "value": "x"}]},
            "T-2": {"status": "in_progress", "links": []},
            "T-3": {"status": "analyst", "links": []},
            "T-4": {"status": "approved", "links": []},
            "T-6": {"status": "done", "links": []},
        }, fail=["T-5"])
        self.assertEqual(kanban_slots.release_finished(board.task, self.dir), [])
        self.assertEqual(self.state(), entries)

    def test_release_rechecks_under_the_lock(self):
        # kanban-main released (or dropped) the entry while the sync was reading the board
        self.write_state({"T-1": dict(ENTRY, state="running"), "T-2": dict(ENTRY, state="running")})

        def task(cid):
            if cid == "T-2":
                self.write_state({"T-1": dict(ENTRY, state="blocked")})
            return {"status": "done", "links": []}

        self.assertEqual(kanban_slots.release_finished(task, self.dir), [])
        self.assertEqual(self.state(), {"T-1": dict(ENTRY, state="blocked")})

    def test_run_sync_reports_released_slots(self):
        import kanban_ui.autopilot.sync as S
        class ProbeSe:
            def probe(self, root):
                return True

        with mock.patch.multiple(
                S, Se=ProbeSe, Gh=lambda: None, Board=lambda b: FakeBoard(), run_once=lambda *a, **k: 1,
                config=mock.MagicMock(), urllib=mock.MagicMock()), \
                mock.patch.object(kanban_slots, "release_finished",
                                  lambda task, state_dir: [("p", "T-1", "done"), ("q", "T-2", "blocked")]):
            self.assertEqual(S.run_sync(), "synced 1 card(s); released T-1 (done), T-2 (blocked)")


def _se_with(agents):
    se = kanban_sync.Se()
    se._run = lambda *a: {"response": {"agents": agents}}
    return se


def _ag(tid, provider="claude", state="idle"):
    return {"stable_target_id": tid, "provider_key": provider, "state": state}


class SeAgentMatchTests(unittest.TestCase):
    def test_stale_target_falls_back_to_the_only_claude_agent(self):
        se = _se_with([_ag("terminal:new"), _ag("terminal:sh", provider="shell")])
        self.assertEqual(se.agent("/w", "terminal:old")["stable_target_id"], "terminal:new")

    def test_stale_target_with_two_claude_agents_is_none(self):
        se = _se_with([_ag("terminal:a"), _ag("terminal:b")])
        self.assertIsNone(se.agent("/w", "terminal:old"))

    def test_stale_target_with_no_agents_is_none(self):
        self.assertIsNone(_se_with([]).agent("/w", "terminal:old"))
        self.assertIsNone(_se_with([_ag("terminal:sh", provider="shell")]).agent("/w", "terminal:old"))

    def test_exact_match_wins_among_several_agents(self):
        se = _se_with([_ag("terminal:a"), _ag("terminal:old"), _ag("terminal:b")])
        self.assertEqual(se.agent("/w", "terminal:old")["stable_target_id"], "terminal:old")

    def test_no_target_keeps_first_claude_agent(self):
        se = _se_with([_ag("terminal:sh", provider="shell"), _ag("terminal:a"), _ag("terminal:b")])
        self.assertEqual(se.agent("/w", None)["stable_target_id"], "terminal:a")


class RefoundSe(FakeSe):
    """Worker resumed after a restart: it only answers to the new id."""

    def __init__(self, new_id, texts=None):
        super().__init__(["idle"], texts)
        self.new_id = new_id
        self.read_ids = []

    def agent(self, worktree, target):
        return {"state": "idle", "stable_target_id": self.new_id}

    def last_text(self, worktree, target_id):
        self.read_ids.append(target_id)
        return super().last_text(worktree, target_id)


class RefoundTests(RunnerBase):
    def state_file(self):
        with open(os.path.join(self.dir, "p-main-agent-state.json")) as f:
            return json.load(f)

    def test_relay_works_and_target_is_rewritten(self):
        entry = {"worktree": "/w/feat-x", "target": "terminal:old", "state": "running"}
        self.write_state({"T-1": entry})
        board = FakeBoard()
        self.run_it(board, RefoundSe("terminal:new"))
        self.assertEqual(self.state_file()["T-1"]["target"], "terminal:new")
        self.assertEqual(self.state_file()["T-1"]["state"], "running")
        self.assertEqual(board.puts[0][1]["state"], "question")
        board.hist["T-1"] = HIST
        board.comments.clear()
        se = RefoundSe("terminal:new")
        self.run_it(board, se)
        self.assertEqual(len(se.sent), 1)
        self.assertEqual(board.comments, [("T-1", "↪ sent to the worker")])

    def test_stale_target_relays_in_a_single_pass_too(self):
        self.write_state({"T-1": {"worktree": "/w/feat-x", "target": "terminal:old"}})
        board = FakeBoard()
        self.run_it(board, RefoundSe("terminal:new"))
        board.hist["T-1"] = HIST
        self.write_state({"T-1": {"worktree": "/w/feat-x", "target": "terminal:old"}})
        se = RefoundSe("terminal:new")
        self.run_it(board, se)
        self.assertEqual(len(se.sent), 1)
        self.assertEqual(set(se.read_ids), {"terminal:new"})

    def test_not_rewritten_when_entry_changed_meanwhile(self):
        path = os.path.join(self.dir, "p-main-agent-state.json")
        self.write_state({"T-1": {"worktree": "/w/feat-x", "target": "terminal:mine"}})
        kanban_sync._remember_target(path, self.dir, "T-1",
                                     {"worktree": "/w/feat-x", "target": "terminal:old"},
                                     "terminal:new")
        self.assertEqual(self.state_file()["T-1"]["target"], "terminal:mine")
        self.write_state({"T-1": {"worktree": "/w/other", "target": "terminal:old"}})
        kanban_sync._remember_target(path, self.dir, "T-1",
                                     {"worktree": "/w/feat-x", "target": "terminal:old"},
                                     "terminal:new")
        self.assertEqual(self.state_file()["T-1"]["target"], "terminal:old")

    def test_persist_failure_never_breaks_the_pass(self):
        self.write_state({"T-1": {"worktree": "/w/feat-x", "target": "terminal:old"}})
        board = FakeBoard()
        with mock.patch("kanban_ui.autopilot.slots.save", side_effect=OSError("disk")):
            n = self.run_it(board, RefoundSe("terminal:new"))
        self.assertEqual(n, 1)
        self.assertEqual(board.puts[0][1]["state"], "question")

    def test_matching_target_is_not_rewritten(self):
        self.write_state({"T-1": {"worktree": "/w/feat-x", "target": "terminal:abc"}})
        with mock.patch("kanban_ui.autopilot.slots.save") as save:
            self.run_it(FakeBoard(), FakeSe(["idle"], [QTEXT]))
        save.assert_not_called()
