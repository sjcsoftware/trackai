"""Provider registry and snapshots shared by the GTK app and headless CLI."""
import fcntl
import functools
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import copilot, credentials
from .claude_renewal import ClaudeLoginRenewal
from .codex import CodexSessionScanner, codex_home, read_account, read_rate_limits
from .settings import CACHE_DIR
from .transcripts import LocalStats, TranscriptScanner
from .usage_api import ApiUsage, UsageAPIError, fetch


class ProviderSnapshot:
    def __init__(self, kind, name, config_dir, account=None, command=None):
        self.kind, self.name = kind, name
        self.command = command or kind
        self.account = account or credentials.Account(str(config_dir), True)
        self.credential_status = "missing"
        self.subscription_type = self.rate_limit_tier = None
        self.plan_label = None    # set when the plan reads better than its id ("Max 5x")
        self.api = None
        self.api_error = None
        self.local = LocalStats()
        # Plans without a weekly window get no Weekly row, and "weekly" reads
        # the primary limit. No provider has a daily limit, so there is no Daily row.
        self.has_weekly = True
        # The limit group the overview and the "session" metric show.
        self.primary_limit, self.primary_name = "session", "Session (5h)"
        self.cost_is_estimate = False

    @property
    def id(self):
        return self.kind + ":" + self.account.id

    @property
    def plan_name(self):
        return self.plan_label or (self.subscription_type or "").capitalize() or None

    @property
    def label(self):
        return self.name + (" · " + self.account.email if self.account.email else "")

    def metric_percent(self, metric):
        # Anything but "weekly" (including a "daily" saved by an older version)
        # reads the primary limit.
        if metric != "weekly" or not self.has_weekly:
            metric = "session"
        group = self.primary_limit if metric == "session" else metric
        limit = self.api.limit(group) if self.api else None
        if limit:
            return limit.percent
        return self.local.weekly_relative_percent if metric == "weekly" else None


class LimitCache:
    """Cross-process freshness/back-off shared by CLI and tray. No saved tokens."""
    def __init__(self, root=None, fetcher=None, clock=None, prefix="claude"):
        self.root = Path(root or CACHE_DIR)
        self.fetcher = fetcher or fetch
        self.prefix = prefix
        self.clock = clock or (lambda: datetime.now(timezone.utc).timestamp())

    def _paths(self, token):
        key = hashlib.sha256(token.encode()).hexdigest()
        self.root.mkdir(parents=True, exist_ok=True)
        return (self.root / (self.prefix + "-" + key + ".json"),
                self.root / (self.prefix + "-" + key + ".lock"))

    @staticmethod
    def _read(path):
        try:
            state = json.loads(path.read_text())
            if not isinstance(state, dict):
                state = {}
            cached = ApiUsage.from_dict(state.get("usage"))
        except (OSError, ValueError, TypeError, OverflowError):
            state, cached = {}, None
        if not all(isinstance(state.get(k, 0), (int, float)) for k in ("attempt", "backoff")):
            state, cached = {}, None
        return state, cached

    @staticmethod
    def _due(state, cached, now, force):
        # Even a manual refresh will not hammer the endpoint more than once a
        # minute; a failed fetch waits the same five minutes as a good one.
        floor = 60 if force else 300
        return not (now < state.get("backoff", 0) or now - state.get("attempt", 0) < floor or (
            not force and cached and now - cached.fetched_at.timestamp() < 300))

    def is_due(self, token, force=False):
        """Whether ``get`` would fetch now, so a provider can skip the work of
        getting a fresh token when it would not."""
        path, lock_path = self._paths(token)
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state, cached = self._read(path)
            return self._due(state, cached, self.clock(), force)

    def get(self, token, force=False, allow_fetch=True):
        path, lock_path = self._paths(token)
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state, cached = self._read(path)
            if not allow_fetch:
                return cached, state.get("error")
            now = self.clock()
            if not self._due(state, cached, now, force):
                return cached, state.get("error")
            state["attempt"] = now
            try:
                cached = self.fetcher(token)
                state.update(usage=cached.to_dict(), failures=0, backoff=0, error=None)
            except UsageAPIError as err:
                state["error"] = err.description
                if err.kind == "rate_limited":
                    n = min(5, int(state.get("failures", 0)) + 1)
                    state["failures"] = n
                    state["backoff"] = now + max(min(3600, 300 * 2 ** (n - 1)), err.retry_after or 0)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state))
            tmp.chmod(0o600)
            os.replace(tmp, path)
            return cached, state.get("error")


