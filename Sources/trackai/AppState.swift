import Foundation
import Combine

final class AppState: ObservableObject {
    @Published var snapshots: [ProviderKind: ProviderSnapshot] = [:]
    @Published var lastRefresh: Date?
    @Published var isRefreshing = false
    @Published var page: PanelPage = .overview

    enum PanelPage: String { case overview, detailed }

    private let queue = DispatchQueue(label: "trackai.refresh", qos: .utility)
    private var timer: Timer?

    func start() {
        refresh()
        rescheduleTimer()
    }

    func rescheduleTimer() {
        timer?.invalidate()
        let interval = max(30, Settings.shared.refreshInterval)
        timer = Timer.scheduledTimer(withTimeInterval: interval, repeats: true) { [weak self] _ in
            self?.refresh()
        }
    }

    /// Snapshots for the providers the user wants shown, in their order.
    var visibleSnapshots: [ProviderSnapshot] {
        Settings.shared.visibleProviders.compactMap { snapshots[$0] }
    }

    /// What the menu bar draws, left to right: each chosen provider's mark
    /// with its own reading (nil until it has one). Empty means the bolt.
    var menuBarItems: [(kind: ProviderKind, percent: Double?)] {
        let settings = Settings.shared
        return settings.menuBarProviders.map { ($0, snapshots[$0]?.percent(for: settings.menuBarMetric)) }
    }

    /// One reading for the bolt and the panel header: the average of the
    /// providers in the menu bar, or of every enabled one when none is chosen.
    var menuBarPercent: Double? {
        let settings = Settings.shared
        let sources = settings.menuBarProviders.isEmpty ? settings.visibleProviders : settings.menuBarProviders
        let values = sources.compactMap { snapshots[$0]?.percent(for: settings.menuBarMetric) }
        guard !values.isEmpty else { return nil }
        return values.reduce(0, +) / Double(values.count)
    }

    func refresh(force: Bool = false, completion: (() -> Void)? = nil) {
        DispatchQueue.main.async { self.isRefreshing = true }
        queue.async { [weak self] in
            guard let self else { return }
            let group = DispatchGroup()
            let lock = NSLock()
            var results: [ProviderKind: ProviderSnapshot] = [:]

            for provider in ProviderRegistry.all {
                let local = provider.scanLocal()
                lock.lock(); results[provider.kind] = local; lock.unlock()

                group.enter()
                provider.fetchLimits(into: local, force: force) { updated in
                    lock.lock(); results[provider.kind] = updated; lock.unlock()
                    group.leave()
                }
            }

            // Bounded wait so a hung network call cannot wedge the refresh loop.
            _ = group.wait(timeout: .now() + 30)
            lock.lock(); let final = results; lock.unlock()

            DispatchQueue.main.async {
                self.snapshots = final
                self.lastRefresh = Date()
                self.isRefreshing = false
                completion?()
            }
        }
    }
}
