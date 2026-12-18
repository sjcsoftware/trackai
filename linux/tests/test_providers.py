"""Regression tests for Codex/Copilot accounting and cross-process limit throttling."""
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from trackai import copilot
from trackai.codex import CodexSessionScanner, read_account, parse_limits, cost
from trackai.claude_renewal import answered_locally
from trackai.codex import read_rate_limits
from trackai.providers import LimitCache, ClaudeProvider, CodexProvider, CopilotProvider, ProviderSnapshot, collect
from trackai.settings import Settings
from trackai.state import AppState
from trackai.transcripts import TranscriptScanner, UsageEntry
from trackai.usage_api import ApiUsage, LimitInfo, UsageAPIError

NOW = datetime.now(timezone.utc) - timedelta(seconds=1)


def event(kind, payload, when=NOW):
    return {"type": kind, "timestamp": when.isoformat(), "payload": payload}


def usage(inp=100, cached=60, out=20):
    return {"input_tokens": inp, "cached_input_tokens": cached,
            "output_tokens": out, "reasoning_output_tokens": 10}


class CodexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        (self.home / "sessions").mkdir()
        self.scanner = CodexSessionScanner()

    def write(self, name, rows):
        path = self.home / "sessions" / name
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        return path

    def record(self, response="r1"):
        return event("token_usage_record", {"response_id": response, "usage": usage()})

    def old(self):
        return event("event_msg", {"type": "token_count", "info": {"last_token_usage": usage()}})

    def test_new_format_dedup_and_inclusive_tokens(self):
        rows = [event("turn_context", {"model": "gpt-5.5"}), self.record(), self.record()]
        self.write("one.jsonl", rows)
        self.write("copied.jsonl", rows)
        stats, _ = self.scanner.scan(self.home)
        self.assertEqual(stats.all_time.messages, 1)
        self.assertEqual((stats.all_time.input, stats.all_time.cache_read, stats.all_time.output), (40, 60, 20))
        self.assertEqual(stats.all_time.total, 120)
        self.assertAlmostEqual(stats.all_time.cost, cost("gpt-5.5", 40, 20, 0, 60))

    def test_old_format_null_info_and_deltas(self):
        self.write("old.jsonl", [event("session_meta", {"model": "gpt-5-mini"}),
                                 event("event_msg", {"type": "token_count", "info": None}),
                                 self.old(), self.old()])
        stats, _ = self.scanner.scan(self.home)
        self.assertEqual(stats.all_time.total, 240)
        self.assertEqual(stats.all_time.messages, 2)
        self.assertEqual(stats.per_model[0].model, "gpt-5-mini")

    def test_mixed_format_never_counts_twice(self):
        self.write("mixed.jsonl", [self.old(), self.record()])
        self.assertEqual(self.scanner.scan(self.home)[0].all_time.total, 120)

    def test_zero_or_malformed_record_still_suppresses_events(self):
        for payload in ({"usage": {}}, {"usage": None}, {}):
            self.write("mixed.jsonl", [self.old(), event("token_usage_record", payload)])
            self.assertEqual(self.scanner.scan(self.home)[0].all_time.total, 0)

    def test_latest_limits_across_files_and_record_types(self):
        def limits(percent):
            return {"primary": {"used_percent": percent, "window_minutes": 300,
                                "resets_in_seconds": 60}, "plan_type": "plus"}
        self.write("a.jsonl", [event("event_msg", {"rate_limits": limits(10)}, NOW - timedelta(days=1))])
        self.write("b.jsonl", [event("token_usage_record", {"usage": usage(), "rate_limits": limits(42)})])
        _, latest = self.scanner.scan(self.home)
        self.assertEqual(latest[0].limits[0].percent, 42)
        self.assertEqual(latest[0].limits[0].display_name, "Session (5h)")
        self.assertEqual(latest[0].limits[0].resets_at, NOW + timedelta(seconds=60))
        self.assertEqual(latest[1], "plus")

    def test_limit_without_timestamp_is_not_presented_as_fresh(self):
        self.write("a.jsonl", [{"type": "event_msg", "payload": {"rate_limits": {"primary": {"used_percent": 20}}}}])
        self.assertIsNone(self.scanner.scan(self.home)[1])

    def test_append_truncate_and_delete_invalidate_cache(self):
        path = self.write("a.jsonl", [self.record()])
        self.assertEqual(self.scanner.scan(self.home)[0].all_time.messages, 1)
        with path.open("a") as stream:
            stream.write(json.dumps(self.record("r2")) + "\n")
        self.assertEqual(self.scanner.scan(self.home)[0].all_time.messages, 2)
        path.write_text("")
        self.assertEqual(self.scanner.scan(self.home)[0].all_time.messages, 0)
        path.unlink()
        self.scanner.scan(self.home)
        self.assertFalse(self.scanner._cache)

    def test_partial_and_unexpected_json_records_are_ignored(self):
        path = self.write("a.jsonl", [None, [], {}, event("token_usage_record", {"usage": []}), self.record()])
        with path.open("a") as stream:
            stream.write('{"unfinished":')
        self.assertEqual(self.scanner.scan(self.home)[0].all_time.messages, 1)

    def test_model_changes_and_cache_write_split(self):
        self.write("a.jsonl", [event("session_meta", {"model": "gpt-5-mini"}), self.record(),
                                 event("turn_context", {"model": "gpt-5.5"}),
                                 event("token_usage_record", {"response_id": "r2", "usage": dict(usage(), cache_write_input_tokens=10)})])
        stats, _ = self.scanner.scan(self.home)
        self.assertEqual(len(stats.per_model), 2)
        self.assertEqual(stats.all_time.total, 240)
        self.assertEqual(stats.all_time.cache_create, 10)

    def test_auth_jwt_expiry_api_key_and_malformed(self):
        claims = {"email": "test@example.invalid", "exp": 1,
                  "https://api.openai.com/auth": {"chatgpt_plan_type": "plus"}}
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        auth = self.home / "auth.json"
        auth.write_text(json.dumps({"tokens": {"id_token": "header." + payload + ".signature"}}))
        self.assertEqual(read_account(self.home)["plan"], "plus")
        auth.write_text(json.dumps({"OPENAI_API_KEY": "fixture", "auth_mode": "apikey"}))
        self.assertEqual(read_account(self.home)["plan"], "apikey")
        for obj in ([], {}, {"tokens": []}, {"tokens": {"id_token": "invalid"}}):
            auth.write_text(json.dumps(obj))
            self.assertIsNone(read_account(self.home))


    def test_codex_is_offline_and_labels_stale_limits(self):
        self.write("a.jsonl", [event("event_msg", {"rate_limits": {"secondary": {"used_percent": 20}}}, NOW - timedelta(hours=7))])
        settings = Settings().snapshot()
        settings._values["codexHome"] = str(self.home)
        with patch("urllib.request.urlopen", side_effect=AssertionError("Codex attempted network")):
            data = CodexProvider().scan(settings)[0]
        self.assertIn("last Codex run", data.api_error)
        self.assertLess(data.api.fetched_at, NOW - timedelta(hours=6))


