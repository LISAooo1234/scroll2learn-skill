import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "knowledge_inbox.py"
spec = importlib.util.spec_from_file_location("knowledge_inbox", SCRIPT)
inbox = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inbox)


class InboxTests(unittest.TestCase):
    # All IDs and access values used by this suite are inert, offline fixtures.
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.queue = Path(self.temp.name) / "queue.json"

    def run_cli(self, *args, text=None, expect=0):
        result = subprocess.run([sys.executable, str(SCRIPT), *args, "--queue", str(self.queue)],
                                input=text, encoding="utf-8", capture_output=True,
                                env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(result.returncode, expect, result.stderr)
        return json.loads(result.stdout) if result.stdout.strip() else None

    def read(self):
        return json.loads(self.queue.read_text(encoding="utf-8"))["items"]

    def complete(self, key, note=None):
        artifact = Path(self.temp.name) / (key.replace(":", "-") + "-lesson.md")
        artifact.write_text("状态测试的合成讲解产物", encoding="utf-8")
        arguments = ["set-status", "--key", key, "--status", "done", "--result", str(artifact)]
        if note is not None:
            arguments.extend(["--note", note])
        return self.run_cli(*arguments)

    def test_mixed_markdown_parameters_and_no_adjacent_note_guessing(self):
        xhs = "https://www.xiaohongshu.com/explore/abcdef1234567890abcdef12?xsec_token=EXAMPLE_VALUE&xsec_source=pc_share"
        text = ("先看这个，下面是另一条\n"
                "[面经复盘](" + xhs + ")\n"
                "https://www.douyin.com/video/7000000000000000001 备注：先看最后一章\n"
                "https://v.douyin.com/AbC123/\n"
                "https://xhslink.com/a/Qwerty\n"
                "https://evil.example/explore/abcdef1234567890abcdef12\n"
                "https://www.douyin.com.evil.example/video/123\n"
                "https://www.douyin.com/user/example\n")
        stats = self.run_cli("add", "--input", "-", text=text)
        self.assertEqual(stats["added"], 4)
        self.assertEqual(stats["ignored_urls"], 3)
        self.assertNotIn("EXAMPLE_VALUE", json.dumps(stats))
        items = self.read()
        self.assertEqual(items[0]["source_url"], xhs)
        self.assertEqual(items[0]["user_note"], "面经复盘")
        self.assertEqual(items[1]["user_note"], "先看最后一章")
        self.assertIsNone(items[2]["content_id"])
        self.assertNotIn("user_note", items[2])
        self.assertTrue(all(item["collected_at"].endswith("Z") for item in items))

    def test_same_id_tracking_updates_keep_done_and_first_collection_time(self):
        first = "https://www.xiaohongshu.com/explore/ABCDEF1234567890ABCDEF12?xsec_token=first&xsec_source=pc_share"
        self.run_cli("add", "--input", "-", text=first)
        item = self.read()[0]
        self.complete(item["key"], "已生成讲解")
        second = "https://www.xiaohongshu.com/discovery/item/abcdef1234567890abcdef12?xsec_token=second&xsec_source=app_share"
        stats = self.run_cli("add", "--input", "-", text="[补充](" + second + ")\n" + second)
        self.assertEqual((stats["added"], stats["updated"], stats["duplicates"]), (0, 1, 2))
        updated = self.read()[0]
        self.assertEqual(updated["source_url"], second)
        self.assertEqual(updated["status"], "done")
        self.assertEqual(updated["collected_at"], item["collected_at"])
        self.assertEqual(updated["status_note"], "已生成讲解")
        self.assertTrue(updated["updated_at"].endswith("Z"))
        self.assertEqual(updated["user_note"], "补充")
        self.run_cli("add", "--input", "-", text=second.split("?")[0])
        self.assertEqual(self.read()[0]["source_url"], second)

    def test_short_links_exact_only_and_douyin_type_identity(self):
        text = "\n".join(["https://v.douyin.com/abc/", "https://v.douyin.com/abc/",
                          "https://v.douyin.com/abc/?track=1", "https://www.douyin.com/note/123?track=one",
                          "https://www.iesdouyin.com/share/video/123?track=two",
                          "https://www.douyin.com/article/456"])
        stats = self.run_cli("add", "--input", "-", text=text)
        self.assertEqual((stats["added"], stats["duplicates"]), (4, 2))
        self.assertEqual([item["content_id"] for item in self.read()], [None, None, "123", "456"])

    def test_list_export_and_input_file(self):
        input_file = Path(self.temp.name) / "paste.txt"
        input_file.write_text("\ufeff" + "\n".join("https://www.douyin.com/video/" + str(x) for x in range(25)), encoding="utf-8")
        self.run_cli("add", "--input", str(input_file))
        self.assertEqual(self.run_cli("list")["returned"], 20)
        self.run_cli("set-status", "--key", "douyin:0", "--status", "blocked")
        stats = self.run_cli("list", "--status", "pending", "--limit", "2")
        self.assertEqual((stats["matched"], stats["returned"]), (24, 2))
        output = Path(self.temp.name) / "export.json"
        self.assertEqual(self.run_cli("export", "--output", str(output))["exported"], 25)
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["items"], self.read())
        self.run_cli("export", "--output", str(self.queue), expect=1)

    def test_corrupt_queue_is_not_overwritten(self):
        self.queue.write_text("not json")
        self.run_cli("add", "--input", "-", text="https://www.douyin.com/video/123", expect=1)
        self.assertEqual(self.queue.read_text(), "not json")

    def test_explicit_timezone_boundaries_and_pagination(self):
        self.run_cli("add", "--input", "-", text="\n".join(
            "https://www.douyin.com/video/" + str(x) for x in range(5)))
        data = json.loads(self.queue.read_text(encoding="utf-8"))
        times = ["2026-12-05T15:59:59Z", "2026-12-05T16:00:00Z", "2026-12-06T03:00:00Z",
                 "2026-12-06T15:59:59Z", "2026-12-06T16:00:00Z"]
        for item, timestamp in zip(data["items"], times):
            item["collected_at"] = timestamp
        self.queue.write_text(json.dumps(data), encoding="utf-8")
        filters = ("--since", "2026-12-06T00:00:00+08:00", "--before", "2026-12-07T00:00:00+08:00")
        first = self.run_cli("list", *filters, "--limit", "2")
        self.assertEqual(first["matched"], 3)
        self.assertEqual([item["key"] for item in first["items"]], ["douyin:1", "douyin:2"])
        self.assertEqual(first["items"][0]["collected_at"], times[1])
        second = self.run_cli("list", *filters, "--offset", "2", "--limit", "2")
        self.assertEqual((second["offset"], second["returned"]), (2, 1))
        self.assertEqual(second["items"][0]["key"], "douyin:3")
        self.assertEqual(self.run_cli("list", *filters, "--offset", "3")["returned"], 0)
        self.run_cli("list", "--since", "2026-12-06T00:00:00", expect=2)
        self.run_cli("list", "--before", "2026-12-07", expect=2)
        self.run_cli("list", "--offset", "-1", expect=2)

    def test_single_get_and_short_summary_note(self):
        selected = "https://www.xiaohongshu.com/explore/abcdef?xsec_token=ONLY_SELECTED"
        other = "https://www.xiaohongshu.com/explore/123456?xsec_token=DO_NOT_RETURN"
        note = "学" * 90
        self.run_cli("add", "--input", "-", text="[" + note + "](" + selected + ")\n" + other)
        listed = self.run_cli("list")
        self.assertEqual(len(listed["items"][0]["user_note"]), 80)
        self.assertNotIn("ONLY_SELECTED", json.dumps(listed))
        result = self.run_cli("get", "--key", "xiaohongshu:abcdef")
        self.assertEqual(result["item"]["source_url"], selected)
        self.assertEqual(result["item"]["user_note"], note)
        self.assertNotIn("DO_NOT_RETURN", json.dumps(result))
        self.run_cli("get", "--key", "missing", expect=1)

    def test_parallel_writers_do_not_lose_entries(self):
        processes = []
        for number in range(8):
            input_file = Path(self.temp.name) / (str(number) + ".txt")
            input_file.write_text("https://www.douyin.com/video/" + str(1000 + number))
            processes.append(subprocess.Popen([sys.executable, str(SCRIPT), "add", "--input", str(input_file),
                                               "--queue", str(self.queue)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
                                               env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}))
        for process in processes:
            stdout, stderr = process.communicate(timeout=20)
            self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(len(self.read()), 8)
        self.assertEqual(len({item["key"] for item in self.read()}), 8)
        self.assertFalse(list(Path(self.temp.name).glob("*.tmp")))

    def test_execution_without_network_modules(self):
        with patch.dict(sys.modules, {"socket": None, "urllib.request": None, "http.client": None}):
            with patch("sys.stdin", io.StringIO("https://xhslink.com/a/abc")), contextlib.redirect_stdout(io.StringIO()) as output:
                result = inbox.main(["add", "--input", "-", "--queue", str(self.queue)])
        self.assertEqual(result, 0)
        self.assertEqual(json.loads(output.getvalue())["added"], 1)

    def test_fullwidth_punctuation_preserves_four_complete_links(self):
        urls = ["https://www.douyin.com/video/123", "https://www.xiaohongshu.com/explore/abcdef",
                "https://www.xiaohongshu.com/explore/123456?xsec_token=TEST_ONLY=&xsec_source=app_share",
                "https://www.douyin.com/video/456"]
        text = "\n".join(["（" + urls[0] + "）", "【" + urls[1] + "】", "“" + urls[2] + "”", "(" + urls[3] + ")"])
        result = self.run_cli("add", "--input", "-", text=text)
        self.assertEqual(result["added"], 4)
        self.assertEqual([item["source_url"] for item in self.read()], urls)

    def test_batch_context_is_saved_and_reused_without_resetting_done(self):
        text = "重点理解Agent协作，按20分钟讲解\nhttps://www.douyin.com/video/123"
        first = self.run_cli("add", "--input", "-", "--batch-note", "重点理解Agent协作", "--learning-minutes", "20", text=text)
        self.complete("douyin:123")
        self.run_cli("add", "--input", "-", "--batch-note", "重点理解Agent协作", "--learning-minutes", "20", text=text)
        result = self.run_cli("get", "--key", "douyin:123")
        self.assertEqual(result["item"]["status"], "done")
        self.assertEqual(len(result["batches"]), 1)
        self.assertEqual(result["batches"][0]["id"], first["batch_id"])
        self.assertEqual(result["batches"][0]["note"], "重点理解Agent协作")
        self.assertEqual(result["batches"][0]["learning_minutes"], 20)

    def test_claim_consumes_all_pages_without_skipping_and_add_is_bounded(self):
        self.run_cli("add", "--input", "-", text="\n".join("https://www.douyin.com/video/" + str(n) for n in range(53)))
        result = self.run_cli("add", "--input", "-", text="\n".join("https://www.douyin.com/video/" + str(n) for n in range(53)))
        self.assertEqual((result["touched"], result["returned"], result["truncated"]), (53, 20, True))
        consumed = []
        while True:
            page = self.run_cli("claim", "--limit", "7")
            if not page["claimed"]:
                break
            for item in page["items"]:
                consumed.append(item["key"])
                self.complete(item["key"])
        self.assertEqual((len(consumed), len(set(consumed))), (53, 53))
        self.assertEqual(self.run_cli("list", "--status", "pending")["matched"], 0)

    def test_observed_short_link_merge_keeps_done_context_and_future_alias(self):
        self.run_cli("add", "--input", "-", text="https://xhslink.com/a/demo\nhttps://www.xiaohongshu.com/explore/abcdef?xsec_token=TEST_ONLY")
        source = self.read()[0]
        self.complete("xiaohongshu:abcdef")
        self.run_cli("merge", "--from-key", source["key"], "--verified-url", "https://www.xiaohongshu.com/explore/abcdef?xsec_token=NEW_TEST")
        self.assertEqual(len(self.read()), 1)
        self.assertEqual(self.read()[0]["status"], "done")
        self.run_cli("add", "--input", "-", text="https://xhslink.com/a/demo")
        self.assertEqual(len(self.read()), 1)
        self.assertIn("NEW_TEST", self.read()[0]["source_url"])
        self.assertTrue(self.run_cli("merge", "--from-key", source["key"], "--verified-url", "https://www.xiaohongshu.com/explore/abcdef")["reused"])

    def test_done_artifact_is_verified_before_status_changes(self):
        self.run_cli("add", "--input", "-", text="https://www.douyin.com/video/123")
        self.run_cli("set-status", "--key", "douyin:123", "--status", "done", expect=1)
        self.run_cli("set-status", "--key", "douyin:123", "--status", "done", "--note", "写了备注但没有产物", expect=1)
        self.assertEqual(self.read()[0]["status"], "pending")
        self.run_cli("set-status", "--key", "douyin:123", "--status", "done", "--result", str(Path(self.temp.name) / "missing.md"), expect=1)
        self.assertEqual(self.read()[0]["status"], "pending")
        path = Path(self.temp.name) / "lesson.md"
        path.write_text("真实生成的讲解", encoding="utf-8")
        self.run_cli("set-status", "--key", "douyin:123", "--status", "done", "--result", str(path))
        self.assertEqual(self.read()[0]["result"]["bytes"], path.stat().st_size)


if __name__ == "__main__":
    unittest.main()
