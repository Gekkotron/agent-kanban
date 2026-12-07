"""Worktree cleanup after a finished card's slot is released, against a fake `se` binary.

The fake (KANBAN_SE_BIN) serves `workspace list --json` from ws.json, logs every call to calls.log,
drops an item from ws.json on `worktree delete`, and fails a command listed in rules.json.
"""
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

from kanban_ui.autopilot import cleanup

FAKE_SE = f"""#!{sys.executable}
import json, os, sys
d = os.environ["FAKE_SE_DIR"]
args = sys.argv[1:]
with open(os.path.join(d, "calls.log"), "a") as f:
    f.write(json.dumps(args) + "\\n")
rules = json.load(open(os.path.join(d, "rules.json")))
rule = rules.get(" ".join(args[:2]))
if rule:
    print(json.dumps({{"kind": "cli_error", "error": {{"code": "refused", "message": rule}}}}))
    sys.exit(1)
ws_path = os.path.join(d, "ws.json")
ws = json.load(open(ws_path))
if args[:2] == ["workspace", "list"]:
    print(json.dumps(ws))
    sys.exit(0)
if args[0] == "worktree" and args[1] in ("delete", "close"):
    items = ws["response"]["workspaces"][0]["sections"][0]["projects"][0]["items"]
    if not any(i["id"] == args[2] for i in items):
        print(json.dumps({{"kind": "cli_error", "error": {{"code": "not_found"}}}}))
        sys.exit(1)
    if args[1] == "delete":
        items[:] = [i for i in items if i["id"] != args[2]]
        json.dump(ws, open(ws_path, "w"))
    print(json.dumps({{"kind": "worktree_" + args[1], "response": {{"id": args[2]}}}}))
    sys.exit(0)
sys.exit(2)
"""

MERGED = {"state": "merged", "url": "https://github.com/o/r/pull/9"}
OPEN = {"state": "open", "url": "https://github.com/o/r/pull/9"}
CLEAN = {"uncommitted": 0, "unpushed": 0}


class FakeBoard:
    def __init__(self, repo, cards):
        self.repo, self.cards, self.comments = repo, cards, []
        self.fail_comment = False

    def task(self, cid):
        if cid not in self.cards:
            raise urllib.error.HTTPError("u", 404, "not found", {}, None)
        return dict({"project_id": "proj", "links": [], "archived_at": None}, **self.cards[cid])

    def projects(self):
        return [{"id": "proj", "name": "Proj", "path": self.repo},
                {"id": "other", "name": "Other", "path": self.repo + "-other"}]

    def comment(self, cid, text):
        if self.fail_comment:
            raise RuntimeError("board down")
        self.comments.append((cid, text))


class FakeGh:
    def __init__(self, state="MERGED", fail=False):
        self.state, self.fail, self.calls = state, fail, []

    def pr_state(self, url):
        self.calls.append(url)
        if self.fail:
            raise RuntimeError("gh down")
        return self.state


