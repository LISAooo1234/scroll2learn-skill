import contextlib
import builtins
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


class SampleArray(list):
    """Small NumPy boundary fake; real ASR is verified separately."""
    dtype = "float32"

    def astype(self, dtype):
        return SampleArray(float(x) for x in self)

    def __truediv__(self, divisor):
        return SampleArray(x / divisor for x in self)


def fake_numpy():
    module = ModuleType("numpy")
    module.float32 = "float32"

    def frombuffer(data, dtype):
        if dtype != "<i2":
            raise AssertionError("PCM16 must use little-endian signed samples")
        return SampleArray(struct.unpack("<" + "h" * (len(data) // 2), data))

    module.frombuffer = frombuffer
    return module


class AudioContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.audio = self.directory / "source.wav"
        self.numpy = fake_numpy()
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

            def transcribe(self, audio, **kwargs):
                if not isinstance(audio, SampleArray) or audio.dtype != "float32":
                    raise AssertionError("PCM WAV must reach the model as float32 samples, not a filename")
                if len(audio) != 16000 * 4 or audio[0] != 1234 / 32768:
                    raise AssertionError("Cropped PCM samples or normalization changed")
                duration = len(audio) / 16000
                return iter([SimpleNamespace(start=0.25, end=1.75, text="示例口播")]), SimpleNamespace(language="zh", duration=duration)

        fake.WhisperModel = FakeModel
        output = self.directory / "range"
        with patch.dict(sys.modules, {"faster_whisper": fake, "numpy": self.numpy}), patch.object(asr, "package_version", return_value="16.1.0"):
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
        # An older pipeline-v2 cache with no hotword field is the same no-prompt configuration.
        state["cache_identity"].pop("hotwords", None)
        (output / "transcript.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        # A cache hit must not try to import, load, or download an ASR engine.
        with patch.dict(sys.modules, {"faster_whisper": None, "numpy": None}), patch.object(asr, "package_version", side_effect=AssertionError("Cache reuse must skip runtime checks")):
            result, stdout, stderr = self.run_main(output, "--start", "3", "--end", "7")
        self.assertEqual(result, 0, stderr)
        self.assertTrue(json.loads(stdout)["cached"])
        self.assertEqual(len(calls), 1)

    def test_missing_engine_explains_setup_without_marking_success(self):
        output = self.directory / "missing-runtime"
        with patch.dict(sys.modules, {"faster_whisper": None}), patch.object(asr, "package_version", return_value="16.1.0"):
            result, stdout, stderr = self.run_main(output)
        self.assertEqual(result, 3)
        self.assertEqual(stdout, "")
        self.assertIn("uv run --python 3.12", stderr)
        self.assertIn("--with faster-whisper==1.2.1", stderr)
        self.assertIn("--with 'av>=11,<17'", stderr)
        self.assertFalse((output / "transcript.json").exists())

    def test_hotwords_reach_engine_and_distinguish_cache_entries(self):
        fake = ModuleType("faster_whisper")
        received = []

        class FakeModel:
            def __init__(self, *args, **kwargs):
                pass

            def transcribe(self, audio, **kwargs):
                received.append(kwargs["hotwords"])
                return iter([SimpleNamespace(start=0, end=1, text="示例口播")]), SimpleNamespace(language="zh", duration=8)

        fake.WhisperModel = FakeModel
        output = self.directory / "hotwords"
        with patch.dict(sys.modules, {"faster_whisper": fake, "numpy": self.numpy}), patch.object(asr, "package_version", return_value="16.1.0"):
            result, stdout, stderr = self.run_main(output, "--hotwords", "  交叉熵 Softmax  ")
            self.assertEqual(result, 0, stderr)
            self.assertFalse(json.loads(stdout)["cached"])
            result, stdout, stderr = self.run_main(output, "--hotwords", "交叉熵 Softmax")
            self.assertEqual(result, 0, stderr)
            self.assertTrue(json.loads(stdout)["cached"])
            result, stdout, stderr = self.run_main(output, "--hotwords", "交叉熵")
            self.assertEqual(result, 0, stderr)
            self.assertFalse(json.loads(stdout)["cached"])
            result, stdout, stderr = self.run_main(output)
            self.assertEqual(result, 0, stderr)
            self.assertFalse(json.loads(stdout)["cached"])
        self.assertEqual(received, ["交叉熵 Softmax", "交叉熵", None])
        state = json.loads((output / "transcript.json").read_text())
        self.assertIsNone(state["cache_identity"]["hotwords"])
        self.assertEqual(state["cache_identity"]["pipeline_version"], 2)

    def test_incompatible_pyav_is_rejected_before_model_import_or_download(self):
        for version in ("10.0.0", "19.0.2"):
            with self.subTest(version=version):
                output = self.directory / ("av-" + version)
                original_import = builtins.__import__

                def guarded_import(name, *args, **kwargs):
                    if name.split(".", 1)[0] in ("faster_whisper", "numpy", "av"):
                        raise AssertionError("Reject incompatible PyAV before importing the engine")
                    return original_import(name, *args, **kwargs)

                with patch.object(asr, "package_version", return_value=version), patch("builtins.__import__", side_effect=guarded_import):
                    result, stdout, stderr = self.run_main(output)
                self.assertEqual(result, 3)
                self.assertEqual(stdout, "")
                self.assertIn("Incompatible PyAV " + version, stderr)
                self.assertIn("faster-whisper==1.2.1", stderr)
                self.assertIn("av>=11,<17", stderr)
                self.assertFalse((output / "transcript.json").exists())

    def test_pcm_signed_boundaries_and_non_pcm_fallback(self):
        boundary = self.directory / "boundary.wav"
        values = (-32768, -1, 0, 1, 32767)
        with wave.open(str(boundary), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(16000)
            stream.writeframes(struct.pack("<5h", *values))
        audio = asr.prepare_audio(boundary, self.numpy)
        self.assertEqual(audio.dtype, "float32")
        self.assertEqual(audio, [x / 32768 for x in values])
        with wave.open(str(boundary), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(8000)
            stream.writeframes(struct.pack("<5h", *values))
        self.assertEqual(asr.prepare_audio(boundary, self.numpy), str(boundary))
        other = self.directory / "other.m4a"
        other.write_bytes(b"not a WAV")
        self.assertEqual(asr.prepare_audio(other, self.numpy), str(other))
        with wave.open(str(boundary), "wb") as stream:
            stream.setnchannels(1)
            stream.setsampwidth(2)
            stream.setframerate(16000)
        with self.assertRaisesRegex(ValueError, "empty"):
            asr.prepare_audio(boundary, self.numpy)

    def test_pcm_end_clamps_to_source_and_empty_range_fails(self):
        clipped, offset, end, cleanup = asr.crop_pcm(self.audio, self.directory, 7.5, 12)
        self.addCleanup(clipped.unlink, missing_ok=True)
        self.assertEqual((offset, end, cleanup), (7.5, 8, True))
        self.assertEqual(len(asr.prepare_audio(clipped, self.numpy)), 8000)
        with self.assertRaisesRegex(ValueError, "contains no audio"):
            asr.crop_pcm(self.audio, self.directory, 8, 9)

    def test_truncated_pcm_is_rejected_before_model_load(self):
        with self.audio.open("r+b") as stream:
            stream.truncate(self.audio.stat().st_size - 2)
        fake = ModuleType("faster_whisper")
        fake.WhisperModel = lambda *args, **kwargs: self.fail("Malformed PCM must not load a model")
        output = self.directory / "truncated"
        with patch.dict(sys.modules, {"faster_whisper": fake, "numpy": self.numpy}), patch.object(asr, "package_version", return_value="16.1.0"):
            result, stdout, stderr = self.run_main(output)
        self.assertEqual(result, 1)
        self.assertEqual(stdout, "")
        self.assertIn("ended before its declared frame count", stderr)
        state = json.loads((output / "transcript.json").read_text(encoding="utf-8"))
        self.assertFalse(state["complete"])
        self.assertEqual(state["chunks"], [])

    def test_help_does_not_import_or_inspect_asr_dependencies(self):
        stdout = io.StringIO()
        original_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name.split(".", 1)[0] in ("faster_whisper", "numpy", "av"):
                raise AssertionError("--help must stay dependency-free")
            return original_import(name, *args, **kwargs)

        with patch.object(sys, "argv", [str(SCRIPT_DIR / "transcribe_audio.py"), "--help"]), patch("builtins.__import__", side_effect=guarded_import), patch.object(asr, "package_version", side_effect=AssertionError("--help must not inspect installed dependencies")), contextlib.redirect_stdout(stdout):
            with self.assertRaises(SystemExit) as result:
                asr.main()
        self.assertEqual(result.exception.code, 0)
        self.assertIn("--start", stdout.getvalue())
        self.assertIn("--hotwords", stdout.getvalue())

    def test_inline_dependencies_match_the_reported_setup_command(self):
        source = (SCRIPT_DIR / "transcribe_audio.py").read_text(encoding="utf-8")
        metadata = source.split("# /// script\n", 1)[1].split("# ///\n", 1)[0]
        self.assertIn('"' + asr.ASR_REQUIREMENT + '"', metadata)
        self.assertIn('"' + asr.AV_REQUIREMENT + '"', metadata)

    def test_estimated_segment_times_stay_within_processed_audio_range(self):
        fake = ModuleType("faster_whisper")

        class FakeModel:
            def __init__(self, *args, **kwargs):
                pass

            def transcribe(self, audio, **kwargs):
                return iter([SimpleNamespace(start=-0.2, end=0.5, text="开头"),
                             SimpleNamespace(start=3.6, end=4.08, text="末句"),
                             SimpleNamespace(start=4.1, end=4.2, text="范围外")]), SimpleNamespace(language="zh", duration=4)

        fake.WhisperModel = FakeModel
        output = self.directory / "bounded-times"
        with patch.dict(sys.modules, {"faster_whisper": fake, "numpy": self.numpy}), patch.object(asr, "package_version", return_value="16.1.0"):
            result, stdout, stderr = self.run_main(output, "--start", "3", "--end", "7")
        self.assertEqual(result, 0, stderr)
        state = json.loads((output / "transcript.json").read_text())
        self.assertEqual([(item["start_seconds"], item["end_seconds"]) for item in state["chunks"]], [(3, 3.5), (6.6, 7)])
        self.assertEqual(state["cache_identity"]["pipeline_version"], 2)


if __name__ == "__main__":
    unittest.main()
