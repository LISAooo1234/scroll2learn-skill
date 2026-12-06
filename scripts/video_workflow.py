#!/usr/bin/env python3
"""Cache video media, read selected transcript passages, and extract needed frames.

Python 3.9+, standard library; media operations additionally require FFmpeg.
URLs must come from the user's link or assets observed in the rendered page.
This helper does not discover private endpoints or read browser credentials.
"""
import argparse
import contextlib
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import wave


class WorkflowError(Exception):
    pass


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def cache_root():
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "scroll2learn"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "scroll2learn"
    return Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache"))) / "scroll2learn"


def entry_dir(args):
    pattern = r"[0-9]{1,32}" if args.platform == "douyin" else r"[0-9a-fA-F]{1,64}"
    if not re.fullmatch(pattern, args.video_id):
        raise WorkflowError("video_id 必须是抖音数字 ID 或小红书 hex ID，不能是路径或媒体 URL。")
    return Path(args.cache_dir).expanduser().resolve() / args.platform / args.video_id


def resolve_ffmpeg(explicit=None):
    candidate = explicit or os.environ.get("FFMPEG_BINARY") or shutil.which("ffmpeg")
    if candidate:
        found = shutil.which(candidate) or str(Path(candidate).expanduser())
        if Path(found).is_file():
            return found
        raise WorkflowError("指定的 FFmpeg 不存在；用 --ffmpeg 提供可执行文件路径。")
    try:
        import imageio_ffmpeg
        candidate = imageio_ffmpeg.get_ffmpeg_exe()
        if Path(candidate).is_file():
            return candidate
    except (ImportError, RuntimeError):
        pass
    raise WorkflowError("未找到 FFmpeg。安装 FFmpeg，或用 uv run --with imageio-ffmpeg 运行此脚本；也可传 --ffmpeg。")