class CleanupBase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.dir = os.path.join(self.root, "kanban_data")
        self.se_dir = os.path.join(self.root, "se")
        self.repo = os.path.join(self.root, "repo")
        self.wts = os.path.join(self.root, "worktrees")
        for d in (self.dir, self.se_dir, self.repo, self.wts):
            os.makedirs(d)
        se = os.path.join(self.se_dir, "se")
        with open(se, "w") as f:
            f.write(FAKE_SE)
        os.chmod(se, 0o755)
        self.items = [{"id": "36:P1:main", "project_id": "P1", "worktree": "main", "path": self.repo,
                       "is_primary": True, "pr": None, "local": CLEAN},
                      # same worktree name in another project: never a match
                      {"id": "36:P2:sc-a-1", "project_id": "P2", "worktree": "sc-a-1",
                       "path": os.path.join(self.root, "elsewhere", "sc-a-1"), "is_primary": False,
                       "pr": MERGED, "local": CLEAN},
                      {"id": "36:P2:main", "project_id": "P2", "worktree": "main",
                       "path": self.repo + "-other", "is_primary": True}]
        self.rules = {}
        env = {"KANBAN_SE_BIN": se, "FAKE_SE_DIR": self.se_dir}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def worktree(self, name, pr=MERGED, local=CLEAN, register=True):
        path = os.path.join(self.wts, name)
        os.makedirs(path, exist_ok=True)
        if register:
            self.items.append({"id": f"36:P1:{name}", "project_id": "P1", "worktree": name, "path": path,
                               "is_primary": False, "pr": pr, "local": local})
        return path

    def write(self, entries, slug="proj"):
        with open(os.path.join(self.se_dir, "ws.json"), "w") as f:
            json.dump({"kind": "workspace_list", "response": {"workspaces": [
                {"sections": [{"projects": [{"items": self.items}]}]}]}}, f)
        with open(os.path.join(self.se_dir, "rules.json"), "w") as f:
            json.dump(self.rules, f)
        with open(os.path.join(self.dir, slug + "-main-agent-state.json"), "w") as f:
            json.dump(entries, f)

    def state(self, slug="proj"):
        with open(os.path.join(self.dir, slug + "-main-agent-state.json")) as f:
            return json.load(f)

    def calls(self):
        try:
            with open(os.path.join(self.se_dir, "calls.log")) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []

    def actions(self):
        return [c[:3] for c in self.calls() if c[0] == "worktree"]

    def listed(self):
        with open(os.path.join(self.se_dir, "ws.json")) as f:
            ws = json.load(f)
        return [i["id"] for i in ws["response"]["workspaces"][0]["sections"][0]["projects"][0]["items"]]

    def run_it(self, cards, gh=None):
        self.board = FakeBoard(self.repo, cards)
        return cleanup.cleanup_released(self.board, self.dir, gh or FakeGh())


class DeleteTests(CleanupBase):
    def test_done_merged_clean_is_deleted(self):
        wt = self.worktree("sc-a-1")
        self.write({"T-1": {"state": "done", "worktree": wt}})
        got = self.run_it({"T-1": {"status": "done"}})
        self.assertEqual(got, [("T-1", "sc-a-1", "deleted")])
        self.assertEqual(self.actions(), [["worktree", "delete", "36:P1:sc-a-1"]])
        self.assertFalse(any("--force" in c for c in self.calls()))
        self.assertNotIn("36:P1:sc-a-1", self.listed())  # gone from `se workspace list`
        self.assertIn("36:P2:sc-a-1", self.listed())     # the other project's namesake is kept
        self.assertEqual(self.state()["T-1"]["worktree_cleanup"], "deleted")
        self.assertEqual(self.state()["T-1"]["state"], "done")
        self.assertEqual(self.board.comments, [("T-1", "worktree sc-a-1 deleted")])

    def test_matches_a_bare_worktree_name(self):
        self.worktree("sc-a-2")
        self.write({"T-1": {"state": "done", "worktree": "sc-a-2"}})
        self.assertEqual(self.run_it({"T-1": {"status": "done"}}), [("T-1", "sc-a-2", "deleted")])

    def test_gh_decides_when_se_has_no_merged_pr(self):
        wt = self.worktree("sc-a-1", pr=None)
        self.write({"T-1": {"state": "done", "worktree": wt, "pr": "https://github.com/o/r/pull/9"}})
        gh = FakeGh("MERGED")
        self.assertEqual(self.run_it({"T-1": {"status": "done"}}, gh), [("T-1", "sc-a-1", "deleted")])
        self.assertEqual(gh.calls, ["https://github.com/o/r/pull/9"])

    def test_gh_pr_from_the_card_links(self):
        wt = self.worktree("sc-a-1", pr=OPEN)  # se may lag behind the merge
        self.write({"T-1": {"state": "done", "worktree": wt}})
        links = [{"type": "pr", "value": "https://github.com/o/r/pull/10"}]
        gh = FakeGh("MERGED")
        self.assertEqual(self.run_it({"T-1": {"status": "done", "links": links}}, gh),
                         [("T-1", "sc-a-1", "deleted")])


