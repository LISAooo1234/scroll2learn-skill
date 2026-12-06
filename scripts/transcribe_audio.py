#!/usr/bin/env python3
# /// script
# requires-python = ">=3.9"
# dependencies = [
#   "faster-whisper==1.2.1",
#   "av>=11,<17",
# ]
# ///
"""Portable, cached speech transcription with faster-whisper.

Default: small model, CPU int8, greedy decoding and VAD. Dependencies are
imported only when inference is needed, so --help and cache reuse stay light.
The --model option accepts a faster-whisper model name or local CTranslate2
model directory (model.bin), not a Hugging Face PyTorch model directory.
"""
import argparse
import hashlib
import json
import math
import os
import shlex
import sys
import tempfile
import time
import wave
from importlib.metadata import version as package_version
from pathlib import Path


ASR_REQUIREMENT = "faster-whisper==1.2.1"
AV_REQUIREMENT = "av>=11,<17"


def runtime_command():
    return " ".join(shlex.quote(x) for x in [
        "uv", "run", "--python", "3.12", "--with", ASR_REQUIREMENT,
        "--with", AV_REQUIREMENT, str(Path(__file__).resolve()), *sys.argv[1:],
    ])


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--audio", type=Path, required=True)
    p.add_argument("--output-dir", type=Path, required=True)
    p.add_argument("--model", default="small", help="Model name or local CTranslate2 directory")
    p.add_argument("--language", default="zh", help="Language code, or auto")
    p.add_argument("--hotwords", default="", help="Optional short glossary terms, such as '交叉熵 Softmax'")
    p.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    p.add_argument("--compute-type", default="int8")
    p.add_argument("--start", type=float, default=0.0, help="Absolute start in seconds")
    p.add_argument("--end", type=float, default=None, help="Absolute end in seconds")
    p.add_argument("--cache-dir", type=Path, help="Optional model download/cache directory")
    p.add_argument("--offline", action="store_true", help="Use cached/local models only")
    p.add_argument("--threads", type=int, default=4)
    p.add_argument("--force", action="store_true", help="Re-transcribe even if a matching complete cache exists")
    return p


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def checkpoint(path, value):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def timestamp(seconds):
    milliseconds = max(0, round(seconds * 1000))
    minutes, remaining = divmod(milliseconds, 60000)
    secs, millis = divmod(remaining, 1000)
    return f"{minutes:02d}:{secs:02d}.{millis:03d}"


def crop_pcm(path, output_dir, start, end):
    """Crop mono PCM16 16 kHz WAV without importing an audio library."""
    if start == 0 and end is None:
        return path, 0.0, None, False
    try:
        source = wave.open(str(path), "rb")
    except (wave.Error, EOFError) as error:
        raise ValueError(
            "Range transcription requires mono PCM16 16 kHz WAV. "
            "Convert the input to WAV first (for example, ffmpeg -i INPUT -ac 1 -ar 16000 -c:a pcm_s16le OUTPUT.wav)."
        ) from error
    with source:
        if (source.getnchannels(), source.getsampwidth(), source.getframerate(), source.getcomptype()) != (1, 2, 16000, "NONE"):
            raise ValueError("Range transcription requires mono PCM16 16 kHz WAV")
        rate = source.getframerate()
        total_frames = source.getnframes()
        first = min(total_frames, round(start * rate))
        last = min(total_frames, round(end * rate)) if end is not None else total_frames
        if first >= last:
            raise ValueError("Requested range contains no audio")
        fd, temporary_name = tempfile.mkstemp(prefix=".asr-clip-", suffix=".wav", dir=output_dir)
        os.close(fd)
        clipped = Path(temporary_name)
        try:
            source.setpos(first)
            with wave.open(str(clipped), "wb") as target:
                target.setnchannels(1)
                target.setsampwidth(2)
                target.setframerate(rate)
                remaining = last - first
                while remaining:
                    frame_count = min(remaining, rate * 30)
                    data = source.readframes(frame_count)
                    if not data:
                        raise ValueError("WAV ended before its declared frame count")
                    target.writeframesraw(data)
                    remaining -= len(data) // 2
        except BaseException:
            clipped.unlink(missing_ok=True)
            raise
        return clipped, first / rate, last / rate, True


def prepare_audio(path, numpy):
    """Use normalized PCM samples directly; let PyAV decode other formats."""
    try:
        source = wave.open(str(path), "rb")
    except (wave.Error, EOFError):
        return str(path)
    with source:
        if (source.getnchannels(), source.getsampwidth(), source.getframerate(), source.getcomptype()) != (1, 2, 16000, "NONE"):
            return str(path)
        frames = source.getnframes()
        data = source.readframes(frames)
        if not frames or len(data) != frames * 2:
            raise ValueError("PCM WAV is empty or ended before its declared frame count")
        return numpy.frombuffer(data, dtype="<i2").astype(numpy.float32) / 32768.0


def summary(state, json_path, text_path, cached):
    return {
        "ok": True, "cached": cached, "complete": state["complete"],
        "scope": state.get("scope", "full"),
        "selected_start_seconds": state.get("selected_start_seconds", 0.0),
        "selected_end_seconds": state.get("selected_end_seconds"),
        "segment_count": len(state.get("chunks", state.get("segments", []))),
        "covered_until_seconds": state.get("covered_until_seconds"),
        "transcript_json": str(json_path), "transcript_txt": str(text_path),
    }


