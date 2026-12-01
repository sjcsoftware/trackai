"""Background collection; GTK publication and settings reads run on main."""
import threading
from datetime import datetime, timezone
from .settings import Settings
from .providers import PROVIDERS, collect


class AppState:
    def __init__(self, settings=None):
        self.settings = settings or Settings.shared()
        self.accounts = []
        self.selected_account_id = None
        self.last_refresh = None
        self.is_refreshing = False
        self.dispatch = lambda fn: fn()
        self._listeners = []
        self._providers = {p.kind: p() for p in PROVIDERS}
        self._worker = None

    def add_listener(self, callback):
        self._listeners.append(callback)

    def _notify(self):
        for callback in self._listeners:
            callback()

    @property
    def selected_account(self):
        return next((d for d in self.accounts if d.id == self.selected_account_id),
                    self.accounts[0] if self.accounts else None)

    def tray_accounts(self):
        """Accounts the tray draws, one glyph each, in the Providers order."""
        order = list(self.settings.provider_order)
        shown = [d for d in self.accounts if d.kind in self.settings.icon_providers]
        return sorted(shown, key=lambda d: order.index(d.kind) if d.kind in order else len(order))

    def tray_items(self):
        """[(kind, percent or None)] for the tray, left to right."""
        metric = self.settings.color_metric
        return [(d.kind, d.metric_percent(metric)) for d in self.tray_accounts()]

    def icon_percent(self):
        """One reading for the bolt and the panel header: the tray account's,
        or the average of the tray's (every account's when none is chosen)."""
        data = self.tray_accounts() or self.accounts
        values = [v for v in (d.metric_percent(self.settings.color_metric) for d in data) if v is not None]
        return sum(values) / len(values) if values else None

    def icon_kind(self):
        """Provider mark for a single-glyph icon; None means the bolt."""
        data = self.tray_accounts()
        return data[0].kind if len(data) == 1 else None

    def select(self, account_id):
        self.selected_account_id = account_id
        self._notify()

    def start(self):
        self.refresh()

    def refresh(self, force=False, completion=None):
        if self.is_refreshing:
            return
        self.is_refreshing = True
        settings = self.settings.snapshot()
        self._notify()

        def work():
            results = collect(self._providers, settings, force)

            def publish():
                self.accounts = results
                self.last_refresh = datetime.now(timezone.utc)
                self.is_refreshing = False
                self._notify()
                if completion:
                    completion()
            self.dispatch(publish)

        self._worker = threading.Thread(target=work, name="trackai-refresh", daemon=True)
        self._worker.start()