class CloseOnlyTests(CleanupBase):
    def check_closed(self, cards, entries, reason):
        self.write(entries)
        got = self.run_it(cards)
        self.assertEqual([r for _, _, r in got], ["closed"] * len(entries))
        self.assertTrue(all(a[1] == "close" for a in self.actions()), self.actions())
        for cid, e in entries.items():
            self.assertTrue(os.path.isdir(e["worktree"]))  # files stay on disk
            self.assertEqual(self.state()[cid]["worktree_cleanup"], "closed")
        for _, text in self.board.comments:
            self.assertRegex(text, r"^worktree sc-\S+ closed, files kept on disk: ")
            self.assertIn(reason, text)

    def test_blocked_and_cancelled_cards(self):
        a, b = self.worktree("sc-b-1"), self.worktree("sc-b-2")
        self.check_closed({"T-1": {"status": "blocked"}, "T-2": {"status": "cancelled"}},
                          {"T-1": {"state": "blocked", "worktree": a}, "T-2": {"state": "done", "worktree": b}},
                          "card ")

    def test_unmerged_pr(self):
        wt = self.worktree("sc-c-1", pr=OPEN)
        self.check_closed({"T-1": {"status": "done"}}, {"T-1": {"state": "done", "worktree": wt}},
                          "PR not merged")

    def test_no_pr_and_gh_failure(self):
        a = self.worktree("sc-c-2", pr=None)
        b = self.worktree("sc-c-3", pr=None)
        self.write({"T-1": {"state": "done", "worktree": a},
                    "T-2": {"state": "done", "worktree": b, "pr": "https://github.com/o/r/pull/9"}})
        got = self.run_it({"T-1": {"status": "done"}, "T-2": {"status": "done"}}, FakeGh(fail=True))
        self.assertEqual([r for _, _, r in got], ["closed", "closed"])

    def test_uncommitted_or_unpushed_work(self):
        a = self.worktree("sc-d-1", local={"uncommitted": 2, "unpushed": 0})
        b = self.worktree("sc-d-2", local={"uncommitted": 0, "unpushed": 1})
        c = self.worktree("sc-d-3", local=None)
        self.check_closed({"T-1": {"status": "done"}, "T-2": {"status": "done"}, "T-3": {"status": "done"}},
                          {"T-1": {"state": "done", "worktree": a}, "T-2": {"state": "done", "worktree": b},
                           "T-3": {"state": "done", "worktree": c}},
                          "uncommitted or unpushed work")

    def test_refused_delete_falls_back_to_close(self):
        wt = self.worktree("sc-e-1")
        self.rules = {"worktree delete": "dirty"}
        self.write({"T-1": {"state": "done", "worktree": wt}})
        self.assertEqual(self.run_it({"T-1": {"status": "done"}}), [("T-1", "sc-e-1", "closed")])
        self.assertEqual([a[1] for a in self.actions()], ["delete", "close"])
        self.assertIn("delete refused", self.board.comments[0][1])
        self.assertTrue(os.path.isdir(wt))