def main():
    p = parser()
    args = p.parse_args()
    args.hotwords = args.hotwords.strip()
    if not math.isfinite(args.start) or args.start < 0 or (args.end is not None and (not math.isfinite(args.end) or args.end <= args.start)):
        p.error("--start must be non-negative and --end must be greater than --start")
    if args.threads < 1:
        p.error("--threads must be positive")
    args.audio = args.audio.expanduser().resolve()
    args.output_dir = args.output_dir.expanduser().resolve()
    if not args.audio.is_file():
        p.error(f"Audio file not found: {args.audio}")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.output_dir / "transcript.json"
    text_path = args.output_dir / "transcript.txt"
    identity = {
        "pipeline_version": 2,
        "audio_sha256": fingerprint(args.audio), "model": args.model,
        "language": args.language, "device": args.device,
        "compute_type": args.compute_type, "start": args.start, "end": args.end,
        "hotwords": args.hotwords or None,
    }
    if not args.force and json_path.is_file() and text_path.is_file():
        try:
            previous = json.loads(json_path.read_text(encoding="utf-8"))
            previous_identity = dict(previous.get("cache_identity") or {})
            previous_identity["hotwords"] = previous_identity.get("hotwords") or None
            if previous.get("complete") and previous_identity == identity:
                print(json.dumps(summary(previous, json_path, text_path, True), ensure_ascii=False))
                return 0
        except (OSError, ValueError, KeyError):
            pass
    try:
        av_version = package_version("av")
        if not 11 <= int(av_version.split(".", 1)[0]) < 17:
            print(f"Incompatible PyAV {av_version}; requires {AV_REQUIREMENT}. Run:\n{runtime_command()}", file=sys.stderr)
            return 3
        from faster_whisper import WhisperModel
        import numpy
    except (ImportError, OSError, ValueError) as error:
        print(f"Missing usable ASR runtime ({error}). Run:\n{runtime_command()}", file=sys.stderr)
        return 3
    model_path = Path(args.model).expanduser()
    if model_path.is_dir() and not (model_path / "model.bin").is_file():
        print("Local model must be a CTranslate2 directory containing model.bin; PyTorch model.safetensors is not directly compatible.", file=sys.stderr)
        return 2
    started = time.monotonic()
    working_audio = None
    cleanup = False
    state = {
        "schema_version": 1, "source_audio": str(args.audio),
        "cache_identity": identity, "model": args.model,
        "language": args.language, "device": args.device,
        "compute_type": args.compute_type,
        "selected_start_seconds": args.start, "selected_end_seconds": args.end,
        "scope": "full" if args.start == 0 and args.end is None else "range",
        "covered_until_seconds": args.start, "complete": False, "chunks": [],
    }
    try:
        try:
            with wave.open(str(args.audio), "rb") as original:
                state["source_duration_seconds"] = original.getnframes() / original.getframerate()
        except (wave.Error, EOFError):
            pass
        working_audio, offset, actual_end, cleanup = crop_pcm(args.audio, args.output_dir, args.start, args.end)
        state["selected_start_seconds"] = offset
        state["selected_end_seconds"] = actual_end
        audio_input = prepare_audio(working_audio, numpy)
        model = WhisperModel(
            args.model, device=args.device, compute_type=args.compute_type,
            cpu_threads=args.threads, num_workers=1,
            download_root=str(args.cache_dir.expanduser().resolve()) if args.cache_dir else None,
            local_files_only=args.offline,
        )
        segments, info = model.transcribe(
            audio_input, language=None if args.language == "auto" else args.language,
            beam_size=1, vad_filter=True,
            hotwords=args.hotwords or None,
        )
        state["detected_language"] = info.language
        state["audio_duration_seconds"] = info.duration
        if actual_end is None:
            state["selected_end_seconds"] = offset + info.duration
            if state["scope"] == "full":
                state["source_duration_seconds"] = info.duration
        checkpoint(json_path, state)
        last_progress = time.monotonic()
        with text_path.open("w", encoding="utf-8") as transcript:
            for segment in segments:
                segment_start = max(offset, offset + float(segment.start))
                segment_end = min(state["selected_end_seconds"], offset + float(segment.end))
                if segment_end <= segment_start:
                    continue
                item = {
                    "start_seconds": segment_start,
                    "end_seconds": segment_end,
                    "text": segment.text.strip(),
                }
                state["chunks"].append(item)
                state["covered_until_seconds"] = item["end_seconds"]
                transcript.write(f"[{timestamp(item['start_seconds'])}–{timestamp(item['end_seconds'])}] {item['text']}\n")
                transcript.flush()
                checkpoint(json_path, state)
                if time.monotonic() - last_progress >= 30:
                    print(json.dumps({"stage":"transcribing","covered_until_seconds":round(item["end_seconds"], 2),"segments":len(state["chunks"])}), file=sys.stderr, flush=True)
                    last_progress = time.monotonic()
        state["complete"] = True
        state["covered_until_seconds"] = state["selected_end_seconds"]
        state["elapsed_seconds"] = round(time.monotonic() - started, 2)
        checkpoint(json_path, state)
        print(json.dumps(summary(state, json_path, text_path, False), ensure_ascii=False))
        return 0
    except (KeyboardInterrupt, Exception) as error:
        state["complete"] = False
        state["error"] = f"{type(error).__name__}: {error}"
        checkpoint(json_path, state)
        print(f"Transcription stopped: {type(error).__name__}: {error}", file=sys.stderr)
        return 130 if isinstance(error, KeyboardInterrupt) else 1
    finally:
        if cleanup and working_audio is not None:
            working_audio.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
