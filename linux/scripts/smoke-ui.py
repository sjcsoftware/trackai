#!/usr/bin/env python3
"""Render all GTK views with synthetic data; use xvfb-run on CI."""
import os
from pathlib import Path
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

sandbox = tempfile.TemporaryDirectory(prefix="trackai-ui-")
for key, part in (("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache")):
    os.environ[key] = str(Path(sandbox.name) / part)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import gi
gi.require_version("Gtk", "3.0")
gi.require_foreign("cairo")
from gi.repository import Gtk, Gdk
from trackai.providers import ProviderSnapshot
from trackai.settings import Settings
from trackai.state import AppState
from trackai.stats_view import StatsPanel
from trackai.settings_view import SettingsWindow
from trackai.transcripts import TranscriptScanner, UsageEntry
from trackai.usage_api import ApiUsage, LimitInfo

out = Path(sys.argv[1] if len(sys.argv) > 1 else sandbox.name)
out.mkdir(parents=True, exist_ok=True)
settings = Settings()
settings.opaque_background = True
state = AppState(settings)
state.refresh = lambda *a, **kw: None
now = datetime.now(timezone.utc)
for kind, name, model, percent in (("claude", "Claude Code", "claude-sonnet-5", 32), ("codex", "Codex", "gpt-5.5", 68)):
    data = ProviderSnapshot(kind, name, "/fixture/" + kind)
    data.account.email = "developer@example.invalid"
    data.subscription_type = "plus" if kind == "codex" else "max"
    data.plan_label = None if kind == "codex" else "Max 5x"
    data.credential_status = "ok"
    data.local = TranscriptScanner()._aggregate([
        UsageEntry(str(i), model, now - timedelta(days=i, minutes=10), 40000, 20000, 0, 150000)
        for i in range(4)])
    data.api = ApiUsage([LimitInfo("session", "session", percent, now + timedelta(hours=2)),
                         LimitInfo("weekly", "weekly", percent / 2, now + timedelta(days=3))], None,
                        now - timedelta(hours=8 if kind == "codex" else 0))
    if kind == "claude":
        # Max plans carry a model-scoped weekly allowance (Fable's).
        data.api.limits.insert(1, LimitInfo("weekly_scoped", "weekly", 3, now + timedelta(days=3),
                                            is_active=False, scope="Fable"))
    if kind == "codex":
        data.api_error = "Limits as of the last Codex run (over 6 hours old)"
    state.accounts.append(data)
data = ProviderSnapshot("copilot", "Copilot", "/fixture/copilot")
data.account.email = "octocat"
data.subscription_type = "business"
data.credential_status = "ok"
data.primary_limit, data.primary_name = "monthly", "Monthly"
data.has_weekly = False
data.local = TranscriptScanner()._aggregate([
    UsageEntry(str(i), "claude-sonnet-5", now - timedelta(days=i, minutes=10), 400, 20000, 5000, 150000, 0.2)
    for i in range(4)])
data.api = ApiUsage([LimitInfo("monthly", "monthly", 4.7, now + timedelta(days=20),
                               display_name="AI credits (monthly)", detail="525 / 11,000")], None, now, "business", True)
state.accounts.append(data)
state.last_refresh = now
panel = StatsPanel(state, lambda: None, lambda: None)


def _labels(widget):
    if isinstance(widget, Gtk.Label):
        return [widget]
    if isinstance(widget, Gtk.Container):
        return [found for child in widget.get_children() for found in _labels(child)]
    return []


def render(window, name):
    window._shown_at = time.monotonic()
    window.show_all()
    window.present()
    deadline = time.monotonic() + 0.3
    while time.monotonic() < deadline:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        time.sleep(0.01)
    width, height = window.get_size()
    assert width > 100 and height > 100
    pixbuf = Gdk.pixbuf_get_from_window(window.get_window(), 0, 0, width, height)
    assert pixbuf is not None
    pixbuf.savev(str(out / (name + ".png")), "png", [], [])
    window.hide()


render(panel, "linux-overview")
assert panel.get_size()[1] < 700, "overview should fit without scrolling"
texts = [label.get_text() for label in _labels(panel.root)]
assert "Daily" not in texts, "no provider has a daily limit, so there is no Daily row"
assert "AI credits (monthly)" in texts and "525 / 11,000" in texts, "Copilot's monthly limit leads its card"
assert "Weekly" not in texts, "AI-credit Copilot plans have no weekly window, so no local Weekly row"
assert "Max 5x" in texts, "Claude's badge names the plan and its tier"
fable = [label for label in _labels(panel.root) if label.get_text() == "Fable (weekly)"]
assert len(fable) == 1 and fable[0].get_style_context().has_class("tc-faded"), "Fable's row, title faded"
assert texts.index("Weekly limit") < texts.index("Fable (weekly)") < texts.index("Codex")
panel.detailed = True
panel.rebuild()
render(panel, "linux-detailed")
window = SettingsWindow(state, lambda: None)
render(window, "linux-settings")
# "Show in tray": one check per provider, in the Providers order.
assert list(window.tray_checks) == settings.provider_order
assert settings.icon_providers == [] and state.icon_kind() is None, "the bolt by default"
for kind in ("copilot", "claude", "codex"):
    window.tray_checks[kind].set_active(True)
