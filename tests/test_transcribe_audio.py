import contextlib
import importlib.util
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch
import wave


sys.dont_write_bytecode = True
SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPT_DIR / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


asr = load_script("transcribe_audio")
workflow = load_script("video_workflow")


class AudioContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.audio = self.directory / "source.wav"
        # Synthetic PCM bytes exercise timing only, never model accuracy.
        self.samples = struct.pack("<h", 1234) * (16000 * 8)
        with wave.open(str(self.audio), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(16000)
            stream.writeframes(self.samples)

    def run_main(self, output, *extra):
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = [str(SCRIPT_DIR / "transcribe_audio.py"), "--audio", str(self.audio),
                "--output-dir", str(output), *extra]
        with patch.object(sys, "argv", argv), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = asr.main()
        return result, stdout.getvalue(), stderr.getvalue()

    def test_pcm_range_has_exact_bytes_and_absolute_offset(self):
        clipped, offset, end, cleanup = asr.crop_pcm(self.audio, self.directory, 3, 7)
        self.addCleanup(clipped.unlink, missing_ok=True)
        self.assertEqual((offset, end, cleanup), (3, 7, True))
        with wave.open(str(clipped), "rb") as stream:
            self.assertEqual(stream.getnframes(), 16000 * 4)
            self.assertEqual(stream.readframes(stream.getnframes()), self.samples[3 * 16000 * 2:7 * 16000 * 2])

    def test_engine_boundary_timestamps_reader_compatibility_and_cache(self):
        fake = ModuleType("faster_whisper")
        calls = []

        class FakeModel:
            def __init__(self, *args, **kwargs):
                calls.append((args, kwargs))

            def transcribe(self, path, **kwargs):
                with wave.open(path, "rb") as stream:
                    duration = stream.getnframes() / stream.getframerate()
                return iter([SimpleNamespace(start=0.25, end=1.75, text="示例口播")]), SimpleNamespace(language="zh", duration=duration)

        fake.WhisperModel = FakeModel
        output = self.directory / "range"
        with patch.dict(sys.modules, {"faster_whisper": fake}):
            result, stdout, stderr = self.run_main(output, "--start", "3", "--end", "7")
        self.assertEqual(result, 0, stderr)
        self.assertFalse(json.loads(stdout)["cached"])
        state = json.loads((output / "transcript.json").read_text(encoding="utf-8"))
        self.assertEqual((state["scope"], state["complete"]), ("range", True))
        self.assertEqual((state["chunks"][0]["start_seconds"], state["chunks"][0]["end_seconds"]), (3.25, 4.75))
        data, chunks, duration = workflow.transcript_chunks(output / "transcript.json")
        metadata = workflow.coverage_metadata(data, chunks, duration)
        self.assertTrue(metadata["range_complete"])
        self.assertFalse(metadata["full_complete"])
        self.assertEqual(metadata["source_duration_seconds"], 8)
        self.assertFalse(list(output.glob(".asr-clip-*")))
        # A cache hit must not try to import, load, or download an ASR engine.
        with patch.dict(sys.modules, {"faster_whisper": None}):
            result, stdout, stderr = self.run_main(output, "--start", "3", "--end", "7")
        self.assertEqual(result, 0, stderr)
        self.assertTrue(json.loads(stdout)["cached"])
        self.assertEqual(len(calls), 1)

    def test_missing_engine_explains_setup_without_marking_success(self):
        output = self.directory / "missing-runtime"
        with patch.dict(sys.modules, {"faster_whisper": None}):
            result, stdout, stderr = self.run_main(output)
        self.assertEqual(result, 3)
        self.assertEqual(stdout, "")
        self.assertIn("uv run --with faster-whisper", stderr)
        self.assertFalse((output / "transcript.json").exists())


if __name__ == "__main__":
    unittest.main()