def copilot_record(ident="u1", model="claude-sonnet-5", nano=20465100000, details=True, when=NOW):
    usage = {"model": model, "inputTokens": 1000, "outputTokens": 50, "cacheReadTokens": 700,
             "cacheWriteTokens": 200, "accounting": {"usageId": ident}}
    if details:
        usage["copilotUsage"] = {"totalNanoAiu": nano, "tokenDetails": [
            {"tokenType": "input", "tokenCount": 100, "costPerBatch": 1, "batchSize": 1},
            {"tokenType": "cache_read", "tokenCount": 700, "costPerBatch": 1, "batchSize": 1},
            {"tokenType": "cache_write", "tokenCount": 200, "costPerBatch": 1, "batchSize": 1},
            {"tokenType": "output", "tokenCount": 50, "costPerBatch": 1, "batchSize": 1}]}
    return {"type": "session.usage_record", "timestamp": when.isoformat(), "id": "e-" + ident,
            "data": {"usage": usage}}


def copilot_user(percent_remaining=95.3, token_billing=True, chat_unlimited=True):
    return {"login": "octo", "copilot_plan": "business", "token_based_billing": token_billing,
            "quota_reset_date": "2026-12-01", "quota_reset_date_utc": "2026-12-01T00:00:00.000Z",
            "quota_snapshots": {
                "premium_interactions": {"entitlement": 11000, "remaining": 10493, "quota_remaining": 10493.2,
                                         "percent_remaining": percent_remaining, "unlimited": False,
                                         "credits_used": 525},
                "chat": {"entitlement": 50, "remaining": 40, "percent_remaining": 80.0,
                         "unlimited": chat_unlimited},
                "completions": {"entitlement": 0, "unlimited": True}}}


class CopilotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "copilot"
        (self.home / "session-state").mkdir(parents=True)
        (self.home / "config.json").write_text(
            '// managed by copilot\n{"lastLoggedInUser": {"host": "https://github.com", "login": "octo"}}\n')
        self.cli_cache = Path(self.tmp.name) / "copilot-user-cache.json"
        env = patch.dict(os.environ, {"COPILOT_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def write(self, session, rows):
        path = self.home / "session-state" / session / "events.jsonl"
        path.parent.mkdir(exist_ok=True)
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    def provider(self, token="fixture-token", fetched=None, error=None):
        calls = []
        def fetch(tok, host=copilot.DEFAULT_HOST):
            calls.append(host)
            if error:
                raise error
            return copilot.parse_user(fetched or copilot_user(), datetime.now(timezone.utc))
        self.calls = calls
        for target, value in (("find_token", lambda home, login: token), ("fetch", fetch)):
            p = patch.object(copilot, target, value)
            p.start()
            self.addCleanup(p.stop)
        return CopilotProvider(Path(self.tmp.name) / "cache", self.cli_cache)

    def test_scanner_dedup_split_and_ai_credit_cost(self):
        rows = [{"type": "session.start"}, copilot_record("u1"), copilot_record("u1"),
                copilot_record("u2", details=False), None, {"type": "session.usage_record", "data": {}}]
        self.write("a", rows)
        self.write("b", [copilot_record("u1")])
        with (self.home / "session-state" / "a" / "events.jsonl").open("a") as stream:
            stream.write('{"type":"session.usage_record",')
        stats = copilot.CopilotSessionScanner().scan(self.home)
        t = stats.all_time
        self.assertEqual(t.messages, 2)
        self.assertEqual((t.input, t.output, t.cache_create, t.cache_read), (200, 100, 400, 1400))
        # 20,465,100,000 nano AI credits = 20.47 credits = $0.2047; no Claude pricing applied.
        self.assertAlmostEqual(t.cost, 0.204651)

    def test_parse_user_limits(self):
        usage = copilot.parse_user(copilot_user(chat_unlimited=False), NOW)
        self.assertEqual(usage.plan, "business")
        monthly, chat = usage.limits
        self.assertEqual((monthly.kind, monthly.display_name, monthly.detail),
                         ("monthly", "AI credits (monthly)", "525 / 11,000"))
        self.assertAlmostEqual(monthly.percent, 4.7)
        self.assertEqual(monthly.resets_at, datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.assertEqual((chat.display_name, chat.percent, chat.detail), ("Chat (monthly)", 20.0, "10 / 50"))
        legacy = copilot.parse_user(copilot_user(token_billing=False), NOW).limits
        self.assertEqual([l.display_name for l in legacy], ["Premium requests (monthly)"])
        self.assertEqual(legacy[0].detail, "507 / 11,000")
        self.assertIsNone(copilot.parse_user({"login": "octo"}, NOW))

    def test_provider_live_limits_are_primary_and_cached(self):
        self.write("a", [copilot_record()])
        provider = self.provider()
        data = provider.scan(Settings().snapshot())[0]
        self.assertEqual((data.account.email, data.subscription_type, data.credential_status),
                         ("octo", "business", "ok"))
        self.assertIsNone(data.api_error)
        self.assertAlmostEqual(data.metric_percent("session"), 4.7)
        self.assertEqual(data.primary_limit, "monthly")
        # A "daily" left by an older version reads the monthly limit.
        self.assertAlmostEqual(data.metric_percent("daily"), 4.7)
        # AI-credit billing has no weekly window either.
        self.assertFalse(data.has_weekly)
        self.assertAlmostEqual(data.metric_percent("weekly"), 4.7)
        self.assertEqual(data.local.all_time.messages, 1)
        cached = provider.scan(Settings().snapshot())[0]
        self.assertEqual(self.calls, ["https://github.com"])
        self.assertEqual((cached.api.limits[0].display_name, cached.api.limits[0].detail, cached.subscription_type),
                         ("AI credits (monthly)", "525 / 11,000", "business"))
        self.assertFalse(cached.has_weekly)
        for path in (Path(self.tmp.name) / "cache").iterdir():
            self.assertTrue(path.name.startswith("copilot-"))
            self.assertNotIn("fixture-token", path.name + path.read_text())

    def test_offline_falls_back_to_labelled_cli_cache(self):
        retrieved = (NOW - timedelta(days=2)).isoformat()
        self.cli_cache.write_text("// cache\n" + json.dumps({"copilotUserCache": {
            "v1:x": {"retrievedAt": retrieved, "response": copilot_user(50.0)},
            "v1:y": {"retrievedAt": retrieved, "response": dict(copilot_user(10.0), login="someone")}}}))
        provider = self.provider()
        data = provider.scan(Settings().snapshot(), offline=True)[0]
        self.assertEqual(self.calls, [])
        self.assertEqual(data.api.limits[0].percent, 50.0)
        self.assertIn("last start", data.api_error)
        live = provider.scan(Settings().snapshot())[0]
        self.assertAlmostEqual(live.api.limits[0].percent, 4.7)
        self.assertIsNone(live.api_error)

    def test_premium_request_plans_and_unknown_plans_keep_weekly(self):
        self.write("a", [copilot_record()])
        legacy = self.provider(fetched=copilot_user(token_billing=False)).scan(Settings().snapshot())[0]
        self.assertTrue(legacy.has_weekly)
        self.assertEqual(legacy.metric_percent("weekly"), legacy.local.weekly_relative_percent)
        self.assertTrue(self.provider(token=None).scan(Settings().snapshot())[0].has_weekly)

    def test_unreadable_login_and_unlimited_plan(self):
        data = self.provider(token=None).scan(Settings().snapshot())[0]
        self.assertEqual(data.credential_status, "missing")
        self.assertIn("copilot login", data.api_error)
        self.assertIsNone(data.api)
        user = copilot_user()
        user["quota_snapshots"]["premium_interactions"]["unlimited"] = True
        data = self.provider(fetched=user).scan(Settings().snapshot())[0]
        self.assertIsNone(data.api)
        self.assertIn("No usage limits", data.api_error)

    def test_token_lookup_prefers_env_then_plaintext_config(self):
        login = copilot.read_login(self.home)
        (self.home / "config.json").write_text(json.dumps({
            "lastLoggedInUser": {"host": "https://github.com", "login": "octo"},
            "copilotTokens": {"https://github.com:octo": "plain-fixture"}}))
        with patch.object(copilot, "_secret_tool", side_effect=AssertionError), \
                patch.object(copilot, "_libsecret", side_effect=AssertionError):
            self.assertEqual(copilot.find_token(self.home, login), "plain-fixture")
            with patch.dict(os.environ, {"COPILOT_GITHUB_TOKEN": "env-fixture"}):
                self.assertEqual(copilot.find_token(self.home, login), "env-fixture")
        self.assertEqual(copilot.api_base("https://github.com"), "https://api.github.com")
        self.assertEqual(copilot.api_base("https://acme.ghe.com"), "https://api.acme.ghe.com")
        self.assertEqual(copilot.api_base("https://git.example"), "https://git.example/api/v3")


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 1000000.0
        self.calls = []
        self.error = None
        self.cache = LimitCache(self.tmp.name, self.fetch, lambda: self.now)

    def fetch(self, token):
        self.calls.append(token)
        if self.error:
            raise self.error
        return ApiUsage([LimitInfo("session", "session", 42, None)], None,
                        datetime.fromtimestamp(self.now, timezone.utc))

    def test_five_minute_floor_and_persisted_cache(self):
        self.cache.get("fixture-token")
        self.now += 299
        other = LimitCache(self.tmp.name, self.fetch, lambda: self.now)
        self.assertEqual(other.get("fixture-token")[0].limits[0].percent, 42)
        self.assertEqual(len(self.calls), 1)
        self.now += 1
        other.get("fixture-token")
        self.assertEqual(len(self.calls), 2)
        for path in Path(self.tmp.name).iterdir():
            self.assertNotIn("fixture-token", path.name + path.read_text())

    def test_manual_floor_and_separate_tokens(self):
        self.cache.get("one")
        self.now += 59
        self.cache.get("one", True)
        self.assertEqual(len(self.calls), 1)
        self.now += 1
        self.cache.get("one", True)
        self.cache.get("two", True)
        self.assertEqual(len(self.calls), 3)

    def test_exponential_backoff_survives_restart_and_keeps_good_data(self):
        self.cache.get("one")
        self.now += 301
        self.error = UsageAPIError("rate_limited", retry_after=400)
        self.assertIsNotNone(self.cache.get("one")[0])
        self.now += 399
        other = LimitCache(self.tmp.name, self.fetch, lambda: self.now)
        other.get("one", True)
        self.assertEqual(len(self.calls), 2)
        self.now += 1
        other.get("one", True)
        self.assertEqual(len(self.calls), 3)
        self.now += 599
        other.get("one", True)
        self.assertEqual(len(self.calls), 3)
        self.now += 1
        self.error = None
        self.assertIsNone(other.get("one", True)[1])
        self.assertEqual(len(self.calls), 4)

    def test_failed_requests_also_respect_normal_floor(self):
        self.error = UsageAPIError("http", code=503)
        self.cache.get("one")
        self.now += 299
        self.cache.get("one")
        self.assertEqual(len(self.calls), 1)


def write_tool(directory, name, body):
    path = Path(directory) / name
    path.write_text("#!/usr/bin/env python3\n" + body)
    path.chmod(0o755)
    return path


FAKE_CLAUDE = """
import json, os, sys, time
d = os.environ["CLAUDE_CONFIG_DIR"]
if sys.argv[1:] == ["--version"]:
    print(os.environ.get("FAKE_VERSION", "9.9.9 (Claude Code)")); sys.exit(0)
with open(os.path.join(os.environ["FAKE_LOG"]), "a") as log:
    log.write(json.dumps({"args": sys.argv[1:], "cwd": os.getcwd(), "files": os.listdir(".")}) + "\\n")
if os.environ.get("FAKE_TURNS"):
    print(json.dumps({"type": "result", "num_turns": 1, "total_cost_usd": 0.01})); sys.exit(0)
with open(os.path.join(d, ".credentials.json"), "w") as f:
    json.dump({"claudeAiOauth": {"accessToken": "renewed", "refreshToken": "r2",
                                 "expiresAt": (time.time() + 8 * 3600) * 1000}}, f)
print(json.dumps({"type": "result", "local_command": "usage", "num_turns": 0, "total_cost_usd": 0}))
"""


class ClaudeRenewalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("config", "bin", "cache"):
            (self.root / name).mkdir()
        self.log = self.root / "runs.jsonl"
        write_tool(self.root / "bin", "claude", FAKE_CLAUDE)
        env = {"CLAUDE_CONFIG_DIR": str(self.root / "config"), "FAKE_LOG": str(self.log),
               "PATH": str(self.root / "bin") + os.pathsep + os.environ.get("PATH", "")}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.fetched = []
        self.settings = Settings().snapshot()
        self.settings._values["extraConfigDirs"] = []
        self.settings._values["claudeRenewLogin"] = True
        self.expire()

    def expire(self, refresh="r1"):
        oauth = {"accessToken": "old", "expiresAt": (NOW.timestamp() - 3600) * 1000}
        if refresh:
            oauth["refreshToken"] = refresh
        (self.root / "config" / ".credentials.json").write_text(json.dumps({"claudeAiOauth": oauth}))

    def fetch(self, token):
        self.fetched.append(token)
        return ApiUsage([LimitInfo("session", "session", 12, None)], None, datetime.now(timezone.utc))

    def scan(self, provider, force=False, offline=False):
        return provider.scan(self.settings, force, offline)[0]

    def runs(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_answered_locally_needs_explicit_zero_turns_and_cost(self):
        ok = {"type": "result", "local_command": "usage", "num_turns": 0, "total_cost_usd": 0}
        self.assertTrue(answered_locally(json.dumps(ok).encode()))
        self.assertTrue(answered_locally(b"noise\n" + json.dumps(ok).encode()))
        for change in ({"num_turns": 1}, {"total_cost_usd": 0.02}, {"local_command": None},
                       {"num_turns": None}, {"total_cost_usd": False}):
            self.assertFalse(answered_locally(json.dumps(dict(ok, **change)).encode()), change)
        self.assertFalse(answered_locally(b"not json"))

    def test_expired_login_is_renewed_by_claude_code_then_fetched(self):
        provider = ClaudeProvider(self.root / "cache", self.fetch)
        data = self.scan(provider)
        self.assertEqual((data.credential_status, self.fetched), ("ok", ["renewed"]))
        self.assertEqual(data.api.limits[0].percent, 12)
        run, = self.runs()
        self.assertEqual(run["args"][:2], ["-p", "/usage"])
        self.assertEqual(run["args"][-2:], ["--model", "trackai-no-model"])
        self.assertIn("--no-session-persistence", run["args"])
        self.assertEqual(run["files"], [])
        self.assertFalse(Path(run["cwd"]).exists())

    @patch("sys.stderr")
    def test_renewal_is_paced_and_skipped_when_not_wanted(self, _stderr):
        os.environ["FAKE_TURNS"] = "1"   # Claude Code runs but cannot renew
        provider = ClaudeProvider(self.root / "cache", self.fetch)
        self.assertEqual(self.scan(provider).credential_status, "expired")
        self.scan(provider)
        self.scan(ClaudeProvider(self.root / "cache", self.fetch))   # another process
        self.assertEqual(len(self.runs()), 1)
        self.assertEqual(self.fetched, [])
        # A version whose /usage was not the local command is never run again.
        offset = [3600]
        provider.renewal.clock = lambda: datetime.now(timezone.utc).timestamp() + offset[0]
        self.scan(provider)
        self.assertEqual(len(self.runs()), 1)
        os.environ["FAKE_VERSION"] = "9.9.10 (Claude Code)"
        offset[0] += 3600
        self.scan(provider)
        self.assertEqual(len(self.runs()), 2)
        del os.environ["FAKE_TURNS"]
        os.environ["FAKE_VERSION"] = "10.0.0 (Claude Code)"
        for offline, renew, refresh in ((True, True, "r1"), (False, False, "r1"), (False, True, None)):
            self.settings._values["claudeRenewLogin"] = renew
            self.expire(refresh)
            self.scan(ClaudeProvider(self.root / "cache2", self.fetch), offline=offline)
        self.assertEqual(len(self.runs()), 2)


class ClaudePlanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / "config"
        self.config.mkdir()
        patcher = patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.config)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cache = Path(tmp.name) / "cache"
        self.settings = Settings().snapshot()
        self.settings._values["extraConfigDirs"] = []
        (self.config / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {
            "accessToken": "t", "expiresAt": (NOW.timestamp() + 3600) * 1000,
            "subscriptionType": "pro", "rateLimitTier": "default_claude_ai", "accountUuid": "a1"}}))

    def fetch(self, _token):
        return ApiUsage([LimitInfo("session", "session", 12, None)], None, datetime.now(timezone.utc))

    def scan(self):
        return ClaudeProvider(self.cache, self.fetch).scan(self.settings, offline=True)[0]

    def profile(self, uuid):
        (self.config / ".claude.json").write_text(json.dumps({"oauthAccount": {
            "accountUuid": uuid, "emailAddress": "me@example.com", "organizationType": "claude_max",
            "organizationRateLimitTier": "default_claude_max_5x", "userRateLimitTier": None}}))

    def test_upgraded_plan_comes_from_claude_codes_profile(self):
        data = self.scan()
        self.assertEqual((data.subscription_type, data.plan_name), ("pro", "Pro"))
        self.profile("a1")
        data = self.scan()
        self.assertEqual((data.subscription_type, data.rate_limit_tier, data.plan_name),
                         ("max", "default_claude_max_5x", "Max 5x"))
        self.profile("another-account")
        self.assertEqual(self.scan().plan_name, "Pro")


FAKE_CODEX = """
import json, os, sys, time
mode = os.environ.get("FAKE_MODE", "ok")
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps({"args": sys.argv[1:], "home": os.environ.get("CODEX_HOME")}) + "\\n")
if mode == "hang":
    import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with open(os.environ["FAKE_PID"], "w") as f: f.write(str(os.getpid()))
    time.sleep(60)
if mode == "exit":
    sys.exit(1)
def send(m): sys.stdout.write(json.dumps(m) + "\\n"); sys.stdout.flush()
for line in sys.stdin:
    m = json.loads(line)
    if m.get("method") == "initialize":
        send({"method": "remoteControl/status/changed", "params": {}})
        send({"id": m["id"], "result": {}})
    elif m.get("method") == "account/rateLimits/read":
        if mode == "error":
            send({"id": m["id"], "error": {"code": -1, "message": "not logged in"}}); continue
        send({"id": 99, "method": "server/request", "params": {}})
        send({"id": m["id"], "result": {"rateLimits": {
            "primary": {"usedPercent": 31, "windowDurationMins": 300, "resetsAt": 1900000000},
            "secondary": {"usedPercent": 64, "windowDurationMins": 10080, "resetsAt": 1900500000},
            "planType": "pro", "credits": {"hasCredits": True, "balance": "12"}}}})
"""


class CodexLiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        (self.home / "sessions").mkdir(parents=True)
        (self.root / "bin").mkdir()
        self.log = self.root / "runs.jsonl"
        write_tool(self.root / "bin", "codex", FAKE_CODEX)
        env = {"FAKE_LOG": str(self.log), "FAKE_PID": str(self.root / "pid"), "FAKE_MODE": "ok",
               "PATH": str(self.root / "bin") + os.pathsep + os.environ.get("PATH", "")}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        claims = {"email": "test@example.invalid",
                  "https://api.openai.com/auth": {"chatgpt_plan_type": "plus", "chatgpt_account_id": "acct"}}
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        (self.home / "auth.json").write_text(json.dumps({"tokens": {"id_token": "h." + payload + ".s"}}))
        self.settings = Settings().snapshot()
        self.settings._values["codexHome"] = str(self.home)
        self.settings._values["codexLiveLimits"] = True

    def rollout(self, when, percent=5):
        rows = [event("event_msg", {"rate_limits": {"primary": {"used_percent": percent, "window_minutes": 300}}}, when)]
        (self.home / "sessions" / "a.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    def scan(self, force=False, offline=False):
        return CodexProvider(self.root / "cache").scan(self.settings, force, offline)[0]

    def runs(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_app_server_answer_ignores_notifications_and_server_requests(self):
        usage = read_rate_limits(self.home)
        self.assertEqual([(l.display_name, l.percent) for l in usage.limits], [("Session (5h)", 31), ("Weekly", 64)])
        self.assertEqual((usage.plan, usage.plan_detail), ("pro", "credits 12"))
        self.assertEqual(json.loads(self.runs()[0]), {"args": ["app-server"], "home": str(self.home)})

    def test_failing_and_hung_codex_fail_cleanly(self):
        for mode, message in (("error", "not logged in"), ("exit", "closed the connection")):
            os.environ["FAKE_MODE"] = mode
            with self.assertRaises(UsageAPIError) as caught:
                read_rate_limits(self.home)
            self.assertIn(message, caught.exception.description)
        os.environ["FAKE_MODE"] = "hang"
        with self.assertRaises(UsageAPIError) as caught:
            read_rate_limits(self.home, timeout=1)
        self.assertIn("did not answer", caught.exception.description)
        pid = int((self.root / "pid").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_newer_of_live_and_rollout_wins_and_reads_are_paced(self):
        self.rollout(NOW - timedelta(hours=1))
        data = self.scan()
        self.assertEqual((data.api.limits[0].percent, data.subscription_type, data.rate_limit_tier),
                         (31, "pro", "credits 12"))
        self.assertIsNone(data.api_error)
        self.rollout(datetime.now(timezone.utc) + timedelta(seconds=5), 77)
        self.assertEqual(self.scan().api.limits[0].percent, 77)
        self.assertEqual(len(self.runs()), 1)

    def test_failed_read_falls_back_to_rollout_and_waits(self):
        os.environ["FAKE_MODE"] = "error"
        self.rollout(NOW - timedelta(hours=7))
        data = self.scan()
        self.assertEqual(data.api.limits[0].percent, 5)
        self.assertIn("last Codex run", data.api_error)
        self.assertIn("not logged in", data.api_error)
        self.scan()
        self.assertEqual(len(self.runs()), 1)
        (self.home / "sessions" / "a.jsonl").unlink()
        self.assertEqual(self.scan().api_error, "not logged in")

    def test_no_read_when_off_offline_or_api_key_login(self):
        self.settings._values["codexLiveLimits"] = False
        self.scan()
        self.settings._values["codexLiveLimits"] = True
        self.scan(offline=True)
        (self.home / "auth.json").write_text(json.dumps({"OPENAI_API_KEY": "fixture", "auth_mode": "apikey"}))
        self.scan(force=True)
        self.assertEqual(self.runs(), [])


class ProviderStateTests(unittest.TestCase):
    def test_baselines_and_future_records(self):
        records = [UsageEntry(str(i), "claude-sonnet-5", NOW - timedelta(days=i), 10, 0, 0, 0) for i in range(3)]
        scanner = TranscriptScanner()
        stats = scanner._aggregate(records)
        self.assertEqual(stats.weekly_relative_percent, 100)
        future = UsageEntry("future", "claude-sonnet-5", NOW + timedelta(days=2), 100, 0, 0, 0)
        self.assertEqual(scanner._aggregate(records + [future]).all_time.total, 30)

    def _tray_state(self, **values):
        settings = Settings().snapshot()
        settings._values.update(colorMetric="session", providerOrder=["claude", "codex", "copilot"])
        settings._values.update(values)
        state = AppState(settings)
        for kind, percent in (("copilot", 5), ("claude", 20), ("codex", 80)):
            data = ProviderSnapshot(kind, kind, "/" + kind)
            data.api = ApiUsage([LimitInfo("x", data.primary_limit, percent, None)], None, NOW)
            state.accounts.append(data)
        return settings, state

    def test_tray_shows_each_checked_provider_in_provider_order(self):
        settings, state = self._tray_state(iconProviders=["copilot", "claude", "codex"])
        self.assertEqual(state.tray_items(), [("claude", 20), ("codex", 80), ("copilot", 5)])
        self.assertIsNone(state.icon_kind())
        self.assertEqual(state.icon_percent(), 35)
        # Reordering the providers reorders the tray without a refresh.
        settings._values["providerOrder"] = ["copilot", "codex", "claude"]
        self.assertEqual([k for k, _ in state.tray_items()], ["copilot", "codex", "claude"])
        # Unchecking hides; the header bolt averages only what is shown.
        settings._values["iconProviders"] = ["codex", "claude"]
        self.assertEqual(state.tray_items(), [("codex", 80), ("claude", 20)])
        self.assertEqual(state.icon_percent(), 50)

    def test_one_checked_provider_shows_its_mark(self):
        _, state = self._tray_state(iconProviders=["codex"])
        self.assertEqual(state.tray_items(), [("codex", 80)])
        self.assertEqual(state.icon_kind(), "codex")
        self.assertEqual(state.icon_percent(), 80)

    def test_none_checked_is_the_bolt_for_the_average(self):
        _, state = self._tray_state(iconProviders=[])
        self.assertEqual(state.tray_items(), [])
        self.assertIsNone(state.icon_kind())
        self.assertAlmostEqual(state.icon_percent(), 35)
        # A checked provider with no account (disabled, not installed) draws nothing.
        _, state = self._tray_state(iconProviders=["codex"])
        state.accounts = [d for d in state.accounts if d.kind != "codex"]
        self.assertEqual(state.tray_items(), [])
        self.assertIsNone(state.icon_kind())

    def test_unknown_reading_keeps_its_glyph_and_legacy_daily(self):
        settings, state = self._tray_state(iconProviders=["claude", "codex"])
        state.accounts[1].api = None      # claude: nothing to read yet
        self.assertEqual(state.tray_items(), [("claude", None), ("codex", 80)])
        self.assertEqual(state.icon_percent(), 80)
        # A "daily" left by an older version reads the primary limit.
        settings._values["colorMetric"] = "daily"
        self.assertEqual(state.tray_items(), [("claude", None), ("codex", 80)])
        for data in state.accounts:
            data.api = None
        self.assertIsNone(state.icon_percent())

    def test_provider_order_disable_and_failure_isolation(self):
        class Fake:
            name = "Test"
            def scan(self, *args):
                return ["ok"]
        class Broken(Fake):
            def scan(self, *args):
                raise OSError("fixture")
        settings = Settings().snapshot()
        settings._values.update(providerOrder=["codex", "claude"], enabledProviders=["claude", "codex"])
        results = collect({"claude": Fake(), "codex": Broken()}, settings)
        self.assertEqual(results[0].kind, "codex")
        self.assertEqual(results[1], "ok")
        settings._values["enabledProviders"] = ["claude"]
        self.assertEqual(collect({"claude": Fake(), "codex": Broken()}, settings), ["ok"])


if __name__ == "__main__":
    unittest.main()