def run_ffmpeg(binary, arguments):
    result = subprocess.run([binary, "-hide_banner", "-nostdin"] + arguments,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        # Arguments never include a remote URL: signed URLs stay in downloader memory.
        detail = result.stderr.strip()[-1200:]
        raise WorkflowError("FFmpeg 处理失败：" + detail)
    return result


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def media_info(binary, path, kind):
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        raise WorkflowError("媒体文件为空或不存在。")
    with path.open("rb") as handle:
        head = handle.read(2048).lstrip().lower()
    if head.startswith((b"<!doctype html", b"<html", b"<?xml")) or b"<html" in head[:200]:
        raise WorkflowError("下载结果是 HTML/XML 页面，不是可转录的媒体文件。")
    result = subprocess.run([binary, "-hide_banner", "-nostdin", "-i", str(path)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace")
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if not match:
        raise WorkflowError("无法读取媒体时长；不能把该文件当作完整缓存。")
    duration = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
    if not math.isfinite(duration) or duration <= 0:
        raise WorkflowError("媒体时长必须是有效正数。")
    if kind == "audio" and "Audio:" not in result.stderr:
        raise WorkflowError("提供的音频文件没有可识别音轨。")
    if kind == "video" and "Video:" not in result.stderr:
        raise WorkflowError("提供的视频文件没有可识别画面流。")
    return {"path": str(path.resolve()), "duration_seconds": duration,
            "bytes": path.stat().st_size, "sha256": file_digest(path),
            "has_audio": "Audio:" in result.stderr, "has_video": "Video:" in result.stderr}


def write_json(path, value):
    path = Path(path)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent),
                                     prefix=path.name + ".", suffix=".part", delete=False) as handle:
        temporary = Path(handle.name)
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    temporary.replace(path)


def source_page(platform, video_id, supplied=None):
    if supplied:
        parsed = urllib.parse.urlsplit(supplied)
        allowed = ({"douyin.com", "www.douyin.com", "v.douyin.com", "iesdouyin.com", "www.iesdouyin.com"}
                   if platform == "douyin" else {"xiaohongshu.com", "www.xiaohongshu.com", "xhslink.com"})
        if parsed.scheme != "https" or parsed.hostname not in allowed or parsed.username or parsed.password:
            raise WorkflowError("source-url 必须是该平台的 HTTPS 内容页面或分享链接，不能是 CDN 媒体地址。")
        return supplied
    base = "https://www.douyin.com/video/" if platform == "douyin" else "https://www.xiaohongshu.com/explore/"
    return base + video_id


def load_manifest(directory, platform):
    path = directory / "manifest.json"
    if not path.exists():
        return {"schema_version": 1, "platform": platform, "source_url": source_page(platform, directory.name), "media": {}}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise WorkflowError("缓存清单无法读取；请使用新的 --cache-dir。") from error
    if not isinstance(value, dict) or not isinstance(value.get("media"), dict):
        raise WorkflowError("缓存清单结构无效。")
    return value


def cached_media(manifest, kind):
    item = manifest.get("media", {}).get(kind)
    if not isinstance(item, dict):
        return None
    path = Path(item.get("path", ""))
    if not path.is_file() or path.stat().st_size != item.get("bytes"):
        return None
    if not math.isfinite(item.get("duration_seconds", 0)) or item.get("duration_seconds", 0) <= 0:
        return None
    if not item.get("sha256") or file_digest(path) != item["sha256"]:
        return None
    return item


def acquire_media(binary, directory, kind, url, local_file, timeout, platform):
    destination = directory / ("audio-source.media" if kind == "audio" else "video-source.media")
    partial = destination.with_suffix(destination.suffix + ".part")
    if local_file:
        source = Path(local_file).expanduser().resolve()
        if not source.is_file():
            raise WorkflowError("本地媒体文件不存在。")
        shutil.copyfile(source, partial)
    else:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise WorkflowError("媒体地址必须是观察到的 HTTPS URL；不接受 blob、文件 URL 或内嵌账号密码。")
        referer = "https://www.douyin.com/" if platform == "douyin" else "https://www.xiaohongshu.com/"
        request = urllib.request.Request(url, headers={"Referer": referer, "User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response, partial.open("wb") as handle:
                if urllib.parse.urlsplit(response.geturl()).scheme != "https":
                    raise WorkflowError("媒体下载重定向到了非 HTTPS 地址。")
                if response.status == 206:
                    raise WorkflowError("只收到部分字节响应；需要完整媒体地址。")
                expected = response.headers.get("Content-Length")
                expected = int(expected) if expected and expected.isdigit() else None
                shutil.copyfileobj(response, handle, length=1024 * 1024)
            if expected is not None and partial.stat().st_size != expected:
                raise WorkflowError("媒体下载未完成；仅保留 .part 文件，未标记成功。")
        except urllib.error.HTTPError as error:
            raise WorkflowError("媒体下载失败：HTTP " + str(error.code) + "；请刷新当前网页媒体资源。") from None
        except (urllib.error.URLError, TimeoutError) as error:
            raise WorkflowError("媒体下载发生网络错误或超时；仅保留 .part 文件。") from None
    info = media_info(binary, partial, kind)
    partial.replace(destination)
    info["path"] = str(destination.resolve())
    info["source"] = "local_file" if local_file else "observed_page_asset"
    return info


@contextlib.contextmanager
def ingest_lock(directory):
    lock = directory / ".ingest.lock"
    try:
        descriptor = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise WorkflowError("该视频缓存正在处理。若上次任务已停止，删除此视频缓存目录中的 .ingest.lock 后重试。") from None
    try:
        with os.fdopen(descriptor, "w") as handle:
            handle.write(str(os.getpid()))
        yield
    finally:
        lock.unlink(missing_ok=True)


def ingest(args):
    directory = entry_dir(args)
    directory.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(directory, args.platform)
    if args.source_url:
        manifest["source_url"] = source_page(args.platform, args.video_id, args.source_url)
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise WorkflowError("timeout 必须为有效正数。")
    binary = resolve_ffmpeg(args.ffmpeg)
    reused = []
    with ingest_lock(directory):
        for kind in ("audio", "video"):
            url, local = getattr(args, kind + "_url"), getattr(args, kind + "_file")
            existing = cached_media(manifest, kind)
            if existing and not args.refresh:
                reused.append(kind)
                continue
            if url or local:
                manifest["media"][kind] = acquire_media(binary, directory, kind, url, local, args.timeout, args.platform)
                write_json(directory / "manifest.json", manifest)
        source = cached_media(manifest, "audio") or cached_media(manifest, "video")
        if not source or not source.get("has_audio"):
            raise WorkflowError("没有完整音轨；请提供 --audio-url/--audio-file，或包含音轨的 --video-file/--video-url。")
        audio_path = directory / "audio.wav"
        old_audio = manifest.get("transcription_audio", {})
        if (old_audio.get("source_sha256") == source["sha256"] and audio_path.is_file()
                and audio_path.stat().st_size == old_audio.get("bytes")
                and old_audio.get("sha256") == file_digest(audio_path)):
            reused.append("transcription_audio")
        else:
            partial = directory / "audio.wav.part"
            run_ffmpeg(binary, ["-v", "error", "-y", "-i", source["path"], "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", str(partial)])
            with wave.open(str(partial), "rb") as handle:
                if handle.getnchannels() != 1 or handle.getframerate() != 16000 or handle.getnframes() == 0:
                    raise WorkflowError("提取出的音轨不是有效的 16kHz 单声道音频。")
                duration = handle.getnframes() / handle.getframerate()
            if abs(duration - source["duration_seconds"]) > max(0.5, source["duration_seconds"] * 0.001):
                raise WorkflowError("解码后的音轨时长与媒体清单不符；文件可能不完整，未标记成功。")
            partial.replace(audio_path)
            manifest["transcription_audio"] = {"path": str(audio_path.resolve()), "duration_seconds": duration,
                                               "bytes": audio_path.stat().st_size, "source_sha256": source["sha256"],
                                               "sha256": file_digest(audio_path)}
        write_json(directory / "manifest.json", manifest)
    emit({"platform": args.platform, "video_id": args.video_id, "cache_dir": str(directory), "source_url": manifest["source_url"],
          "manifest": str(directory / "manifest.json"), "audio": manifest["transcription_audio"],
          "has_video": bool(cached_media(manifest, "video")), "reused": reused})


def transcript_chunks(path):
    try:
        data = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
        chunks = data.get("chunks", data.get("segments"))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise WorkflowError("无法读取包含 chunks 的 transcript.json。") from error
    if not isinstance(chunks, list):
        raise WorkflowError("transcript.json 的 chunks 必须是列表。")
    clean = []
    for chunk in chunks:
        try:
            start, end = float(chunk["start_seconds"]), float(chunk["end_seconds"])
            text = str(chunk["text"]).strip()
        except (KeyError, TypeError, ValueError) as error:
            raise WorkflowError("转录段必须包含 start_seconds、end_seconds 和 text。") from error
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end < start:
            raise WorkflowError("转录时间范围无效。")
        clean.append({"start_seconds": start, "end_seconds": end, "text": text})
    clean.sort(key=lambda chunk: chunk["start_seconds"])
    duration = data.get("duration_seconds", data.get("source_duration_seconds", max((chunk["end_seconds"] for chunk in clean), default=0)))
    try:
        duration = float(duration)
    except (TypeError, ValueError):
        raise WorkflowError("转录总时长无效。") from None
    if not math.isfinite(duration) or duration < 0:
        raise WorkflowError("转录总时长无效。")
    return data, clean, duration


def stamp(value):
    seconds = int(value)
    return "%02d:%02d" % (seconds // 60, seconds % 60)


def coverage_metadata(data, chunks, duration):
    scope = data.get("scope")
    start = data.get("selected_start_seconds", data.get("requested_start_seconds"))
    end = data.get("selected_end_seconds", data.get("requested_end_seconds"))
    if scope is None:
        scope = "range" if start is not None or data.get("range_complete") else ("full" if data.get("complete") else "partial")
    return {"source_duration_seconds": duration, "scope": scope,
            "complete": data.get("complete"),
            "full_complete": bool(data.get("complete")) and scope == "full",
            "range_complete": data.get("range_complete", bool(data.get("complete")) if scope == "range" else None),
            "selected_start_seconds": start, "selected_end_seconds": end,
            "available_start_seconds": min((c["start_seconds"] for c in chunks), default=None),
            "available_end_seconds": max((c["end_seconds"] for c in chunks), default=None)}


def outline(args):
    data, chunks, duration = transcript_chunks(args.transcript)
    if args.interval <= 0 or args.chars <= 0 or args.max_items <= 0:
        raise WorkflowError("interval、chars 和 max-items 必须为正数。")
    origin = min((chunk["start_seconds"] for chunk in chunks), default=0)
    available_end = max((chunk["end_seconds"] for chunk in chunks), default=origin)
    interval = max(args.interval, math.ceil((available_end - origin) / args.max_items))
    buckets = {}
    for chunk in chunks:
        key = int((chunk["start_seconds"] - origin) // interval)
        buckets.setdefault(key, []).append(chunk)
    rows = []
    for group in buckets.values():
        start, end = group[0]["start_seconds"], max(chunk["end_seconds"] for chunk in group)
        text = " ".join(re.sub(r"\s+", " ", chunk["text"]) for chunk in group)
        rows.append({"time": stamp(start) + "–" + stamp(end), "start_seconds": start, "end_seconds": end,
                     "chunks": len(group), "snippet": text[:args.chars], "snippet_truncated": len(text) > args.chars})
    emit({**coverage_metadata(data, chunks, duration), "interval_seconds": interval,
          "kind": "time_index_with_raw_snippets", "items": rows})


def read(args):
    data, chunks, duration = transcript_chunks(args.transcript)
    if args.start is None and args.end is None and not args.query:
        raise WorkflowError("read 需要 --start/--end 或 --query，避免默认载入整份口播。")
    start, end = args.start if args.start is not None else 0, args.end if args.end is not None else duration
    if start < 0 or end < start or args.limit <= 0 or args.max_chars <= 0 or args.offset < 0:
        raise WorkflowError("读取时间范围或 limit 无效。")
    selected = [chunk for chunk in chunks if chunk["end_seconds"] > start and chunk["start_seconds"] < end
                and (not args.query or args.query.casefold() in chunk["text"].casefold())]
    page, used_chars = [], 0
    for chunk in selected[args.offset:args.offset + args.limit]:
        if page and used_chars + len(chunk["text"]) > args.max_chars:
            break
        page.append(chunk)
        used_chars += len(chunk["text"])
    more = args.offset + len(page) < len(selected)
    emit({**coverage_metadata(data, chunks, duration), "matching_chunks": len(selected), "returned_chunks": len(page),
          "offset": args.offset, "next_offset": args.offset + len(page) if more else None,
          "returned_characters": used_chars, "truncated": more, "chunks": page})


def seconds(value):
    try:
        parts = value.split(":")
        if len(parts) > 3:
            raise ValueError
        result = 0.0
        for part in parts:
            result = result * 60 + float(part)
        if not math.isfinite(result) or result < 0:
            raise ValueError
        return result
    except ValueError:
        raise argparse.ArgumentTypeError("时间应为非负秒数、MM:SS 或 HH:MM:SS。")


def frame(args):
    directory = entry_dir(args)
    manifest = load_manifest(directory, args.platform)
    video = cached_media(manifest, "video")
    if not video:
        raise WorkflowError("缓存没有完整视频画面；先取得当前页面的视频资源并 ingest --video-url，或提供 --video-file。")
    if len(args.at) > args.limit or args.limit <= 0:
        raise WorkflowError("本次截图数量超过 limit；默认最多 3 张，确有需要时显式增加 --limit。")
    binary = resolve_ffmpeg(args.ffmpeg)
    output = directory / "frames"
    output.mkdir(exist_ok=True)
    result = []
    for position in args.at:
        if position >= video["duration_seconds"]:
            raise WorkflowError("截图时间超过视频时长。")
        image = output / ("frame-%s-%010.3f.png" % (video["sha256"][:12], position))
        reused = image.is_file() and image.stat().st_size > 0
        if not reused:
            partial = image.with_suffix(".png.part")
            run_ffmpeg(binary, ["-v", "error", "-y", "-ss", str(position), "-i", video["path"], "-frames:v", "1",
                                "-f", "image2", "-vcodec", "png", "-update", "1", str(partial)])
            if not partial.is_file() or partial.stat().st_size == 0:
                raise WorkflowError("未生成截图；不能声称已查看该时间的画面。")
            partial.replace(image)
        result.append({"at_seconds": position, "time": stamp(position), "path": str(image.resolve()), "reused": reused})
    emit({"platform": args.platform, "video_id": args.video_id, "frames": result})


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    ingest_parser = commands.add_parser("ingest", help="下载或导入完整媒体，复用缓存并提取口播音轨")
    ingest_parser.add_argument("video_id")
    ingest_parser.add_argument("--platform", choices=("douyin", "xiaohongshu"), default="douyin")
    ingest_parser.add_argument("--source-url", help="保留用户实际内容页面的回访链接，不保存签名媒体 URL")
    for kind in ("audio", "video"):
        group = ingest_parser.add_mutually_exclusive_group()
        group.add_argument("--" + kind + "-url", help="从用户链接或当前网页观察到的真实 HTTPS 媒体地址")
        group.add_argument("--" + kind + "-file", help="已保存的本地媒体文件")
    ingest_parser.add_argument("--timeout", type=float, default=60)
    ingest_parser.add_argument("--cache-dir", type=Path, default=cache_root())
    ingest_parser.add_argument("--ffmpeg")
    ingest_parser.add_argument("--refresh", action="store_true", help="Explicitly replace supplied media and refresh its derived audio")
    ingest_parser.set_defaults(run=ingest)
    outline_parser = commands.add_parser("outline", help="只输出精简时间索引和原始片段摘取，不生成语义摘要")
    outline_parser.add_argument("transcript")
    outline_parser.add_argument("--interval", type=float, default=60)
    outline_parser.add_argument("--chars", type=int, default=120)
    outline_parser.add_argument("--max-items", type=int, default=30)
    outline_parser.set_defaults(run=outline)
    read_parser = commands.add_parser("read", help="按时间或关键词读取相关口播段落")
    read_parser.add_argument("transcript")
    read_parser.add_argument("--start", type=seconds)
    read_parser.add_argument("--end", type=seconds)
    read_parser.add_argument("--query")
    read_parser.add_argument("--limit", type=int, default=100)
    read_parser.add_argument("--max-chars", type=int, default=2000, help="Bound text volume rather than assuming every ASR segment is long")
    read_parser.add_argument("--offset", type=int, default=0, help="Continue a stable transcript selection using next_offset")
    read_parser.set_defaults(run=read)
    frame_parser = commands.add_parser("frame", help="只提取需要核对的对应时间画面")
    frame_parser.add_argument("video_id")
    frame_parser.add_argument("--platform", choices=("douyin", "xiaohongshu"), default="douyin")
    frame_parser.add_argument("--at", nargs="+", type=seconds, required=True)
    frame_parser.add_argument("--limit", type=int, default=3)
    frame_parser.add_argument("--cache-dir", type=Path, default=cache_root())
    frame_parser.add_argument("--ffmpeg")
    frame_parser.set_defaults(run=frame)
    args = parser.parse_args()
    try:
        args.run(args)
    except (WorkflowError, OSError, subprocess.SubprocessError, wave.Error) as error:
        emit({"ok": False, "error": str(error)})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
