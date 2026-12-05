#!/usr/bin/env python3
"""Collect official Douyin/Xiaohongshu links into a local, offline inbox."""

import argparse
import contextlib
import datetime as dt
import hashlib
import html
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

STATUSES = ("pending", "processing", "done", "blocked", "skipped")
HOSTS = {
    "douyin": {"douyin.com", "www.douyin.com", "m.douyin.com", "iesdouyin.com", "www.iesdouyin.com"},
    "xiaohongshu": {"xiaohongshu.com", "www.xiaohongshu.com", "m.xiaohongshu.com"},
}
SHORT_HOSTS = {"v.douyin.com": "douyin", "xhslink.com": "xiaohongshu", "www.xhslink.com": "xiaohongshu"}
URL_RE = re.compile(r"https?://[^\s<>\]\)\"'，。；！？、]+", re.I)
MARKDOWN_RE = re.compile(r"\[([^\]\n]+)\]\(\s*<?(https?://[^\s<>\)]+)>?(?:\s+\"[^\"]*\")?\s*\)", re.I)
NOTE_RE = re.compile(r"(?:备注|note)\s*[:：]\s*(.*)", re.I)


def default_queue():
    if os.environ.get("XDG_CACHE_HOME"):
        base = Path(os.environ["XDG_CACHE_HOME"])
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path.home() / ".cache"
    return base / "scroll2learn" / "inbox.json"


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def clean_url(value):
    return html.unescape(value).rstrip(".,;:!?，。；：！？、)]}")


def identify(value):
    """Return platform/content ID; do not resolve short links or inspect query IDs."""
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        if parts.scheme.lower() not in {"https", "http"} or parts.username or parts.password:
            return None
        if parts.port not in (None, 80, 443):
            return None
    except ValueError:
        return None
    if host in SHORT_HOSTS and parts.path.strip("/"):
        return SHORT_HOSTS[host], None
    if host in HOSTS["douyin"]:
        match = re.fullmatch(r"/(?:share/)?(?:video|note|article)/(\d+)/?", parts.path)
        if match:
            return "douyin", match.group(1)
    if host in HOSTS["xiaohongshu"]:
        match = re.fullmatch(r"/(?:explore|discovery/item)/([0-9a-fA-F]+)/?", parts.path)
        if match:
            return "xiaohongshu", match.group(1).lower()
    return None


def stable_key(platform, content_id, url):
    if content_id:
        return platform + ":" + content_id
    return platform + ":url:" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]


def extract(text):
    markdown = list(MARKDOWN_RE.finditer(text))
    entries, ignored = [], 0
    matches = list(URL_RE.finditer(text))
    for match in matches:
        url = clean_url(match.group())
        identity = identify(url)
        if not identity:
            ignored += 1
            continue
        platform, content_id = identity
        entry = {"key": stable_key(platform, content_id, url), "platform": platform,
                 "content_id": content_id, "source_url": url}
        notes = []
        for link in markdown:
            if link.start(2) <= match.start() < link.end(2):
                label = html.unescape(link.group(1)).strip()
                if label.lower() not in {"链接", "link", "here", "抖音", "小红书", "查看"} and not URL_RE.search(label):
                    notes.append(label)
                break
        line_start = text.rfind("\n", 0, match.start()) + 1
        line_end = text.find("\n", match.end())
        line = text[line_start:line_end if line_end >= 0 else len(text)]
        # Only an explicit same-line note with one URL is unambiguous.
        if len(list(URL_RE.finditer(line))) == 1:
            note = NOTE_RE.search(line)
            if note:
                value = URL_RE.sub("", note.group(1)).strip(" \t-—;；,，()[]")
                if value and value not in notes:
                    notes.append(value)
        if notes:
            entry["user_note"] = "\n".join(notes)
        entries.append(entry)
    return entries, ignored


@contextlib.contextmanager
def queue_lock(queue, timeout=10):
    """OS-owned locks release automatically even if the writer exits unexpectedly."""
    queue.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(queue) + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    handle = os.fdopen(fd, "r+b")
    try:
        if os.fstat(fd).st_size == 0:
            handle.write(b"0")
            handle.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("inbox is busy; retry shortly")
                time.sleep(0.05)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        handle.close()


def load_queue(path):
    if not path.exists():
        return {"schema_version": 1, "items": []}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("items"), list):
        raise ValueError("invalid inbox format; existing file was not modified")
    keys = set()
    for item in data["items"]:
        if not isinstance(item, dict) or not all(field in item for field in
                ("key", "platform", "content_id", "source_url", "collected_at", "status")):
            raise ValueError("invalid inbox entry; existing file was not modified")
        if not isinstance(item["key"], str) or item["key"] in keys or item["status"] not in STATUSES:
            raise ValueError("invalid inbox key/status; existing file was not modified")
        if not all(isinstance(item[field], str) for field in ("platform", "source_url", "collected_at")):
            raise ValueError("invalid inbox entry fields; existing file was not modified")
        if item["content_id"] is not None and not isinstance(item["content_id"], str):
            raise ValueError("invalid inbox content ID; existing file was not modified")
        if any(field in item and not isinstance(item[field], str) for field in ("user_note", "status_note")):
            raise ValueError("invalid inbox note; existing file was not modified")
        keys.add(item["key"])
    return data


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                prefix="." + path.name + ".", suffix=".tmp", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def summary(item, details=False):
    result = {field: item[field] for field in ("key", "platform", "status")}
    if details:
        result["collected_at"] = item["collected_at"]
        if item.get("user_note"):
            note = item["user_note"].strip()
            result["user_note"] = note if len(note) <= 80 else note[:79] + "…"
    return result


