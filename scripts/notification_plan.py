#!/usr/bin/env python3
"""Plan learning-only notifications; deliver only after an explicit send or host ack."""
import argparse
import contextlib
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def default_state_dir():
    if os.environ.get("XDG_CACHE_HOME"):
        base = Path(os.environ["XDG_CACHE_HOME"])
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path.home() / ".cache"
    return base / "scroll2learn" / "notifications"


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode("utf-8")).hexdigest()


def atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent,
                                         prefix="." + path.name, suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_json(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def read_ledger(directory):
    path = directory / "ledger.json"
    if not path.exists():
        return {"schema_version": 1, "deliveries": {}, "notified": {}}
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or value.get("schema_version") != 1
            or not isinstance(value.get("deliveries"), dict) or not isinstance(value.get("notified"), dict)):
        raise ValueError("invalid notification ledger; existing file was not modified")
    return value


@contextlib.contextmanager
def ledger_lock(directory, timeout=10):
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(directory / "ledger.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+b") as handle:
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
                    raise TimeoutError("notification ledger is busy")
                time.sleep(0.05)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)


def single_line(value, limit):
    return " ".join(str(value).split())[:limit]


def route_from(args):
    if args.channel == "local":
        if args.user_id or args.chat_id or args.identity:
            raise ValueError("local plans do not take a Feishu recipient or identity")
        return {"channel": "local"}
    if bool(args.user_id) == bool(args.chat_id) or not args.identity:
        raise ValueError("Feishu requires exactly one --user-id/--chat-id and an explicit --identity")
    return {"channel": "feishu", "recipient_type": "user" if args.user_id else "chat",
            "recipient_id": args.user_id or args.chat_id, "identity": args.identity}


def public_plan(record, directory, **extra):
    status = record["status"]
    return {"ok": True, "should_notify": status == "planned", "confirmed": status == "sent",
            "status": status, "channel": record["route"]["channel"],
            "delivery_key": record["delivery_key"], "idempotency_key": record["delivery_key"],
            "count": len(record["candidate_keys"]), "candidate_keys": record["candidate_keys"],
            "plan_path": str(directory / "plans" / (record["delivery_key"] + ".json")),
            "body_path": str(directory / "messages" / (record["delivery_key"] + ".md")),
            "requires_confirmation": status in ("sending", "unknown"), **extra}