class ClaudeProvider:
    """Local transcripts for token counts, Anthropic's OAuth usage endpoint for
    the plan windows. When the stored login has expired, Claude Code is asked
    to renew it (ClaudeLoginRenewal) rather than waiting to be opened."""
    kind, name, command = "claude", "Claude Code", "claude"

    def __init__(self, cache_root=None, fetcher=None):
        self.scanners = {}
        self.cache = LimitCache(cache_root, fetcher)
        self.renewal = ClaudeLoginRenewal(cache_root)

    def scan(self, settings, force=False, offline=False):
        results = []
        for account in credentials.discover_accounts(settings.extra_config_dirs):
            snap = ProviderSnapshot(self.kind, self.name, account.config_dir, account, self.command)
            creds, snap.credential_status = credentials.load(account)
            if not Path(account.config_dir).is_dir() and creds is None:
                continue
            scanner = self.scanners.setdefault(account.id, TranscriptScanner())
            snap.local = scanner.scan(account.config_dir)
            if (creds and creds.is_expired and creds.can_renew and not offline
                    and settings.claude_renew_login):
                creds, snap.credential_status = self._renew(account, creds, snap.credential_status, force)
            if creds:
                snap.subscription_type, snap.rate_limit_tier = account.current_plan(creds)
                snap.plan_label = credentials.plan_label(snap.subscription_type, snap.rate_limit_tier)
                try:
                    snap.api, snap.api_error = self.cache.get(
                        creds.access_token, force, allow_fetch=not creds.is_expired and not offline)
                except OSError:
                    snap.api_error = "Unable to read or write the Claude limits cache"
            results.append(snap)
        return results

    def _renew(self, account, creds, status, force):
        try:
            if not (self.cache.is_due(creds.access_token, force)
                    and self.renewal.claim(account.config_dir, force)):
                return creds, status
        except OSError:
            return creds, status
        _ran, message = self.renewal.run(account.config_dir, account.is_default)
        renewed, renewed_status = credentials.load(account)
        if renewed is not None and not renewed.is_expired:
            return renewed, renewed_status
        sys.stderr.write("trackai: Claude Code did not renew its login ({})\n".format(message))
        return creds, status


class CodexProvider:
    """Token counts from the rollout logs; plan limits from whichever is newer,
    the snapshot Codex last logged while it ran or the one `codex app-server`
    answers with now. trackai itself makes no network call for Codex."""
    kind, name, command = "codex", "Codex", "codex"

    def __init__(self, cache_root=None, reader=None):
        self.scanner = CodexSessionScanner()
        self.cache_root = cache_root
        self.reader = reader or read_rate_limits

    def scan(self, settings, force=False, offline=False):
        home = codex_home(settings.codex_home)
        if not home.is_dir():
            return []
        snap = ProviderSnapshot(self.kind, self.name, home, command=self.command)
        snap.cost_is_estimate = True
        account = read_account(home)
        if account:
            snap.credential_status = "ok"
            snap.account.email = account["email"]
            snap.subscription_type = account["plan"]
        snap.local, rollout = self.scanner.scan(home)
        live = live_error = None
        if settings.codex_live_limits and account and account["chatgpt"]:
            # Each read starts a process; LimitCache paces it, and Codex keeps
            # its own token, so the cache key only names the account.
            cache = LimitCache(self.cache_root, lambda _key: self.reader(home), prefix="codex-live")
            try:
                live, live_error = cache.get(account["account_id"] or str(home), force,
                                             allow_fetch=not offline)
            except OSError:
                live_error = "Unable to read or write the Codex limits cache"
        if live and (rollout is None or live.fetched_at >= rollout[0].fetched_at):
            snap.api, from_live = live, True
            snap.subscription_type = live.plan or snap.subscription_type
            snap.rate_limit_tier = live.plan_detail
        elif rollout:
            snap.api, plan = rollout
            snap.subscription_type = plan or snap.subscription_type
            from_live = False
        else:
            snap.api_error = live_error or "No rate-limit snapshot yet — run `codex` once"
            return [snap]
        # Old limits are never shown as current.
        if (datetime.now(timezone.utc) - snap.api.fetched_at).total_seconds() > 6 * 3600:
            source = "the last live check" if from_live else "the last Codex run"
            snap.api_error = "Limits as of {} (over 6 hours old)".format(source) + (
                " · " + live_error if live_error else "")
        return [snap]


