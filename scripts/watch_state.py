#!/usr/bin/env python3
"""Offline incremental state for explicitly configured social-content watches."""

import argparse
import contextlib
import datetime as dt
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlsplit
import uuid

CLASSES = ("unknown", "learning", "other")
RELEVANCE = {"unknown": "uncertain", "learning": "learning", "other": "not_learning"}
PLATFORMS = {"douyin": "douyin", "xiaohongshu": "xiaohongshu", "xhs": "xiaohongshu"}
HOSTS = {
    "douyin": {"douyin.com", "www.douyin.com", "m.douyin.com", "v.douyin.com", "iesdouyin.com", "www.iesdouyin.com"},
    "xiaohongshu": {"xiaohongshu.com", "www.xiaohongshu.com", "m.xiaohongshu.com", "xhslink.com", "www.xhslink.com"},
}


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def default_state():
    if os.environ.get("XDG_CACHE_HOME"):
        base = Path(os.environ["XDG_CACHE_HOME"])
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path.home() / ".cache"
    return base / "scroll2learn" / "watch-state.json"


def platform(value):
    if not isinstance(value, str) or value.strip().lower() not in PLATFORMS:
        raise ValueError("platform must be douyin or xiaohongshu (xhs is accepted)")
    return PLATFORMS[value.strip().lower()]


def nonempty(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(field + " must be a nonempty string")
    return value.strip()


def source_id(name, source_key):
    return name + ":" + source_key


def candidate_id(name, content_id):
    return name + ":" + content_id


@contextlib.contextmanager
def lock_state(path, timeout=10):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path) + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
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
                    raise TimeoutError("watch state is busy; retry shortly")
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


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", prefix="." + path.name + ".",
                suffix=".tmp", dir=path.parent, delete=False) as handle:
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


def load(path):
    if not path.exists():
        return {"schema_version": 1, "sources": {}, "candidates": {}, "notified_ids": {}, "dismissed_ids": {}}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not all(
            isinstance(data.get(field), dict) for field in ("sources", "candidates", "notified_ids")):
        raise ValueError("invalid watch-state format; existing file was not modified")
    # Earlier schema-v1 files can be extended without treating arbitrary source
    # baselines as globally dismissed content.
    data.setdefault("dismissed_ids", {})
    if not isinstance(data["dismissed_ids"], dict):
        raise ValueError("invalid dismissed IDs; existing file was not modified")
    for source in data["sources"].values():
        if not isinstance(source, dict) or not isinstance(source.get("baseline_established"), bool) or not isinstance(source.get("seen_ids"), list):
            raise ValueError("invalid source state; existing file was not modified")
        if not all(isinstance(value, str) for value in source["seen_ids"]):
            raise ValueError("invalid seen IDs; existing file was not modified")
        platform(source.get("platform"))
        nonempty(source.get("source_key"), "source_key")
    for identity, item in data["candidates"].items():
        if not isinstance(item, dict) or item.get("status") != "pending" or item.get("classification") not in CLASSES or not isinstance(item.get("sources"), list):
            raise ValueError("invalid candidate state; existing file was not modified")
        platform(item.get("platform"))
        nonempty(item.get("key"), "candidate key")
        nonempty(item.get("content_id"), "content_id")
        if identity != item["key"] or identity != candidate_id(item["platform"], item["content_id"]):
            raise ValueError("invalid candidate identity; existing file was not modified")
        if not all(isinstance(item.get(field), str) for field in ("source_url", "title", "author", "caption")):
            raise ValueError("invalid candidate fields; existing file was not modified")
        if not item["sources"] or not all(isinstance(key, str) and key.strip() for key in item["sources"]):
            raise ValueError("invalid candidate sources; existing file was not modified")
    for field in ("notified_ids", "dismissed_ids"):
        for name, ids in data[field].items():
            platform(name)
            if not isinstance(ids, list) or not all(isinstance(value, str) for value in ids):
                raise ValueError("invalid finalized IDs; existing file was not modified")
    return data


def ensure_source(data, name, key):
    identity = source_id(name, key)
    if identity not in data["sources"]:
        data["sources"][identity] = {"platform": name, "source_key": key, "baseline_established": False,
            "baseline_at": None, "seen_ids": [], "last_checked_at": None, "last_success_at": None, "last_error": None}
    return data["sources"][identity]


