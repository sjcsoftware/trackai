"""Has Claude Code renew its own expired login (port of ClaudeLoginRenewal.swift).

`/usage` is one of Claude Code's local commands: `claude -p /usage` reads the
plan usage without sending anything to the model. To read it, Claude Code
first renews its OAuth login exactly as it does at startup: under its own lock,
rotating the refresh token and saving the result to its own store. trackai
never handles the refresh token, so it can never race Claude Code for it or
log the user out.
"""

import fcntl
import json
import os
import tempfile
import time
from pathlib import Path

from . import cli_tool
from .settings import CACHE_DIR

ARGUMENTS = [
    "-p", "/usage", "--output-format", "json",
    "--no-session-persistence",             # write no transcript
    "--strict-mcp-config",                  # start no MCP servers
    # Run none of the user's hooks and keep no auto-memory folder.
    "--settings", '{"disableAllHooks":true,"autoMemoryEnabled":false}',
    # No such model: should a version ever pass `/usage` to the model instead,
    # Claude Code refuses the request before anything is billed.
    "--model", "trackai-no-model",
]


def answered_locally(output):
    """True when the JSON result says `/usage` ran as a local command: no
    turn, no cost. Missing fields prove nothing."""
    text = output.decode("utf-8", "replace") if isinstance(output, bytes) else output
    for candidate in [text] + text.splitlines()[::-1]:
        try:
            obj = json.loads(candidate)
        except ValueError:
            continue
        if not isinstance(obj, dict) or obj.get("type") != "result":
            continue
        turns, cost = obj.get("num_turns"), obj.get("total_cost_usd")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (turns, cost)):
            return False
        return obj.get("local_command") == "usage" and turns == 0 and cost == 0
    return False


class ClaudeLoginRenewal:
    """Pacing and the never-again version live in the cache directory, under
    a lock, so the tray and `trackai stats` never both start Claude Code."""

    def __init__(self, root=None, clock=None):
        self.root = Path(root or CACHE_DIR)
        self.clock = clock or time.time

    def _locked(self, update):
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / "claude-renewal.json"
        with (self.root / "claude-renewal.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                state = json.loads(path.read_text())
            except (OSError, ValueError):
                state = {}
            if not isinstance(state, dict):
                state = {}
            result, changed = update(state)
            if changed:
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(state))
                os.replace(tmp, path)
            return result

    def claim(self, config_dir, force=False):
        """At most one renewal every 15 minutes per account (one a minute when
        asked by hand), so a login Claude Code cannot renew does not start it
        on every refresh."""
        def update(state):
            attempts = state.get("attempts")
            if not isinstance(attempts, dict):
                attempts = state["attempts"] = {}
            now, last = self.clock(), attempts.get(config_dir, 0)
            if isinstance(last, (int, float)) and now - last <= (60 if force else 900):
                return False, False
            attempts[config_dir] = now
            return True, True
        return self._locked(update)

    def run(self, config_dir, is_default, timeout=20.0):
        """(renewed?, message). True only means Claude Code ran `/usage`
        locally; the caller re-reads the login to see whether it is fresh."""
        claude = cli_tool.find("claude")
        if claude is None:
            return False, "Claude Code's `claude` command was not found"
        # Leave Claude Code's updates to the user's own sessions. The default
        # account must not get CLAUDE_CONFIG_DIR: that moves its .claude.json.
        extra = {"DISABLE_AUTOUPDATER": "1"}
        if not is_default:
            extra["CLAUDE_CONFIG_DIR"] = config_dir
        env = cli_tool.environment(claude, extra)
        result = cli_tool.run(claude, ["--version"], env, timeout=10)
        version = result[1].decode("utf-8", "replace").strip() if result and result[0] == 0 else ""
        if not version:
            return False, "Claude Code did not report its version"
        if self._locked(lambda s: (s.get("unsupportedVersion") == version, False)):
            return False, "Claude Code {} can't renew its login in the background".format(version)

        # An empty directory: no project settings, CLAUDE.md or trust prompt.
        with tempfile.TemporaryDirectory(prefix="trackai-claude-") as cwd:
            result = cli_tool.run(claude, ARGUMENTS, env, cwd, timeout)
        if result is None:
            return False, "Claude Code did not finish renewing its login"
        if result[0] != 0:
            return False, "Claude Code exited with status {}".format(result[0])
        if not answered_locally(result[1]):
            self._locked(lambda s: (None, s.update(unsupportedVersion=version) or True))
            return False, "Claude Code {} can't renew its login in the background".format(version)
        return True, "renewed"