# Bump when cached Copilot entries lack a field the panel now relies on
# (v2: tokenBased), so updated installs refetch instead of trusting them.
COPILOT_CACHE_PREFIX = "copilot-v2"


class CopilotProvider:
    kind, name, command = "copilot", "Copilot", "copilot"

    def __init__(self, cache_root=None, cli_cache=None):
        self.scanner = copilot.CopilotSessionScanner()
        self.cache_root = cache_root
        self.cli_cache = cli_cache
        self.caches = {}

    def scan(self, settings, force=False, offline=False):
        home = copilot.copilot_home()
        if not home.is_dir():
            return []
        snap = ProviderSnapshot(self.kind, self.name, home, command=self.command)
        snap.primary_limit, snap.primary_name = "monthly", "Monthly"
        login = copilot.read_login(home)
        if login:
            snap.account.email = login.login
        snap.local = self.scanner.scan(home)
        stale = copilot.read_cli_cache(login, self.cli_cache)
        token = copilot.find_token(home, login)
        live = error = None
        if token:
            snap.credential_status = "ok"
            host = login.host if login else copilot.DEFAULT_HOST
            cache = self.caches.get(host)
            if cache is None:
                cache = self.caches[host] = LimitCache(
                    self.cache_root, functools.partial(copilot.fetch, host=host), prefix=COPILOT_CACHE_PREFIX)
            try:
                live, error = cache.get(token, force, allow_fetch=not offline)
            except OSError:
                error = "Unable to read or write the Copilot limits cache"
        elif login:
            error = "Can't read Copilot's saved login — run `copilot login`"
        if stale and (live is None or stale.fetched_at > live.fetched_at):
            snap.api, snap.api_error = stale, "Limits as of Copilot's last start"
        else:
            snap.api, snap.api_error = live, error
        if snap.api is not None:
            snap.subscription_type = snap.api.plan
            # Token-based (AI credit) plans have only a monthly allowance.
            snap.has_weekly = not snap.api.token_based
            if not snap.api.limits:
                snap.api, snap.api_error = None, "No usage limits on this Copilot plan"
        elif snap.api_error is None and not offline and not token:
            snap.api_error = "Not signed in — run `copilot login`"
        return [snap]


PROVIDERS = (ClaudeProvider, CodexProvider, CopilotProvider)


def commands_hint(joiner="or"):
    """"`claude`, `codex` or `copilot`" for setup and empty-state copy."""
    names = ["`" + p.command + "`" for p in PROVIDERS]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " " + joiner + " " + names[-1]


def collect(providers, settings, force=False, offline=False):
    results = []
    for kind in settings.provider_order:
        provider = providers.get(kind)
        if provider is None or kind not in settings.enabled_providers:
            continue
        try:
            results.extend(provider.scan(settings, force, offline))
        except Exception as err:
            snap = ProviderSnapshot(kind, provider.name, "")
            snap.api_error = "Could not read provider data ({})".format(type(err).__name__)
            results.append(snap)
    return results
