import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "watch_state.py"
spec = importlib.util.spec_from_file_location("watch_state", SCRIPT)
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)


def row(content, source="likes", name="douyin"):
    url = ("https://www.douyin.com/video/" if name == "douyin" else "https://www.xiaohongshu.com/explore/") + str(content)
    return {"platform": name, "source_key": source, "content_id": str(content), "source_url": url,
            "title": "学习内容 " + str(content), "author": "示意作者", "caption": "记忆与检索的例子"}


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "state.json"

    def cli(self, *args, text=None, expect=0):
        result = subprocess.run([sys.executable, str(SCRIPT), *args, "--state", str(self.state)],
                                input=text, text=True, capture_output=True)
        self.assertEqual(result.returncode, expect, result.stderr)
        return json.loads(result.stdout) if result.stdout.strip() else None

    def scan(self, rows, *args):
        return self.cli("scan", "--input", "-", *args, text=json.dumps(rows, ensure_ascii=False))

    def read(self):
        return json.loads(self.state.read_text(encoding="utf-8"))

    def candidates(self, stats):
        return json.loads(Path(stats["candidate_file"]).read_text(encoding="utf-8"))["candidates"]

    def test_baseline_then_new_pending_without_early_seen(self):
        first = self.scan([row(1), row(2)])
        self.assertEqual((first["baselines_created"], first["baseline_items"], first["pending"]), (1, 2, 0))
        self.assertEqual(self.candidates(first), [])
        second = self.scan([row(1), row(2), row(3)])
        self.assertEqual((second["new_candidates"], second["pending"]), (1, 1))
        self.assertEqual(self.candidates(second)[0]["key"], "douyin:3")
        self.assertEqual(self.read()["sources"]["douyin:likes"]["seen_ids"], ["1", "2"])

    def test_pending_retries_unknown_learning_and_notification(self):
        self.scan([row(1)])
        first = self.scan([row(2)])
        key = self.candidates(first)[0]["key"]
        retry = self.scan([row(2)])
        self.assertEqual((retry["new_candidates"], retry["pending"]), (0, 1))
        self.cli("review", "--key", key, "--classification", "unknown", "--note", "需核对")
        self.assertEqual(self.cli("pending")["pending"], 1)
        self.cli("mark-notified", "--key", key, expect=1)
        self.cli("review", "--key", key, "--classification", "learning")
        self.assertEqual(self.scan([row(2)])["pending"], 1)
        marked = self.cli("mark-notified", "--key", key)
        self.assertEqual((marked["marked_notified"], marked["pending"]), (1, 0))
        self.assertEqual(self.cli("mark-notified", "--key", key)["already_notified"], 1)
        self.assertEqual(self.scan([row(2)])["new_candidates"], 0)
        self.assertEqual(self.read()["notified_ids"]["douyin"], ["2"])
        self.assertEqual(self.read()["candidates"], {})

    def test_cross_source_duplicate_notified_once(self):
        self.scan([row(1, "likes"), row(9, "favorites")])
        stats = self.scan([row(2, "likes"), row(2, "favorites")])
        self.assertEqual((stats["new_candidates"], stats["pending"]), (1, 1))
        item = self.candidates(stats)[0]
        self.assertEqual(set(item["sources"]), {"likes", "favorites"})
        self.cli("review", "--key", item["key"], "--classification", "learning")
        self.cli("mark-notified", "--key", item["key"])
        repeated = self.scan([row(2, "likes"), row(2, "favorites")])
        self.assertEqual((repeated["new_candidates"], repeated["pending"]), (0, 0))
        self.assertIn("2", self.read()["sources"]["douyin:likes"]["seen_ids"])
        self.assertIn("2", self.read()["sources"]["douyin:favorites"]["seen_ids"])

    def test_author_history_does_not_swallow_a_later_new_like_event(self):
        self.scan([row(1, "author:A")])
        self.scan([], "--platform", "douyin", "--source-key", "likes")
        new_like = self.scan([row(1, "likes")])
        self.assertEqual((new_like["new_candidates"], new_like["pending"]), (1, 1))
        self.assertEqual(self.candidates(new_like)[0]["key"], "douyin:1")
        self.assertEqual(self.read()["sources"]["douyin:likes"]["seen_ids"], [])
        self.cli("review", "--key", "douyin:1", "--classification", "learning")
        self.cli("mark-notified", "--key", "douyin:1")
        self.scan([], "--platform", "douyin", "--source-key", "favorites")
        new_favorite = self.scan([row(1, "favorites")])
        self.assertEqual((new_favorite["new_candidates"], new_favorite["pending"]), (0, 0))

    def test_baselines_are_local_but_explicit_nonlearning_is_global(self):
        self.scan([row(1, "author:A")])
        self.scan([], "--platform", "douyin", "--source-key", "likes")
        self.scan([row(1, "likes")])
        self.cli("review", "--key", "douyin:1", "--classification", "other")
        self.assertEqual(self.read()["dismissed_ids"]["douyin"], ["1"])
        self.scan([], "--platform", "douyin", "--source-key", "favorites")
        self.assertEqual(self.scan([row(1, "favorites")])["pending"], 0)
        self.assertEqual(self.read()["notified_ids"], {})

    def test_old_state_baselines_are_not_migrated_into_global_dismissals(self):
        self.scan([row(1, "author:A")])
        old = self.read()
        del old["dismissed_ids"]
        self.state.write_text(json.dumps(old), encoding="utf-8")
        self.scan([], "--platform", "douyin", "--source-key", "likes")
        self.assertEqual(self.scan([row(1, "likes")])["new_candidates"], 1)
        self.assertEqual(self.read()["dismissed_ids"], {})

    def test_error_does_not_establish_or_reset_baseline(self):
        self.cli("record-error", "--platform", "douyin", "--source-key", "likes", "--error", "页面未读到")
        failed = self.read()["sources"]["douyin:likes"]
        self.assertFalse(failed["baseline_established"])
        self.assertIsNone(failed["last_success_at"])
        self.assertEqual(failed["seen_ids"], [])
        self.assertEqual(self.scan([row(1)])["pending"], 0)
        before = self.read()["sources"]["douyin:likes"]
        self.cli("record-error", "--platform", "douyin", "--source-key", "likes", "--error", "授权需要更新")
        after = self.read()["sources"]["douyin:likes"]
        self.assertEqual(after["seen_ids"], before["seen_ids"])
        self.assertEqual(after["baseline_at"], before["baseline_at"])
        self.assertEqual(after["last_success_at"], before["last_success_at"])
        self.assertEqual(self.scan([row(1), row(2)])["new_candidates"], 1)
        self.assertIsNone(self.read()["sources"]["douyin:likes"]["last_error"])

    def test_new_source_baseline_does_not_alert_history_or_consume_old_pending(self):
        self.scan([row(1)])
        self.scan([row(2)])
        # Put the new source first to exercise ordering independently of caller order.
        stats = self.scan([row(2, "creator:A"), row(5, "creator:A"), row(6, "creator:A"), row(3)])
        self.assertEqual((stats["baselines_created"], stats["new_candidates"], stats["pending"]), (1, 1, 2))
        self.assertEqual(set(self.read()["candidates"]), {"douyin:2", "douyin:3"})
        self.assertIn("creator:A", self.read()["candidates"]["douyin:2"]["sources"])
        self.assertEqual(self.read()["sources"]["douyin:creator:A"]["seen_ids"], ["5", "6"])
        # The exact same new content appears in an existing source and a new source.
        both = self.scan([row(7, "creator:B"), row(7)])
        self.assertEqual((both["new_candidates"], both["pending"]), (1, 3))
        self.assertEqual(set(self.read()["candidates"]["douyin:7"]["sources"]), {"likes", "creator:B"})

    def test_explicit_empty_success_and_include_existing(self):
        self.cli("scan", "--input", "-", text="[]", expect=1)
        self.assertFalse(self.state.exists())
        empty = self.scan([], "--platform", "douyin", "--source-key", "likes")
        self.assertEqual((empty["baselines_created"], empty["pending"]), (1, 0))
        self.assertTrue(self.read()["sources"]["douyin:likes"]["baseline_established"])
        first = self.scan([row("abcdef", "favorites", "xiaohongshu")], "--include-existing")
        self.assertEqual(first["new_candidates"], 1)
        self.assertEqual(self.candidates(first)[0]["classification"], "unknown")
        self.assertEqual(self.candidates(first)[0]["relevance"], "uncertain")
        self.assertFalse(self.candidates(first)[0]["notified"])

    def test_nonlearning_finalizes_but_unknown_does_not(self):
        self.scan([row(1)], "--include-existing")
        self.cli("review", "--key", "douyin:1", "--classification", "unknown")
        self.assertEqual(self.cli("pending")["pending"], 1)
        result = self.cli("review", "--key", "douyin:1", "--classification", "other")
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(self.scan([row(1)])["pending"], 0)
        self.assertNotIn("douyin", self.read()["notified_ids"])

    def test_notification_plan_relevance_contract(self):
        self.scan([row(1), row(2)], "--include-existing")
        self.cli("review", "--key", "douyin:1", "--relevance", "learning", "--reason", "讲解记忆机制")
        self.cli("review", "--key", "douyin:2", "--relevance", "not_learning", "--reason", "生活片段")
        items = self.candidates(self.cli("pending"))
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0]["relevance"], items[0]["reason"], items[0]["notified"]),
                         ("learning", "讲解记忆机制", False))
        self.cli("mark-notified", "--key", "douyin:1")
        self.assertEqual(self.candidates(self.cli("pending")), [])

    def test_xhs_signature_preserved_stdout_compact_and_single_get(self):
        item = row("ABCDEF", "favorites", "xiaohongshu")
        item["source_url"] += "?xsec_token=KEEP_PRIVATE&xsec_source=pc_collect"
        stats = self.scan([item], "--include-existing")
        self.assertNotIn("KEEP_PRIVATE", json.dumps(stats))
        self.assertEqual(self.candidates(stats)[0]["source_url"], item["source_url"])
        item["source_url"] = item["source_url"].split("?")[0]
        self.scan([item])
        self.assertIn("KEEP_PRIVATE", self.cli("get", "--key", "xiaohongshu:abcdef")["candidate"]["source_url"])

    def test_same_snapshot_duplicates_keep_signed_url_and_nonempty_metadata(self):
        signed = row("ABCDEF", "favorites", "xiaohongshu")
        signed["source_url"] += "?xsec_token=TEST_SIGNATURE&xsec_source=app_share"
        bare = dict(signed, source_url=signed["source_url"].split("?")[0], title=" \n\t", author="", caption="")
        result = self.scan([signed, bare], "--include-existing")
        self.assertEqual((result["new_candidates"], result["pending"]), (1, 1))
        item = self.candidates(result)[0]
        for field in ("source_url", "title", "author", "caption"):
            self.assertEqual(item[field], signed[field])
        self.assertNotIn("TEST_SIGNATURE", json.dumps(result))
        # Caller order must not determine whether the signed link survives.
        self.scan([bare, signed])
        self.assertEqual(self.cli("get", "--key", "xiaohongshu:abcdef")["candidate"]["source_url"], signed["source_url"])

    def test_growing_candidates_are_bounded_and_page_file_matches_stdout(self):
        result = self.scan([row(index) for index in range(1200)], "--include-existing")
        self.assertEqual((result["pending"], result["total"], result["returned"]), (1200, 1200, 20))
        self.assertTrue(result["truncated"])
        self.assertEqual(result["next_offset"], 20)
        self.assertEqual([item["key"] for item in result["items"]],
                         [item["key"] for item in self.candidates(result)])
        self.assertLess(Path(result["candidate_file"]).stat().st_size, 20000)
        last = self.cli("pending", "--offset", "1195", "--limit", "20")
        self.assertEqual((last["total"], last["returned"]), (1200, 5))
        self.assertIsNone(last["next_offset"])
        self.assertEqual([item["key"] for item in self.candidates(last)],
                         ["douyin:" + str(index) for index in range(1195, 1200)])
        self.assertEqual(len(self.read()["candidates"]), 1200)

    def test_pending_filters_reviewed_unknown_separately_from_unreviewed(self):
        self.scan([row(index) for index in range(5)], "--include-existing")
        self.cli("review", "--key", "douyin:0", "--relevance", "learning")
        self.cli("review", "--key", "douyin:1", "--relevance", "uncertain")
        self.cli("review", "--key", "douyin:2", "--relevance", "not_learning")
        learning = self.cli("pending", "--relevance", "learning")
        self.assertEqual([item["key"] for item in learning["items"]], ["douyin:0"])
        self.assertEqual((learning["pending"], learning["total"]), (4, 1))
        unreviewed = self.cli("pending", "--unreviewed", "--relevance", "uncertain", "--limit", "1")
        self.assertEqual((unreviewed["total"], unreviewed["returned"]), (2, 1))
        self.assertEqual(unreviewed["items"][0]["key"], "douyin:3")
        next_page = self.cli("pending", "--unreviewed", "--offset", "1", "--limit", "1")
        self.assertEqual(next_page["items"][0]["key"], "douyin:4")

    def test_successful_partial_coverage_does_not_claim_complete_scan(self):
        initial = self.scan([row(1)], "--coverage", "complete", "--anchor-found", "yes", "--window-size", "1")
        self.assertTrue(initial["coverage_complete"])
        before = self.read()["sources"]["douyin:likes"]
        partial = self.scan([row(2), row(3)], "--coverage", "partial", "--anchor-found", "no", "--window-size", "2")
        self.assertEqual((partial["new_candidates"], partial["pending"]), (2, 2))
        self.assertFalse(partial["coverage_complete"])
        source = self.cli("status")["sources"][0]
        self.assertEqual((source["coverage"], source["anchor_found"], source["window_size"]), ("partial", False, 2))
        self.assertFalse(source["has_error"])
        self.assertEqual(source["last_complete_at"], before["last_complete_at"])
        self.cli("record-error", "--platform", "douyin", "--source-key", "likes", "--error", "not read")
        self.assertEqual(self.read()["sources"]["douyin:likes"]["coverage"], "partial")
        unspecified = self.scan([row(1)])
        self.assertEqual(unspecified["coverage"], "unknown")
        self.assertFalse(unspecified["coverage_complete"])

    def test_window_size_cannot_be_applied_to_multiple_sources(self):
        self.cli("scan", "--input", "-", "--window-size", "2",
                 text=json.dumps([row(1, "likes"), row(2, "favorites")]), expect=1)
        self.assertFalse(self.state.exists())

    def test_parallel_writers_no_lost_pending(self):
        processes = []
        for index in range(8):
            snapshot = Path(self.temp.name) / (str(index) + ".json")
            snapshot.write_text(json.dumps([row(100 + index)]), encoding="utf-8")
            processes.append(subprocess.Popen([sys.executable, str(SCRIPT), "scan", "--input", str(snapshot),
                "--include-existing", "--state", str(self.state)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        paths = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=20)
            self.assertEqual(process.returncode, 0, stderr)
            paths.append(json.loads(stdout)["candidate_file"])
        self.assertEqual(len(set(paths)), 8)
        self.assertEqual(len(self.read()["candidates"]), 8)
        self.assertFalse(list(Path(self.temp.name).glob("*.tmp")))

    def test_invalid_snapshot_and_corrupt_state_do_not_overwrite(self):
        self.cli("scan", "--input", "-", text=json.dumps([row(1), {"platform": "douyin"}]), expect=1)
        self.assertFalse(self.state.exists())
        self.state.write_text("broken", encoding="utf-8")
        self.cli("scan", "--input", "-", text=json.dumps([row(1)]), expect=1)
        self.assertEqual(self.state.read_text(encoding="utf-8"), "broken")

    def test_no_network_modules_required(self):
        with patch.dict(sys.modules, {"socket": None, "urllib.request": None, "http.client": None}):
            with patch("sys.stdin", io.StringIO(json.dumps([row(1)]))), contextlib.redirect_stdout(io.StringIO()) as output:
                code = watch.main(["scan", "--input", "-", "--include-existing", "--state", str(self.state)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())["pending"], 1)


if __name__ == "__main__":
    unittest.main()
