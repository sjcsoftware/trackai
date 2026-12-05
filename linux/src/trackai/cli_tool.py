"""Finds and runs the agents' own CLIs (`gh`, `claude`, `codex`) (port of
CommandLineTool.swift).

Each child gets its own process group: npm installs start a Node wrapper that
spawns the real binary, so stopping only the wrapper would leave that behind.
"""

import os
import re
import selectors
import signal
import subprocess
import time


def search_path():
    """A tray started at login may have a bare PATH that leaves out the usual
    user, npm and Homebrew install locations."""
    home = os.path.expanduser("~")
    inherited = os.environ.get("PATH", "").split(os.pathsep)
    extra = [os.path.join(home, p) for p in (".local/bin", ".claude/local", ".npm-global/bin",
                                             ".bun/bin", ".volta/bin")]
    extra += ["/home/linuxbrew/.linuxbrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/snap/bin"]
    # nvm keeps one bin directory per Node version; prefer the newest.
    nvm = os.path.join(os.environ.get("NVM_DIR") or os.path.join(home, ".nvm"), "versions", "node")
    try:
        versions = os.listdir(nvm)
    except OSError:
        versions = []
    versions.sort(key=lambda v: tuple(int(n) for n in re.findall(r"\d+", v)), reverse=True)
    extra += [os.path.join(nvm, v, "bin") for v in versions]
    seen, out = set(), []
    for directory in inherited + extra:
        if directory and directory not in seen:
            seen.add(directory)
            out.append(directory)
    return out


def find(name):
    for directory in search_path():
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def environment(tool, extra=None):
    """Our environment, with a PATH that also reaches the interpreter an npm
    install starts with (`#!/usr/bin/env node`)."""
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([os.path.dirname(tool)] + search_path())
    env.update(extra or {})
    return env


def spawn(tool, args, env=None, cwd=None, stdin=subprocess.DEVNULL):
    return subprocess.Popen([tool] + list(args), stdin=stdin, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=env or environment(tool), cwd=cwd,
                            start_new_session=True)


def _signal_group(proc, sig):
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def stop(proc, grace=2.0):
    """SIGTERM to the whole group, then SIGKILL to whatever is left."""
    _signal_group(proc, signal.SIGTERM)
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass
    _signal_group(proc, signal.SIGKILL)
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass


def run(tool, args, env=None, cwd=None, timeout=10.0):
    """(exit status, stdout) or None when it could not start, was killed or
    outlived ``timeout``. Output stays in memory: it can be a credential
    (`gh auth token`)."""
    try:
        proc = spawn(tool, args, env, cwd)
    except OSError:
        return None
    deadline = time.monotonic() + timeout
    chunks, exited_at = [], None
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while True:
                now = time.monotonic()
                if exited_at is None and proc.poll() is not None:
                    exited_at = now
                # A helper the tool left running can hold stdout open; don't wait on it.
                limit = deadline if exited_at is None else min(deadline, exited_at + 2)
                if now >= limit:
                    break
                if selector.select(min(0.2, limit - now)):
                    data = os.read(proc.stdout.fileno(), 65536)
                    if not data:
                        break
                    chunks.append(data)
        if proc.poll() is None:
            proc.wait(timeout=max(0.0, deadline - time.monotonic()))
    except (OSError, subprocess.TimeoutExpired):
        stop(proc)
        return None
    finally:
        proc.stdout.close()
    if proc.returncode is None or proc.returncode < 0:
        return None
    return proc.returncode, b"".join(chunks)
