import json
import importlib.util
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "video_workflow.py"
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("video_workflow", SCRIPT)
workflow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(workflow)


class TranscriptReadingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.transcript = Path(self.temp.name) / "transcript.json"

    def write(self, data):
        self.transcript.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def run_cli(self, command, *args, expect=0):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), command, str(self.transcript), *args],
            capture_output=True, encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"},
        )
        self.assertEqual(result.returncode, expect, result.stderr or result.stdout)
        return json.loads(result.stdout)

    def test_partial_scope_preserves_complete_range_without_claiming_full_video(self):
        self.write({
            "duration_seconds": 1000,
            "complete": False,
            "range_complete": True,
            "selected_start_seconds": 880,
            "selected_end_seconds": 1000,
            "chunks": [
                {"start_seconds": 880 + index * 30, "end_seconds": 910 + index * 30,
                 "text": "记忆结构依赖具体任务。" + str(index)}
                for index in range(4)
            ],
        })
        index = self.run_cli("outline", "--interval", "30", "--max-items", "5", "--chars", "8")
        self.assertEqual(index["interval_seconds"], 30)
        self.assertEqual(len(index["items"]), 4)
        self.assertTrue(all(len(row["snippet"]) <= 8 for row in index["items"]))
        result = self.run_cli("read", "--start", "15:10", "--end", "16:10")
        self.assertEqual([item["start_seconds"] for item in result["chunks"]], [910, 940])
        for value in (index, result):
            self.assertEqual(value["scope"], "range")
            self.assertTrue(value["range_complete"])
            self.assertFalse(value["full_complete"])
            self.assertEqual((value["available_start_seconds"], value["available_end_seconds"]), (880, 1000))

    def test_chunks_and_segments_containers_are_interchangeable(self):
        chunks = [
            {"start_seconds": 20, "end_seconds": 30, "text": "另一段"},
            {"start_seconds": 3.25, "end_seconds": 4.75, "text": "Agent Memory 的例子"},
        ]
        results = []
        for container in ("chunks", "segments"):
            with self.subTest(container=container):
                self.write({"source_duration_seconds": 100, "scope": "range", "complete": True,
                            "selected_start_seconds": 3, "selected_end_seconds": 30,
                            container: chunks})
                result = self.run_cli("read", "--query", "agent memory")
                self.assertEqual(result["returned_chunks"], 1)
                self.assertEqual(result["chunks"][0]["start_seconds"], 3.25)
                self.assertEqual(result["source_duration_seconds"], 100)
                self.assertTrue(result["range_complete"])
                self.assertFalse(result["full_complete"])
                results.append(result)
        self.assertEqual(results[0], results[1])

    def test_read_requires_selection_and_reports_truncation(self):
        self.write({"scope": "full", "complete": True, "chunks": [
            {"start_seconds": index * 10, "end_seconds": index * 10 + 5,
             "text": "主题 " + str(index)} for index in range(3)
        ]})
        self.run_cli("read", expect=1)
        result = self.run_cli("read", "--query", "主题", "--limit", "1")
        self.assertEqual((result["matching_chunks"], result["returned_chunks"]), (3, 1))
        self.assertTrue(result["truncated"])
        self.assertTrue(result["full_complete"])

    def test_invalid_timestamps_do_not_become_valid_transcript(self):
        for start, end in ((float("nan"), 10), (2, float("inf")), (5, 4)):
            with self.subTest(start=start, end=end):
                self.write({"chunks": [{"start_seconds": start, "end_seconds": end, "text": "示例"}]})
                result = self.run_cli("outline", expect=1)
                self.assertFalse(result["ok"])

    def test_many_short_asr_segments_fit_one_read_and_budget_has_cursor(self):
        self.write({"chunks": [{"start_seconds": n, "end_seconds": n + 1, "text": "观点" + str(n)} for n in range(27)]})
        result = self.run_cli("read", "--start", "0", "--end", "27")
        self.assertEqual(result["returned_chunks"], 27)
        self.assertFalse(result["truncated"])
        first = self.run_cli("read", "--start", "0", "--end", "27", "--max-chars", "12")
        self.assertTrue(first["truncated"])
        second = self.run_cli("read", "--start", "0", "--end", "27", "--offset", str(first["next_offset"]))
        self.assertEqual(first["returned_chunks"] + second["returned_chunks"], 27)
        self.assertEqual(len({chunk["start_seconds"] for chunk in first["chunks"] + second["chunks"]}), 27)

    def test_same_size_media_changes_are_not_reused(self):
        path = Path(self.temp.name) / "media.bin"
        path.write_bytes(b"ABCD")
        item = {"path": str(path), "bytes": 4, "duration_seconds": 1,
                "sha256": hashlib.sha256(b"ABCD").hexdigest()}
        self.assertIsNotNone(workflow.cached_media({"media": {"audio": item}}, "audio"))
        path.write_bytes(b"WXYZ")
        self.assertIsNone(workflow.cached_media({"media": {"audio": item}}, "audio"))


if __name__ == "__main__":
    unittest.main()