def plan(args):
    raw = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8-sig")
    data = json.loads(raw)
    candidates = data if isinstance(data, list) else data.get("candidates") if isinstance(data, dict) else None
    if not isinstance(candidates, list):
        raise ValueError("input must be a candidate list or an object containing candidates")
    unique = {}
    for item in candidates:
        if not isinstance(item, dict) or item.get("relevance") != "learning" or item.get("notified", False):
            continue
        key, source = item.get("key"), item.get("source_url")
        if not isinstance(key, str) or not key or not isinstance(source, str):
            raise ValueError("learning candidates require key and source_url")
        parsed = urlsplit(source)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or any(c in source for c in "\r\n"):
            raise ValueError("candidate source_url must be a content URL without embedded credentials")
        unique.setdefault(key, {"key": key, "title": single_line(item.get("title") or "未命名知识内容", 100),
                                "source_url": source, "reason": single_line(item.get("reason") or "", 200)})
    if not unique:
        return {"ok": True, "should_notify": False, "confirmed": False, "count": 0, "candidate_keys": []}
    route = route_from(args)
    directory = args.state_dir.expanduser().resolve()
    route_id = digest(route)
    with ledger_lock(directory):
        ledger = read_ledger(directory)
        notified = set(ledger["notified"].get(route_id, []))
        eligible = {key: item for key, item in unique.items() if key not in notified}
        if not eligible:
            return {"ok": True, "should_notify": False, "confirmed": False, "count": 0, "candidate_keys": []}
        selected = list(eligible)[:args.max_items]
        delivery_key = "skn-" + digest({"route": route, "keys": sorted(selected)})[:40]
        if delivery_key in ledger["deliveries"]:
            return public_plan(ledger["deliveries"][delivery_key], directory, reused=True)
        # Never repackage a pending/failed/unknown delivery under a new key.
        reserved = set()
        for previous in ledger["deliveries"].values():
            if previous.get("route") == route and previous.get("status") != "sent":
                reserved.update(previous["candidate_keys"])
        selected = [key for key in selected if key not in reserved]
        if not selected:
            return {"ok": True, "should_notify": False, "confirmed": False, "count": 0,
                    "candidate_keys": [], "status": "reserved", "reserved_count": len(eligible)}
        delivery_key = "skn-" + digest({"route": route, "keys": sorted(selected)})[:40]
        lines = ["发现值得学习的新内容", ""]
        for number, key in enumerate(selected, 1):
            item = eligible[key]
            lines.append(str(number) + ". " + item["title"])
            if item["reason"]:
                lines.append("推荐理由：" + item["reason"])
            lines.extend(["原文：" + item["source_url"], ""])
        lines.append("根据列表标题/描述筛选，尚未完整读取正文或口播；可继续选择一条讲解。")
        body = "\n".join(lines).rstrip() + "\n"
        record = {"schema_version": 1, "delivery_key": delivery_key, "route": route,
                  "candidate_keys": selected, "status": "planned", "created_at": now(),
                  "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest()}
        atomic_write(directory / "messages" / (delivery_key + ".md"), body)
        save_json(directory / "plans" / (delivery_key + ".json"), record)
        ledger["deliveries"][delivery_key] = record
        save_json(directory / "ledger.json", ledger)
        return public_plan(record, directory, reused=False, deferred_count=len(eligible) - len(selected))


def acknowledge(ledger, record, message_id, evidence):
    record.update(status="sent", message_id=message_id, evidence=evidence, updated_at=now())
    route_id = digest(record["route"])
    previous = set(ledger["notified"].get(route_id, []))
    ledger["notified"][route_id] = sorted(previous.union(record["candidate_keys"]))


def parse_envelope(value):
    try:
        parsed = json.loads(value.strip())
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def send(args):
    path = args.plan.expanduser().resolve()
    saved = json.loads(path.read_text(encoding="utf-8"))
    key = saved.get("delivery_key")
    if (not isinstance(key, str) or not key.startswith("skn-") or len(key) != 44
            or path.name != key + ".json" or path.parent.name != "plans"):
        raise ValueError("use the plan_path generated by the plan command")
    directory = path.parent.parent
    with ledger_lock(directory):
        ledger = read_ledger(directory)
        record = ledger["deliveries"].get(key)
        if record is None:
            raise ValueError("plan is not registered in the delivery ledger")
        body = (directory / "messages" / (key + ".md")).read_text(encoding="utf-8")
        if hashlib.sha256(body.encode("utf-8")).hexdigest() != record["body_sha256"]:
            raise ValueError("notification body changed after planning; do not send it")
        if record["status"] == "sent":
            return public_plan(record, directory, sent=True, reused=True, message_id=record.get("message_id"),
                               notified_keys=record["candidate_keys"])
        route = record["route"]
        if args.ack:
            if route["channel"] == "feishu" and not args.message_id:
                raise ValueError("acknowledging a Feishu delivery requires a verified --message-id")
            acknowledge(ledger, record, args.message_id, "host_ack")
            save_json(directory / "ledger.json", ledger)
            return public_plan(record, directory, sent=True, acknowledged=True, notified_keys=record["candidate_keys"])
        if not args.send:
            return public_plan(record, directory, dry_run=True, sent=False)
        if record["status"] in ("sending", "unknown"):
            return {"ok": False, "should_notify": False, "confirmed": False, "sent": False,
                    "status": record["status"], "delivery_key": key, "requires_confirmation": True}
        if route["channel"] == "local":
            raise ValueError("local delivery belongs to the host; consume body_path and use --ack only after successful delivery")
        record.update(status="sending", updated_at=now())
        save_json(directory / "ledger.json", ledger)
    command = ["lark-cli", "im", "+messages-send", "--" + route["recipient_type"] + "-id", route["recipient_id"],
               "--as", route["identity"], "--text", "-", "--idempotency-key", key, "--format", "json"]
    message_id, state, detail = None, "unknown", "unconfirmed_response"
    try:
        result = subprocess.run(command, input=body, capture_output=True, encoding="utf-8",
                                timeout=args.timeout, shell=False)
        response = parse_envelope(result.stdout if result.returncode == 0 else result.stderr)
        response_data = response.get("data")
        if (result.returncode == 0 and response.get("ok") is True and isinstance(response_data, dict)
                and isinstance(response_data.get("message_id"), str) and response_data["message_id"]):
            message_id, state, detail = response_data["message_id"], "sent", "api_confirmed"
        elif response.get("ok") is False and isinstance(response.get("error"), dict):
            error = response["error"]
            if error.get("type") in ("authorization", "validation", "usage", "permission", "api") and error.get("code") != 230049:
                state, detail = "failed", "rejected_request"
    except subprocess.TimeoutExpired:
        detail = "timeout_outcome_unknown"
    except OSError:
        state, detail = "failed", "cli_unavailable"
    with ledger_lock(directory):
        ledger = read_ledger(directory)
        record = ledger["deliveries"][key]
        if state == "sent":
            acknowledge(ledger, record, message_id, detail)
        elif record["status"] != "sent":
            record.update(status=state, status_detail=detail, updated_at=now())
        save_json(directory / "ledger.json", ledger)
        status = record["status"]
        return {"ok": status == "sent", "should_notify": False, "confirmed": status == "sent", "sent": status == "sent",
                "status": status, "delivery_key": key, "message_id": record.get("message_id"),
                "notified_keys": record["candidate_keys"] if status == "sent" else [],
                "requires_confirmation": status == "unknown"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("plan", help="create a learning-only message file; no network or delivery")
    make.add_argument("input", help="candidate JSON file, or - for stdin")
    make.add_argument("--state-dir", type=Path, default=default_state_dir())
    make.add_argument("--channel", choices=("local", "feishu"), default="local")
    recipient = make.add_mutually_exclusive_group()
    recipient.add_argument("--user-id")
    recipient.add_argument("--chat-id")
    make.add_argument("--identity", choices=("bot", "user"))
    make.add_argument("--max-items", type=int, default=5)
    make.set_defaults(run=plan)
    deliver = commands.add_parser("send", help="preview by default; explicit --send or successful host --ack only")
    deliver.add_argument("plan", type=Path)
    mode = deliver.add_mutually_exclusive_group()
    mode.add_argument("--send", action="store_true")
    mode.add_argument("--ack", action="store_true", help="host has confirmed successful delivery; does not itself send")
    deliver.add_argument("--message-id", help="verified message ID for acknowledging an uncertain Feishu outcome")
    deliver.add_argument("--timeout", type=float, default=30)
    deliver.set_defaults(run=send)
    args = parser.parse_args(argv)
    if args.command == "plan" and args.max_items < 1:
        parser.error("--max-items must be positive")
    if args.command == "send" and (not math.isfinite(args.timeout) or args.timeout <= 0 or args.message_id and not args.ack):
        parser.error("timeout must be positive; --message-id requires --ack")
    try:
        result = args.run(args)
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        return 0 if result.get("ok") else 1
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"ok": False, "should_notify": False, "confirmed": False,
                          "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
