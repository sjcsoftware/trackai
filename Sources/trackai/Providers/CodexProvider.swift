import Foundation

/// Codex: token counts from the rollout logs in ~/.codex; plan limits from
/// whichever is newer, the snapshot Codex last logged while it ran or the one
/// `codex app-server` answers with now. trackai itself makes no network call:
/// Codex reads its own login.
final class CodexProvider: UsageProvider {
    let kind: ProviderKind = .codex

    private let scanner = CodexSessionScanner()
    private let lock = NSLock()
    private var rollout: CodexRateLimits?
    /// Set by `scanLocal` when live limits apply: the home to ask about and
    /// the cache that paces asking.
    private var live: (home: URL, cache: LimitCache)?
    private var caches: [String: LimitCache] = [:]

    private var home: URL { CodexAuth.home(override: onMain { Settings.shared.codexHome }) }

    func isInstalled() -> Bool {
        FileManager.default.fileExists(atPath: home.path)
    }

    func scanLocal() -> ProviderSnapshot {
        var snap = ProviderSnapshot(kind: kind)
        let home = self.home

        guard isInstalled() else {
            snap.status = .notInstalled
            lock.lock(); rollout = nil; live = nil; lock.unlock()
            return snap
        }

        let account = CodexAuth.load(home: home)
        if let account {
            snap.status = .ok
            snap.accountLabel = account.email
            snap.planName = account.planType
        } else {
            snap.status = .missing
        }

        let result = scanner.scan(home: home)
        snap.local = result.stats

        let wantsLive = onMain { Settings.shared.codexLiveLimits } && account?.hasChatGPTLogin == true
        lock.lock()
        rollout = result.rateLimits
        live = wantsLive ? (home, limitCache(for: account?.accountID)) : nil
        let cache = live?.cache
        lock.unlock()

        apply(rollout: result.rateLimits, live: cache?.current(), liveError: cache?.lastError, to: &snap)
        return snap
    }

    func fetchLimits(into snapshot: ProviderSnapshot, force: Bool,
                     completion: @escaping (ProviderSnapshot) -> Void) {
        lock.lock(); let live = self.live; let rollout = self.rollout; lock.unlock()
        guard let live else { completion(snapshot); return }

        var snap = snapshot
        // Codex keeps its own token; the cache only needs a key to hand back.
        live.cache.refresh(token: live.home.path, force: force, fetch: { path, done in
            CodexAppServer.readRateLimits(home: URL(fileURLWithPath: path), completion: done)
        }) { [weak self] _ in
            self?.apply(rollout: rollout, live: live.cache.current(), liveError: live.cache.lastError, to: &snap)
            completion(snap)
        }
    }

    /// Call with `lock` held.
    private func limitCache(for accountID: String?) -> LimitCache {
        let key = accountID.map { "codex.liveLimits.\($0)" } ?? "codex.liveLimits"
        if let existing = caches[key] { return existing }
        // Each read starts a process, so a failing one waits before the next.
        let cache = LimitCache(persistKey: key, failureFloor: 300)
        caches[key] = cache
        return cache
    }

    private func apply(rollout: CodexRateLimits?, live: ApiUsage?, liveError: String?,
                       to snap: inout ProviderSnapshot) {
        let observedAt: Date
        let fromLive: Bool
        if let live, live.fetchedAt >= (rollout?.observedAt ?? .distantPast) {
            snap.limits = live.limits
            if let plan = live.plan { snap.planName = plan }
            snap.planDetail = live.planDetail
            observedAt = live.fetchedAt
            fromLive = true
        } else if let rl = rollout {
            snap.limits = rl.limits
            if let plan = rl.planType { snap.planName = plan }
            snap.planDetail = rl.hasCredits ? rl.creditBalance.map { "credits \($0)" } : nil
            observedAt = rl.observedAt
            fromLive = false
        } else {
            if snap.status == .ok {
                snap.limitsError = liveError ?? "no rate-limit data yet — run `codex` once"
            }
            return
        }

        snap.limitsFetchedAt = observedAt
        snap.limitsError = nil
        // Old limits are never shown as current.
        if Date().timeIntervalSince(observedAt) > 6 * 3600 {
            let source = fromLive ? "limits as of the last live check" : "limits as of the last Codex run"
            snap.limitsError = liveError.map { "\(source) · \($0)" } ?? source
        }
    }
}