class FailureTests(CleanupBase):
    def test_se_missing(self):
        wt = self.worktree("sc-f-1")
        self.write({"T-1": {"state": "done", "worktree": wt}})
        with mock.patch.dict(os.environ, {"KANBAN_SE_BIN": os.path.join(self.root, "nope", "se")}):
            got = self.run_it({"T-1": {"status": "done"}})
        self.assertEqual(got, [("T-1", "sc-f-1", "failed")])
        self.assertEqual(self.state()["T-1"]["worktree_cleanup"], "failed")
        self.assertRegex(self.board.comments[0][1], r"^worktree sc-f-1 cleanup failed: ")
        self.assertTrue(os.path.isdir(wt))

    def test_item_not_found(self):
        wt = self.worktree("sc-f-2", register=False)  # on disk, unknown to se
        self.write({"T-1": {"state": "done", "worktree": wt}})
        self.assertEqual(self.run_it({"T-1": {"status": "done"}}), [("T-1", "sc-f-2", "failed")])
        self.assertEqual(self.actions(), [])
        self.assertIn("not found", self.board.comments[0][1])

    def test_close_refused(self):
        wt = self.worktree("sc-f-3")
        self.rules = {"worktree close": "busy"}
        self.write({"T-1": {"state": "blocked", "worktree": wt}})
        self.assertEqual(self.run_it({"T-1": {"status": "blocked"}}), [("T-1", "sc-f-3", "failed")])

    def test_already_gone_is_recorded_quietly(self):
        gone = os.path.join(self.wts, "sc-g-1")  # removed by hand: not on disk, not in se
        self.write({"T-1": {"state": "done", "worktree": gone}})
        self.assertEqual(self.run_it({"T-1": {"status": "done"}}), [("T-1", "sc-g-1", "gone")])
        self.assertEqual(self.board.comments, [])
        self.assertEqual(self.state()["T-1"]["worktree_cleanup"], "gone")

    def test_primary_worktree_never_touched(self):
        self.write({"T-1": {"state": "done", "worktree": self.repo}})
        self.assertEqual(self.run_it({"T-1": {"status": "done"}}), [("T-1", "repo", "failed")])
        self.assertEqual(self.actions(), [])

    def test_other_projects_worktree_never_touched(self):
        other = os.path.join(self.root, "elsewhere", "sc-a-1")
        os.makedirs(other)
        self.write({"T-1": {"state": "done", "worktree": other}})
        self.assertEqual(self.run_it({"T-1": {"status": "done"}}), [("T-1", "sc-a-1", "failed")])
        self.assertEqual(self.actions(), [])

    def test_deleted_card_recorded_quietly(self):
        wt = self.worktree("sc-h-1")
        self.write({"T-1": {"state": "done", "worktree": wt}})
        self.assertEqual(self.run_it({}), [("T-1", "sc-h-1", "failed")])
        self.assertEqual(self.actions(), [])

    def test_board_error_retries_next_time(self):
        wt = self.worktree("sc-h-2")
        self.write({"T-1": {"state": "done", "worktree": wt}})
        board = FakeBoard(self.repo, {})
        board.task = mock.Mock(side_effect=OSError("board down"))
        self.assertEqual(cleanup.cleanup_released(board, self.dir, FakeGh()), [])
        self.assertNotIn("worktree_cleanup", self.state()["T-1"])

    def test_comment_failure_still_records(self):
        wt = self.worktree("sc-h-3")
        self.write({"T-1": {"state": "done", "worktree": wt}})
        board = FakeBoard(self.repo, {"T-1": {"status": "done"}})
        board.fail_comment = True
        self.assertEqual(cleanup.cleanup_released(board, self.dir, FakeGh()), [("T-1", "sc-h-3", "deleted")])
        self.assertEqual(self.state()["T-1"]["worktree_cleanup"], "deleted")