def aware_iso(value):
    """Require an explicit timezone; never interpret naive dates in host time."""
    try:
        parsed = dt.datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except (ValueError, TypeError):
        raise argparse.ArgumentTypeError("time must be ISO 8601 with a timezone, e.g. 2026-12-06T00:00:00+08:00")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError("time must include an explicit timezone offset or Z")
    return parsed


def preferred_url(old, new, platform):
    old_query, new_query = parse_qs(urlsplit(old).query), parse_qs(urlsplit(new).query)
    if platform == "xiaohongshu" and old_query.get("xsec_token") and not new_query.get("xsec_token"):
        return old
    if old_query and not new_query:
        return old
    return new


def add(args):
    text = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8-sig")
    incoming, ignored = extract(text)
    stats = {"added": 0, "updated": 0, "duplicates": 0, "ignored_urls": ignored, "items": []}
    if not incoming:
        return stats
    with queue_lock(args.queue):
        data = load_queue(args.queue)
        by_key = {item["key"]: item for item in data["items"]}
        touched = {}
        for entry in incoming:
            if entry["key"] not in by_key:
                entry.update(collected_at=utc_now(), status="pending")
                data["items"].append(entry)
                by_key[entry["key"]] = entry
                stats["added"] += 1
            else:
                stats["duplicates"] += 1
                previous = by_key[entry["key"]]
                before = dict(previous)
                previous["source_url"] = preferred_url(previous["source_url"], entry["source_url"], entry["platform"])
                if entry.get("user_note"):
                    existing = previous.get("user_note", "").splitlines()
                    existing += [note for note in entry["user_note"].splitlines() if note not in existing]
                    previous["user_note"] = "\n".join(existing)
                if previous != before:
                    stats["updated"] += 1
            touched[entry["key"]] = by_key[entry["key"]]
        if stats["added"] or stats["updated"]:
            atomic_json(args.queue, data)
        stats["items"] = [summary(item) for item in touched.values()]
    return stats


def list_items(args):
    data = load_queue(args.queue)
    if args.since and args.before and args.since >= args.before:
        raise ValueError("since must be earlier than before")
    items = []
    for item in data["items"]:
        if args.status and item["status"] not in args.status:
            continue
        if args.since or args.before:
            try:
                collected = aware_iso(item["collected_at"])
            except argparse.ArgumentTypeError:
                raise ValueError("inbox contains a collection time without a valid explicit timezone")
            if args.since and collected < args.since:
                continue
            if args.before and collected >= args.before:
                continue
        items.append(item)
    page = items[args.offset:args.offset + args.limit]
    return {"total": len(data["items"]), "matched": len(items), "returned": len(page), "offset": args.offset,
            "items": [summary(item, details=True) for item in page]}


def get_item(args):
    data = load_queue(args.queue)
    item = next((item for item in data["items"] if item["key"] == args.key), None)
    if item is None:
        raise ValueError("key was not found in inbox")
    return {"item": item}


def set_status(args):
    with queue_lock(args.queue):
        data = load_queue(args.queue)
        item = next((item for item in data["items"] if item["key"] == args.key), None)
        if item is None:
            raise ValueError("key was not found in inbox")
        item["status"] = args.status
        item["updated_at"] = utc_now()
        if args.note is not None:
            item["status_note"] = args.note
        atomic_json(args.queue, data)
    return {"updated": 1, "item": summary(item)}


def export(args):
    data = load_queue(args.queue)
    # Export is explicit; normal commands never print complete signed URLs.
    if args.output == "-":
        json.dump(data, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return None
    output = Path(args.output).expanduser().resolve()
    if output == args.queue:
        raise ValueError("export output must differ from the inbox queue")
    atomic_json(output, data)
    return {"exported": len(data["items"])}


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("limit must be at least 1")
    return number


def nonnegative_int(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("offset must be nonnegative")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, function in (("add", add), ("list", list_items), ("get", get_item),
                           ("set-status", set_status), ("export", export)):
        command = commands.add_parser(name)
        command.add_argument("--queue", type=lambda value: Path(value).expanduser(), default=default_queue())
        command.set_defaults(run=function)
        if name == "add":
            command.add_argument("--input", required=True, help="UTF-8 text file, or - for stdin")
        elif name == "list":
            command.add_argument("--status", choices=STATUSES, action="append")
            command.add_argument("--limit", type=positive_int, default=20)
            command.add_argument("--offset", type=nonnegative_int, default=0)
            command.add_argument("--since", type=aware_iso, help="Inclusive collection time, with explicit timezone")
            command.add_argument("--before", type=aware_iso, help="Exclusive collection time, with explicit timezone")
        elif name == "get":
            command.add_argument("--key", required=True)
        elif name == "set-status":
            command.add_argument("--key", required=True)
            command.add_argument("--status", choices=STATUSES, required=True)
            command.add_argument("--note")
        else:
            command.add_argument("--output", required=True, help="JSON file, or - to explicitly export to stdout")
    args = parser.parse_args(argv)
    args.queue = args.queue.resolve()
    try:
        result = args.run(args)
        if result is not None:
            print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    except (OSError, ValueError) as error:
        print("Error: " + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