assert settings.icon_providers == ["claude", "codex", "copilot"], settings.icon_providers
assert [k for k, _ in state.tray_items()] == ["claude", "codex", "copilot"]
window.tray_checks["codex"].set_active(False)
assert settings.icon_providers == ["claude", "copilot"]
assert state.icon_kind() is None
window.tray_checks["claude"].set_active(False)
assert state.icon_kind() == "copilot", "one checked provider shows its own mark"
for kind in ("claude", "codex"):
    window.tray_checks[kind].set_active(True)
# Disabling a provider greys out its tray check.
window._reload_providers()
enabled = [c for c in window.order_box.get_children()[1].get_children() if isinstance(c, Gtk.CheckButton)][0]
enabled.set_active(False)
assert "codex" not in settings.enabled_providers and not window.tray_checks["codex"].get_sensitive()
enabled.set_active(True)
assert window.tray_checks["codex"].get_sensitive()
# The Close button and Escape hide the window (it is kept for the next open).
window.present_window()
assert window.get_visible()
window.close_button.clicked()
assert not window.get_visible(), "Close hides the settings window"
window.present_window()
event = Gdk.Event.new(Gdk.EventType.KEY_PRESS)
event.keyval = Gdk.KEY_Escape
event.window = window.get_window()
window.emit("key-press-event", event)
assert not window.get_visible(), "Escape hides the settings window"
window.present_window()
render(window, "linux-settings-tray")


def tray_png(maps, name, scale=4):
    """The largest tray pixmap, enlarged on a dark bar, as a preview."""
    import cairo
    width, height, data = maps[-1]
    rgba = bytearray()
    for i in range(0, len(data), 4):
        a, r, g, b = data[i:i + 4]
        rgba += bytes((r * a // 255, g * a // 255, b * a // 255, a))
    stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_ARGB32, width)
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    buf = surface.get_data()
    for row in range(height):
        for col in range(width):
            r, g, b, a = rgba[(row * width + col) * 4:(row * width + col) * 4 + 4]
            px = row * stride + col * 4
            buf[px:px + 4] = bytes((b, g, r, a)) if sys.byteorder == "little" else bytes((a, r, g, b))
    surface.mark_dirty()
    pad = 8
    out_surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width * scale + 2 * pad, height * scale + 2 * pad)
    ctx = cairo.Context(out_surface)
    ctx.set_source_rgb(0.12, 0.12, 0.13)
    ctx.paint()
    ctx.translate(pad, pad)
    ctx.scale(scale, scale)
    ctx.set_source_surface(surface, 0, 0)
    ctx.get_source().set_filter(cairo.FILTER_NEAREST)
    ctx.paint()
    out_surface.write_to_png(str(out / (name + ".png")))


from trackai import status_icon
state.accounts.sort(key=lambda d: settings.provider_order.index(d.kind))
for show, placement, name in ((False, "under", "tray-strip"), (True, "under", "tray-strip-under"),
                              (True, "beside", "tray-strip-beside")):
    segments = []
    for kind, value in state.tray_items():
        rgb_name = settings.usage_color_name(value) if value is not None else "gray"
        text = status_icon.percent_text(value, placement == "beside") if show and value is not None else None
        segments.append((rgb_name, kind, value, text))
    maps = status_icon.strip_pixmaps(segments, placement == "beside")
    assert len(segments) == 3 and maps[-1][0] > 3 * maps[-1][1]
    tray_png(maps, name)
# Exercise actual controls, order/enabling, and empty/single provider rebuilds.
window._move_provider(None, "codex", -1)
assert settings.provider_order[0] == "codex"
assert list(window.tray_checks) == settings.provider_order, "tray checks follow the Providers order"
assert [k for k, _ in state.tray_items()] == ["codex", "claude", "copilot"]
window.metric_combo.set_active_id("weekly")
assert settings.color_metric == "weekly"
window.warn_scale.set_value(90)
assert settings.warn_threshold <= settings.crit_threshold
for data in (state.accounts[:1], []):
    state.accounts = data
    panel.rebuild()
    render(panel, "linux-empty" if not data else "linux-single")
window.destroy()
panel.destroy()
print("GTK overview, detailed, settings (tray checks, Close, Escape), tray strips, ordering, thresholds, and empty/single-provider smoke checks passed")