def known_ids(data):
    """Only completed decisions suppress content globally, never another baseline."""
    known = {name: set(ids) for name, ids in data["notified_ids"].items()}
    for name, ids in data["dismissed_ids"].items():
        known.setdefault(name, set()).update(ids)
    return known


def read_snapshot(args):
    text = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8-sig")
    rows = json.loads(text)
    if not isinstance(rows, list):
        raise ValueError("snapshot must be a JSON array of content records")
    explicit = None
    if args.platform is not None or args.source_key is not None:
        if args.platform is None or args.source_key is None:
            raise ValueError("provide both --platform and --source-key")
        explicit = (platform(args.platform), nonempty(args.source_key, "source_key"))
    if not rows and explicit is None:
        raise ValueError("empty snapshot needs --platform and --source-key to confirm a successful empty scan")
    groups = {explicit: {}} if explicit else {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("each snapshot record must be an object")
        name = platform(row.get("platform"))
        key = nonempty(row.get("source_key"), "source_key")
        if explicit and (name, key) != explicit:
            raise ValueError("snapshot contains a source outside the explicitly selected source")
        content = row.get("content_id")
        if isinstance(content, int) and not isinstance(content, bool):
            content = str(content)
        content = nonempty(content, "content_id (a real ID read from the source, never a guessed short-link ID)")
        if name == "xiaohongshu":
            content = content.lower()
        url = nonempty(row.get("source_url"), "source_url")
        try:
            parts = urlsplit(url)
            valid_url = parts.scheme in {"http", "https"} and parts.hostname in HOSTS[name] and not parts.username and not parts.password
        except ValueError:
            valid_url = False
        if not valid_url:
            raise ValueError("source_url must be a normal official content/share URL for the platform")
        item = {"platform": name, "content_id": content, "source_url": url}
        for field in ("title", "author", "caption"):
            value = row.get(field, "")
            if value is None:
                value = ""
            if not isinstance(value, str):
                raise ValueError(field + " must be a string")
            item[field] = value
        items = groups.setdefault((name, key), {})
        if content in items:
            merge_metadata(items[content], item)
        else:
            items[content] = item
    return groups


def preferred_url(old, new, name):
    old_query, new_query = parse_qs(urlsplit(old).query), parse_qs(urlsplit(new).query)
    if name == "xiaohongshu" and old_query.get("xsec_token") and not new_query.get("xsec_token"):
        return old
    return old if old_query and not new_query else new


def merge_metadata(previous, item):
    previous["source_url"] = preferred_url(previous["source_url"], item["source_url"], item["platform"])
    for field in ("title", "author", "caption"):
        if item[field].strip():
            previous[field] = item[field]


def put_candidate(data, item, key, timestamp):
    identity = candidate_id(item["platform"], item["content_id"])
    created = identity not in data["candidates"]
    if created:
        data["candidates"][identity] = dict(item, key=identity, sources=[key], status="pending",
            classification="unknown", first_seen_at=timestamp, last_seen_at=timestamp)
    else:
        previous = data["candidates"][identity]
        merge_metadata(previous, item)
        if key not in previous["sources"]:
            previous["sources"].append(key)
        previous["last_seen_at"] = timestamp
    return created


def candidate_page(args, data):
    items = list(data["candidates"].values())
    if args.relevance:
        items = [item for item in items if RELEVANCE[item["classification"]] == args.relevance]
    if args.unreviewed:
        items = [item for item in items if not item.get("reviewed_at")]
    page = items[args.offset:args.offset + args.limit]
    end = args.offset + len(page)
    metadata = {"total": len(items), "returned": len(page), "offset": args.offset,
                "truncated": len(page) < len(items), "next_offset": end if end < len(items) else None}
    output = Path(args.candidates_output).expanduser().resolve() if args.candidates_output else (
        args.state.parent / "watch-candidates" / ("candidates-" + uuid.uuid4().hex + ".json"))
    if output == args.state:
        raise ValueError("candidate output must differ from watch-state file")
    atomic_json(output, {"schema_version": 1, "generated_at": now(), **metadata,
                        "candidates": [export_candidate(item) for item in page]})
    summaries = [{"key": item["key"], "platform": item["platform"],
                  "title": " ".join(item["title"].split())[:100],
                  "relevance": RELEVANCE[item["classification"]],
                  "reviewed": bool(item.get("reviewed_at"))} for item in page]
    return {**metadata, "items": summaries, "candidate_file": str(output)}


def export_candidate(item):
    return dict(item, relevance=RELEVANCE[item["classification"]], reason=item.get("review_note", ""), notified=False)


def scan(args):
    groups = read_snapshot(args)  # Validate all rows before touching the baseline.
    if args.window_size is not None and len(groups) != 1:
        raise ValueError("--window-size describes one source; scan sources separately")
    if args.candidates_output and Path(args.candidates_output).expanduser().resolve() == args.state:
        raise ValueError("candidate output must differ from watch-state file")
    stats = {"sources_scanned": len(groups), "baselines_created": 0, "baseline_items": 0,
             "new_candidates": 0, "suppressed": 0}
    timestamp = now()
    with lock_state(args.state):
        data = load(args.state)
        known = known_ids(data)
        # An existing source's new item must not be swallowed by a new source's
        # baseline if both sources happen to contain it in the same snapshot.
        ordered = sorted(groups.items(), key=lambda pair: not data["sources"].get(
            source_id(*pair[0]), {}).get("baseline_established", False))
        for (name, key), items in ordered:
            source = ensure_source(data, name, key)
            first = not source["baseline_established"]
            if first:
                source["baseline_established"] = True
                source["baseline_at"] = timestamp
                stats["baselines_created"] += 1
            seen = set(source["seen_ids"])
            global_seen = known.setdefault(name, set())
            for content, item in items.items():
                identity = candidate_id(name, content)
                if identity in data["candidates"]:
                    # Another source's new candidate must survive this source's first baseline.
                    put_candidate(data, item, key, timestamp)
                elif content in seen or content in global_seen:
                    seen.add(content)
                    stats["suppressed"] += 1
                elif first and not args.include_existing:
                    seen.add(content)
                    stats["baseline_items"] += 1
                else:
                    stats["new_candidates"] += int(put_candidate(data, item, key, timestamp))
            source.update(seen_ids=sorted(seen), last_checked_at=timestamp, last_success_at=timestamp, last_error=None,
                          coverage=args.coverage, coverage_complete=args.coverage == "complete",
                          anchor_found={"yes": True, "no": False, "unknown": None}[args.anchor_found],
                          window_size=args.window_size if args.window_size is not None else len(items))
            if args.coverage == "complete":
                source["last_complete_at"] = timestamp
        atomic_json(args.state, data)
        stats["pending"] = len(data["candidates"])
        stats.update(coverage=args.coverage, coverage_complete=args.coverage == "complete",
                     anchor_found={"yes": True, "no": False, "unknown": None}[args.anchor_found])
        stats.update(candidate_page(args, data))
    return stats


def record_error(args):
    name, key = platform(args.platform), nonempty(args.source_key, "source_key")
    with lock_state(args.state):
        data = load(args.state)
        source = ensure_source(data, name, key)
        source["last_checked_at"] = now()
        source["last_error"] = {"at": source["last_checked_at"], "message": args.error}
        atomic_json(args.state, data)
    return {"recorded_error": True, "platform": name, "source_key": key,
            "baseline_established": source["baseline_established"], "pending": len(data["candidates"])}


def finish(data, item, notified):
    for key in item["sources"]:
        source = ensure_source(data, item["platform"], key)
        source["seen_ids"] = sorted(set(source["seen_ids"]) | {item["content_id"]})
    ids = data["notified_ids" if notified else "dismissed_ids"].setdefault(item["platform"], [])
    if item["content_id"] not in ids:
        ids.append(item["content_id"])
        ids.sort()
    del data["candidates"][item["key"]]


def review(args):
    classification = args.classification if args.classification else next(
        key for key, value in RELEVANCE.items() if value == args.relevance)
    with lock_state(args.state):
        data = load(args.state)
        item = data["candidates"].get(args.key)
        if item is None:
            raise ValueError("key is not a pending candidate")
        item.update(classification=classification, reviewed_at=now())
        if args.note is not None:
            item["review_note"] = args.note
        if classification == "other":
            finish(data, item, notified=False)
        atomic_json(args.state, data)
    return {"key": args.key, "classification": classification, "relevance": RELEVANCE[classification],
            "status": "skipped" if classification == "other" else "pending"}


def mark_notified(args):
    keys = list(dict.fromkeys(args.key))
    with lock_state(args.state):
        data = load(args.state)
        items, already = [], []
        for key in keys:
            item = data["candidates"].get(key)
            if item is not None:
                if item["classification"] != "learning":
                    raise ValueError("candidate must be classified learning before mark-notified")
                items.append(item)
            else:
                name, separator, content = key.partition(":")
                if separator and content in data["notified_ids"].get(name, []):
                    already.append(key)
                else:
                    raise ValueError("key is not a pending or already-notified candidate")
        for item in items:
            finish(data, item, notified=True)
        if items:
            atomic_json(args.state, data)
    return {"marked_notified": len(items), "already_notified": len(already), "keys": keys,
            "pending": len(data["candidates"])}


def pending(args):
    data = load(args.state)
    return {"pending": len(data["candidates"]), **candidate_page(args, data)}


def get(args):
    item = load(args.state)["candidates"].get(args.key)
    if item is None:
        raise ValueError("key is not a pending candidate")
    return {"candidate": export_candidate(item)}


def status(args):
    data = load(args.state)
    summaries = []
    for source in data["sources"].values():
        summaries.append({field: source[field] for field in ("platform", "source_key", "baseline_established",
            "baseline_at", "last_checked_at", "last_success_at")})
        summaries[-1].update(seen_count=len(source["seen_ids"]), has_error=source["last_error"] is not None)
        summaries[-1].update(coverage=source.get("coverage", "unknown"),
                             coverage_complete=source.get("coverage_complete", False),
                             anchor_found=source.get("anchor_found"), window_size=source.get("window_size"),
                             last_complete_at=source.get("last_complete_at"))
    return {"sources": summaries, "pending": len(data["candidates"]),
            "notified_count": sum(len(ids) for ids in data["notified_ids"].values()),
            "dismissed_count": sum(len(ids) for ids in data["dismissed_ids"].values())}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    functions = (("scan", scan), ("record-error", record_error), ("review", review),
                 ("mark-notified", mark_notified), ("pending", pending), ("get", get), ("status", status))
    for name, function in functions:
        command = commands.add_parser(name)
        command.add_argument("--state", type=lambda value: Path(value).expanduser(), default=default_state())
        command.set_defaults(run=function)
        if name == "scan":
            command.add_argument("--input", required=True, help="Successful snapshot JSON file, or - for stdin")
            command.add_argument("--include-existing", action="store_true", help="Also classify unseen items on a source's first scan")
            command.add_argument("--platform")
            command.add_argument("--source-key")
            command.add_argument("--coverage", choices=("complete", "partial", "unknown"), default="unknown",
                                 help="Observed source coverage; successful reads default to unknown, not complete")
            command.add_argument("--anchor-found", choices=("yes", "no", "unknown"), default="unknown")
            command.add_argument("--window-size", type=int, help="Observed window size for one source")
        if name in {"scan", "pending"}:
            command.add_argument("--candidates-output", help="Explicit private JSON output file; default is a unique cache file")
            command.add_argument("--limit", type=int, default=20, help="Maximum candidates in stdout and the output file (default 20)")
            command.add_argument("--offset", type=int, default=0)
            command.add_argument("--relevance", choices=tuple(RELEVANCE.values()))
            command.add_argument("--unreviewed", action="store_true", help="Only candidates without a recorded review")
        if name == "record-error":
            command.add_argument("--platform", required=True)
            command.add_argument("--source-key", required=True)
            command.add_argument("--error", required=True)
        if name in {"review", "get"}:
            command.add_argument("--key", required=True)
        if name == "review":
            choice = command.add_mutually_exclusive_group(required=True)
            choice.add_argument("--classification", choices=CLASSES)
            choice.add_argument("--relevance", choices=tuple(RELEVANCE.values()))
            command.add_argument("--note", "--reason", dest="note")
        if name == "mark-notified":
            command.add_argument("--key", required=True, action="append", help="Repeat to confirm a successfully sent batch")
    args = parser.parse_args(argv)
    if args.command in {"scan", "pending"} and (args.limit < 1 or args.offset < 0):
        parser.error("--limit must be positive and --offset nonnegative")
    if args.command == "scan" and args.window_size is not None and args.window_size < 0:
        parser.error("--window-size must be nonnegative")
    args.state = args.state.resolve()
    try:
        print(json.dumps(args.run(args), ensure_ascii=False, separators=(",", ":")))
    except (OSError, ValueError) as error:
        print("Error: " + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