class OnceTests(CleanupBase):
    def test_each_card_cleaned_once(self):
        a, b = self.worktree("sc-i-1", pr=OPEN), self.worktree("sc-i-2")
        self.rules = {"worktree close": "busy"}
        self.write({"T-1": {"state": "done", "worktree": a}, "T-2": {"state": "blocked", "worktree": b}})
        cards = {"T-1": {"status": "done"}, "T-2": {"status": "blocked"}}
        self.assertEqual(sorted(r for _, _, r in self.run_it(cards)), ["failed", "failed"])
        n_calls, n_comments = len(self.calls()), len(self.board.comments)
        self.assertEqual(self.run_it(cards), [])
        self.assertEqual(len(self.calls()), n_calls)  # not even a workspace list
        self.assertEqual(self.board.comments, [])
        self.assertEqual(n_comments, 2)

    def test_waits_for_a_final_card(self):
        a, b, c = self.worktree("sc-j-1"), self.worktree("sc-j-2"), self.worktree("sc-j-3")
        entries = {"T-1": {"state": "done", "worktree": a},      # released at testing with a PR
                   "T-2": {"state": "done", "worktree": b},      # uat
                   "T-3": {"state": "running", "worktree": c},   # worker still on it
                   "T-4": {"state": "done"}}                     # no worktree recorded
        self.write(entries)
        cards = {"T-1": {"status": "testing"}, "T-2": {"status": "uat"}, "T-3": {"status": "done"},
                 "T-4": {"status": "done"}}
        self.assertEqual(self.run_it(cards), [])
        self.assertEqual(self.actions(), [])
        self.assertEqual(self.state(), entries)
        # the human moves T-1 to Done after the merge: the next sync deletes it
        cards["T-1"] = {"status": "done"}
        self.assertEqual(self.run_it(cards), [("T-1", "sc-j-1", "deleted")])

    def test_entry_reclaimed_meanwhile_is_not_overwritten(self):
        wt = self.worktree("sc-k-1")
        self.write({"T-1": {"state": "done", "worktree": wt}})
        board = FakeBoard(self.repo, {"T-1": {"status": "done"}})
        real_task = board.task

        def task(cid):
            self.write({"T-1": {"state": "running", "label": "T-1"}})  # kanban-main claims it again
            return real_task(cid)
        board.task = task
        self.assertEqual(cleanup.cleanup_released(board, self.dir, FakeGh()), [])
        self.assertEqual(self.actions(), [])
        self.assertEqual(self.state(), {"T-1": {"state": "running", "label": "T-1"}})


BOARD = mock.Mock(name="board")


class RunSyncTests(unittest.TestCase):
    def patched(self, release, clean):
        from kanban_ui.autopilot import slots
        from kanban_ui.autopilot import sync as S

        class ProbeSe:
            def probe(self, root):
                return True

        return [mock.patch.multiple(S, Se=ProbeSe, Gh=lambda: "gh", Board=lambda b: BOARD,
                                    run_once=lambda *a, **k: 1, config=mock.MagicMock(),
                                    urllib=mock.MagicMock()),
                mock.patch.object(slots, "release_finished", release),
                mock.patch.object(cleanup, "cleanup_released", clean)]

    def run_sync(self, release, clean):
        from kanban_ui.autopilot import sync as S
        patches = self.patched(release, clean)
        for p in patches:
            p.start()
        try:
            return S.run_sync()
        finally:
            for p in reversed(patches):
                p.stop()

    def test_reports_cleaned_worktrees_after_release(self):
        order = []

        def release(task, state_dir):
            order.append("release")
            return [("p", "T-1", "done")]

        def clean(board, state_dir, gh):
            order.append(("clean", board, gh))
            return [("T-1", "sc-a-1", "deleted"), ("T-2", "sc-b-1", "closed")]
        self.assertEqual(self.run_sync(release, clean),
                         "synced 1 card(s); released T-1 (done); worktrees T-1 (deleted), T-2 (closed)")
        self.assertEqual(order, ["release", ("clean", BOARD, "gh")])

    def test_cleanup_crash_never_blocks_the_release(self):
        def boom(board, state_dir, gh):
            raise RuntimeError("se exploded")
        msg = self.run_sync(lambda task, state_dir: [("p", "T-1", "done")], boom)
        self.assertEqual(msg, "synced 1 card(s); released T-1 (done); worktree cleanup failed: "
                              "RuntimeError: se exploded")


class AdapterTests(unittest.TestCase):
    def test_board_projects(self):
        from kanban_ui.autopilot.sync import Board
        b = Board("http://x")
        with mock.patch.object(b, "_req", return_value={"projects": [{"id": "a"}]}) as req:
            self.assertEqual(b.projects(), [{"id": "a"}])
        req.assert_called_once_with("GET", "/api/projects")

    def test_gh_pr_state(self):
        from kanban_ui.autopilot.sync import Gh
        gh = Gh()
        with mock.patch.object(gh, "_gh", return_value={"state": "MERGED"}) as call:
            self.assertEqual(gh.pr_state("https://github.com/o/r/pull/9"), "MERGED")
        call.assert_called_once_with(["pr", "view", "https://github.com/o/r/pull/9", "--json", "state"])


if __name__ == "__main__":
    unittest.main()
