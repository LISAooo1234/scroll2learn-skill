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


sys.dont_write_bytecode = True
SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "notification_plan.py"
if not SCRIPT.is_file():
    SCRIPT = Path(__file__).with_name("notification_plan.py")
spec = importlib.util.spec_from_file_location("notification_plan", SCRIPT)
notify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notify)


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.state = self.directory / "state"
        self.input = self.directory / "candidates.json"

    def candidate(self, key="douyin:123", **extra):
        return {"key": key, "source_url": "https://www.douyin.com/video/123?xsec_token=TEST_ONLY",
                "title": "Agent记忆讲解", "relevance": "learning", "reason": "解释记忆的适用条件",
                "notified": False, **extra}

    def call(self, *argv, expect=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = notify.main(list(argv))
        self.assertEqual(code, expect, stderr.getvalue() or stdout.getvalue())
        return json.loads(stdout.getvalue() or stderr.getvalue())

    def plan(self, candidates, channel="local"):
        self.input.write_text(json.dumps({"candidates": candidates}), encoding="utf-8")
        args = ["plan", str(self.input), "--state-dir", str(self.state), "--channel", channel]
        if channel == "feishu":
            args += ["--user-id", "ou_TEST_RECIPIENT", "--identity", "bot"]
        return self.call(*args)

    def ledger(self):
        return json.loads((self.state / "ledger.json").read_text(encoding="utf-8"))

    def seed_delivery_status(self, plan, status):
        ledger = self.ledger()
        ledger["deliveries"][plan["delivery_key"]]["status"] = status
        (self.state / "ledger.json").write_text(json.dumps(ledger), encoding="utf-8")

    def test_no_learning_candidates_produce_no_message_or_subprocess(self):
        for candidates in ([], [self.candidate(relevance="not_learning")],
                           [self.candidate(relevance="uncertain")], [self.candidate(notified=True)]):
            with self.subTest(candidates=candidates), patch.object(notify.subprocess, "run") as process:
                result = self.plan(candidates)
                self.assertFalse(result["should_notify"])
                self.assertNotIn("body_path", result)
                self.assertFalse(self.state.exists())
                process.assert_not_called()

    def test_plan_deduplicates_and_default_send_is_only_preview(self):
        with patch.object(notify.subprocess, "run") as process:
            result = self.plan([self.candidate(), self.candidate(), self.candidate(key="douyin:456")], "feishu")
            self.assertEqual(result["count"], 2)
            self.assertNotIn("TEST_ONLY", json.dumps(result))
            self.assertEqual(len(result["idempotency_key"]), 44)
            body = Path(result["body_path"]).read_text(encoding="utf-8")
            self.assertIn("TEST_ONLY", body)
            self.assertIn("尚未完整读取正文或口播", body)
            preview = self.call("send", result["plan_path"])
            self.assertTrue(preview["dry_run"])
            self.assertFalse(preview["sent"])
            self.assertFalse(preview["confirmed"])
            process.assert_not_called()
        repeated = self.plan([self.candidate(key="douyin:456"), self.candidate()], "feishu")
        self.assertTrue(repeated["reused"])
        self.assertEqual(repeated["delivery_key"], result["delivery_key"])

    def test_empty_feishu_plan_does_not_require_delivery_configuration(self):
        for candidates in ([], [self.candidate(relevance="not_learning")], [self.candidate(notified=True)]):
            with self.subTest(candidates=candidates), patch.object(notify.subprocess, "run") as process:
                self.input.write_text(json.dumps({"candidates": candidates}), encoding="utf-8")
                result = self.call("plan", str(self.input), "--state-dir", str(self.state), "--channel", "feishu")
                self.assertFalse(result["should_notify"])
                self.assertNotIn("body_path", result)
                self.assertFalse(self.state.exists())
                process.assert_not_called()

    def test_success_requires_cli_envelope_and_records_persistent_ledger(self):
        plan = self.plan([self.candidate()], "feishu")
        success = subprocess.CompletedProcess([], 0, '{"ok":true,"data":{"message_id":"om_TEST"}}', "")
        with patch.object(notify.subprocess, "run", return_value=success) as process:
            sent = self.call("send", plan["plan_path"], "--send", "--candidates", str(self.input))
            repeated = self.call("send", plan["plan_path"], "--send", "--candidates", str(self.input))
        self.assertTrue(sent["confirmed"])
        self.assertEqual(sent["notified_keys"], ["douyin:123"])
        self.assertEqual(sent["message_id"], "om_TEST")
        self.assertTrue(repeated["reused"])
        self.assertEqual(process.call_count, 1)
        command = process.call_args.args[0]
        self.assertIn("--text", command)
        self.assertNotIn("--markdown", command)
        self.assertEqual(command[command.index("--text") + 1], "-")
        self.assertEqual(command[command.index("--idempotency-key") + 1], plan["delivery_key"])
        self.assertFalse(process.call_args.kwargs["shell"])
        self.assertIn("原文：", process.call_args.kwargs["input"])
        self.assertEqual(self.ledger()["deliveries"][plan["delivery_key"]]["status"], "sent")
        self.assertFalse(self.plan([self.candidate()], "feishu")["should_notify"])

    def test_known_error_and_unknown_outcome_never_claim_success(self):
        for outcome in ("rejected", "old_envelope", "timeout"):
            with self.subTest(outcome=outcome):
                # Separate delivery state to exercise each outcome independently.
                self.state = self.directory / outcome
                plan = self.plan([self.candidate()], "feishu")
                if outcome == "rejected":
                    response = subprocess.CompletedProcess([], 1, "", '{"ok":false,"error":{"type":"authorization","code":99991679}}')
                    settings = {"return_value": response}
                elif outcome == "old_envelope":
                    settings = {"return_value": subprocess.CompletedProcess([], 0, '{"code":0,"data":{"message_id":"om_TEST"}}', "")}
                else:
                    settings = {"side_effect": subprocess.TimeoutExpired(["lark-cli"], 30)}
                with patch.object(notify.subprocess, "run", **settings):
                    result = self.call("send", plan["plan_path"], "--send", "--candidates", str(self.input), expect=1)
                self.assertFalse(result["sent"])
                self.assertFalse(result["confirmed"])
                self.assertEqual(result["notified_keys"], [])
                self.assertEqual(result["delivery_key"], plan["delivery_key"])
                self.assertEqual(result["status"], "failed" if outcome == "rejected" else "unknown")
                self.assertFalse(self.ledger()["notified"])
                with patch.object(notify.subprocess, "run") as process:
                    self.assertFalse(self.plan([self.candidate()], "feishu")["should_notify"])
                    if outcome != "rejected":
                        again = self.call("send", plan["plan_path"], "--send", "--candidates", str(self.input), expect=1)
                        self.assertTrue(again["requires_confirmation"])
                    process.assert_not_called()

    def test_local_delivery_is_unconfirmed_until_explicit_host_ack(self):
        plan = self.plan([self.candidate()])
        with patch.object(notify.subprocess, "run") as process:
            preview = self.call("send", plan["plan_path"])
            self.assertFalse(preview["confirmed"])
            self.call("send", plan["plan_path"], "--send", "--candidates", str(self.input), expect=1)
            acknowledged = self.call("send", plan["plan_path"], "--ack", "--candidates", str(self.input))
            process.assert_not_called()
        self.assertTrue(acknowledged["confirmed"])
        self.assertTrue(acknowledged["acknowledged"])
        self.assertFalse(self.plan([self.candidate()])["should_notify"])

    def test_unknown_candidates_are_not_repackaged_with_new_candidates(self):
        previous = self.plan([self.candidate()], "feishu")
        with patch.object(notify.subprocess, "run", side_effect=subprocess.TimeoutExpired(["lark-cli"], 30)):
            self.call("send", previous["plan_path"], "--send", "--candidates", str(self.input), expect=1)
        following = self.plan([self.candidate(), self.candidate(key="douyin:456")], "feishu")
        self.assertEqual(following["candidate_keys"], ["douyin:456"])
        self.assertNotEqual(following["delivery_key"], previous["delivery_key"])
        self.assertEqual(self.ledger()["deliveries"][previous["delivery_key"]]["status"], "unknown")

    def test_full_unknown_default_window_does_not_starve_sixth_candidate(self):
        first = [self.candidate(key="douyin:" + str(index)) for index in range(5)]
        previous = self.plan(first)
        self.seed_delivery_status(previous, "unknown")
        following = self.plan(first + [self.candidate(key="douyin:6")])
        self.assertEqual(following["candidate_keys"], ["douyin:6"])
        self.assertTrue(following["should_notify"])
        self.assertEqual(following["pending_plans"][0]["delivery_key"], previous["delivery_key"])
        self.assertTrue(following["pending_plans"][0]["requires_confirmation"])
        self.assertFalse(following["pending_plans"][0]["retryable"])
        old_again = self.plan(list(reversed(first)))
        self.assertEqual(old_again["delivery_key"], previous["delivery_key"])
        self.assertEqual(old_again["status"], "unknown")

    def test_failed_delivery_exposes_retry_without_changing_identity(self):
        previous = self.plan([self.candidate()])
        self.seed_delivery_status(previous, "failed")
        retry = self.plan([self.candidate()])
        self.assertEqual(retry["delivery_key"], previous["delivery_key"])
        self.assertTrue(retry["retryable"])
        self.assertEqual(retry["next_action"], "retry_same_plan")
        self.assertFalse(retry["requires_confirmation"])

    def test_missing_or_nonlearning_current_candidates_cancel_before_transport(self):
        for candidates in ([], [self.candidate(relevance="not_learning")],
                           [self.candidate(relevance="uncertain")], [self.candidate(notified=True)]):
            with self.subTest(candidates=candidates):
                self.state = self.directory / ("cancel-" + str(len(list(self.directory.iterdir()))))
                previous = self.plan([self.candidate()], "feishu")
                self.input.write_text(json.dumps({"candidates": candidates}), encoding="utf-8")
                with patch.object(notify.subprocess, "run") as process:
                    blocked = self.call("send", previous["plan_path"], "--send", "--candidates", str(self.input), expect=1)
                    self.assertEqual(blocked["status"], "cancelled")
                    self.assertFalse(blocked["sent"])
                    self.assertEqual(blocked["invalid_keys"], ["douyin:123"])
                    self.call("send", previous["plan_path"], "--ack", "--message-id", "om_TEST",
                              "--candidates", str(self.input), expect=1)
                    process.assert_not_called()
                self.assertFalse(self.ledger()["notified"])

    def test_delivery_and_ack_require_explicit_current_candidates(self):
        previous = self.plan([self.candidate()], "feishu")
        with patch.object(notify.subprocess, "run") as process:
            for mode in ("--send", "--ack"):
                result = self.call("send", previous["plan_path"], mode, expect=1)
                self.assertIn("--candidates", result["error"])
            process.assert_not_called()
        self.assertEqual(self.ledger()["deliveries"][previous["delivery_key"]]["status"], "planned")

    def test_validate_cancels_stale_plan_and_explicit_cancel_releases_unsent_reservation(self):
        previous = self.plan([self.candidate()])
        current = self.call("validate", previous["plan_path"], "--candidates", str(self.input))
        self.assertTrue(current["validated"])
        self.input.write_text('{"candidates":[]}', encoding="utf-8")
        stale = self.call("validate", previous["plan_path"], "--candidates", str(self.input), expect=1)
        self.assertEqual(stale["status"], "cancelled")
        self.call("send", previous["plan_path"], expect=1)
        next_plan = self.plan([self.candidate(key="douyin:456")])
        cancelled = self.call("cancel", next_plan["plan_path"], "--reason", "candidate no longer wanted")
        self.assertTrue(cancelled["cancelled"])
        self.assertEqual(cancelled["next_action"], "none")

    def test_invalidating_unknown_keeps_confirmation_and_original_reservation(self):
        previous = self.plan([self.candidate()])
        self.seed_delivery_status(previous, "unknown")
        self.input.write_text('{"candidates":[]}', encoding="utf-8")
        stale = self.call("validate", previous["plan_path"], "--candidates", str(self.input), expect=1)
        self.assertEqual(stale["status"], "unknown")
        self.assertTrue(stale["invalidated"])
        self.assertTrue(stale["requires_confirmation"])
        following = self.plan([self.candidate(), self.candidate(key="douyin:456")])
        self.assertEqual(following["candidate_keys"], ["douyin:456"])
        self.assertEqual(self.ledger()["deliveries"][previous["delivery_key"]]["status"], "unknown")

    def test_invalidated_unknown_can_ack_verified_delivery_after_current_learning_restored(self):
        previous = self.plan([self.candidate()], "feishu")
        self.seed_delivery_status(previous, "unknown")
        self.input.write_text('{"candidates":[]}', encoding="utf-8")
        self.call("validate", previous["plan_path"], "--candidates", str(self.input), expect=1)
        self.input.write_text(json.dumps({"candidates": [self.candidate()]}), encoding="utf-8")
        with patch.object(notify.subprocess, "run") as process:
            ack = self.call("send", previous["plan_path"], "--ack", "--message-id", "om_VERIFIED",
                            "--candidates", str(self.input))
            process.assert_not_called()
        self.assertTrue(ack["confirmed"])
        self.assertEqual(ack["delivery_key"], previous["delivery_key"])

    def test_verified_not_sent_resolves_unknown_to_original_retry_or_cancel(self):
        previous = self.plan([self.candidate()])
        self.seed_delivery_status(previous, "unknown")
        retry = self.call("resolve", previous["plan_path"], "--outcome", "not_sent", "--candidates", str(self.input))
        self.assertEqual(retry["status"], "failed")
        self.assertTrue(retry["retryable"])
        self.assertEqual(retry["delivery_key"], previous["delivery_key"])
        self.seed_delivery_status(previous, "unknown")
        self.input.write_text('{"candidates":[]}', encoding="utf-8")
        self.call("validate", previous["plan_path"], "--candidates", str(self.input), expect=1)
        cancelled = self.call("resolve", previous["plan_path"], "--outcome", "not_sent", "--candidates", str(self.input))
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertFalse(cancelled["requires_confirmation"])
        self.assertFalse(self.ledger()["notified"])

    def test_verified_sent_is_history_even_if_content_was_later_dismissed(self):
        previous = self.plan([self.candidate()], "feishu")
        self.seed_delivery_status(previous, "unknown")
        self.input.write_text('{"candidates":[]}', encoding="utf-8")
        self.call("validate", previous["plan_path"], "--candidates", str(self.input), expect=1)
        with patch.object(notify.subprocess, "run") as process:
            self.call("resolve", previous["plan_path"], "--outcome", "sent", "--candidates", str(self.input), expect=1)
            confirmed = self.call("resolve", previous["plan_path"], "--outcome", "sent", "--message-id", "om_VERIFIED",
                                  "--candidates", str(self.input))
            process.assert_not_called()
        self.assertTrue(confirmed["confirmed"])
        self.assertEqual(confirmed["notified_keys"], [])
        self.assertEqual(confirmed["confirmed_keys"], ["douyin:123"])
        self.assertEqual(confirmed["reconciliation_required_keys"], ["douyin:123"])
        self.assertFalse(confirmed["requires_confirmation"])
        repeated = self.call("send", previous["plan_path"])
        self.assertEqual(repeated["notified_keys"], [])
        self.assertEqual(repeated["confirmed_keys"], ["douyin:123"])
        self.assertEqual(repeated["reconciliation_required_keys"], ["douyin:123"])
        self.assertEqual(repeated["next_action"], "reconcile_watch")

    def test_real_local_cli_plan_validate_preview_ack_flow(self):
        self.input.write_text(json.dumps({"candidates": [self.candidate()]}), encoding="utf-8")
        def cli(*args):
            result = subprocess.run([sys.executable, str(SCRIPT), *args], text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        plan = cli("plan", str(self.input), "--state-dir", str(self.state))
        self.assertTrue(cli("validate", plan["plan_path"], "--candidates", str(self.input))["validated"])
        self.assertFalse(cli("send", plan["plan_path"], "--candidates", str(self.input))["sent"])
        ack = cli("send", plan["plan_path"], "--ack", "--candidates", str(self.input))
        self.assertTrue(ack["confirmed"])
        self.assertEqual(ack["notified_keys"], ["douyin:123"])


if __name__ == "__main__":
    unittest.main()
