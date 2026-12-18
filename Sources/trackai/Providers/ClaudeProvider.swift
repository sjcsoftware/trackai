import Foundation

/// Claude Code: local transcripts for token counts, Anthropic's OAuth usage
/// endpoint for the plan windows. When the stored login has expired, Claude
/// Code is asked to renew it (`ClaudeLoginRenewal`) rather than waiting for the
/// user to open it.
final class ClaudeProvider: UsageProvider {
    let kind: ProviderKind = .claude

    /// What `scanLocal` learned, for `fetchLimits`. Settings are captured here
    /// because the CLI modes block main while `fetchLimits` runs.
    private struct Login {
        var token: String?          // nil while expired
        var renewable = false       // expired, and Claude Code can renew it
        var skipPrompt = true
    }

    private let scanner = ClaudeTranscriptScanner()
    private var login = Login()
    private var lastRenewal = Date.distantPast

    // Anthropic rate-limits the usage endpoint per token, so polling goes
    // through LimitCache's freshness floors and back-off.
    private let cache = LimitCache(persistKey: "claude.apiCache")
    private let lock = NSLock()

    func isInstalled() -> Bool {
        FileManager.default.fileExists(atPath: ClaudeAuth.defaultConfigDir.path)
    }

    func scanLocal() -> ProviderSnapshot {
        var snap = ProviderSnapshot(kind: kind)
        let extra = onMain { Settings.shared.claudeExtraConfigDirs }
        let dirs = ClaudeAuth.configDirs(extra: extra)
        let primary = dirs[0]

        guard isInstalled() || dirs.count > 1 else {
            snap.status = .notInstalled
            lock.lock(); login = Login(); lock.unlock()
            return snap
        }

        let profile = ClaudeAuth.profile(configDir: primary)
        snap.accountLabel = profile.email
        let skipPrompt = onMain { Settings.shared.claudeSkipKeychainPrompt }
        let renew = onMain { Settings.shared.claudeRenewLogin }
        var current = Login(skipPrompt: skipPrompt)
        if let creds = ClaudeAuth.load(configDir: primary, isDefault: true, skipKeychainPrompt: skipPrompt) {
            snap.status = creds.isExpired ? .expired : .ok
            // The plan Claude Code recorded at sign-in goes stale on an
            // upgrade; its profile has the current one.
            let plan = profile.currentPlan(creds)
            snap.planName = plan.plan
            snap.planLabel = ClaudeProfile.label(plan: plan.plan, tier: plan.tier)
            // "default_claude_ai" is noise; only surface a distinctive tier.
            snap.planDetail = plan.tier.flatMap { $0.hasPrefix("default") ? nil : $0 }
            current.token = creds.isExpired ? nil : creds.accessToken
            current.renewable = renew && creds.isExpired && creds.canRenew
        } else {
            snap.status = .missing
        }
        lock.lock(); login = current; lock.unlock()

        snap.local = scanner.scan(configDirs: dirs)

        applied(cache.current(), to: &snap)
        return snap
    }

    func fetchLimits(into snapshot: ProviderSnapshot, force: Bool,
                     completion: @escaping (ProviderSnapshot) -> Void) {
        lock.lock(); let current = login; lock.unlock()
        guard current.token == nil, current.renewable,
              cache.isDue(force: force), claimRenewal(force: force) else {
            fetch(into: snapshot, force: force, completion: completion)
            return
        }

        DispatchQueue.global(qos: .utility).async { [weak self] in
            guard let self else { completion(snapshot); return }
            var snap = snapshot
            let outcome = ClaudeLoginRenewal.run()
            if let creds = ClaudeAuth.load(configDir: ClaudeAuth.defaultConfigDir, isDefault: true,
                                           skipKeychainPrompt: current.skipPrompt),
               !creds.isExpired {
                snap.status = .ok
                self.lock.lock()
                self.login.token = creds.accessToken
                self.login.renewable = false
                self.lock.unlock()
            } else {
                NSLog("trackai: Claude Code did not renew its login (\(outcome))")
            }
            self.fetch(into: snap, force: force, completion: completion)
        }
    }

    /// At most one renewal every 15 minutes (one a minute when asked by hand),
    /// so a login Claude Code cannot renew does not start it on every refresh.
    private func claimRenewal(force: Bool) -> Bool {
        let now = Date()
        lock.lock()
        defer { lock.unlock() }
        guard now.timeIntervalSince(lastRenewal) > (force ? 60 : 900) else { return false }
        lastRenewal = now
        return true
    }

    private func fetch(into snapshot: ProviderSnapshot, force: Bool,
                       completion: @escaping (ProviderSnapshot) -> Void) {
        var snap = snapshot
        lock.lock(); let token = login.token; lock.unlock()

        cache.refresh(token: token, force: force, fetch: ClaudeUsageAPI.fetch) { [weak self] outcome in
            guard let self else { completion(snap); return }
            switch outcome {
            case .notDue:
                break
            case .backingOff:
                if self.cache.current() == nil { snap.limitsError = "rate limited — retrying soon" }
            case .fetched(let fresh):
                snap.limitsError = nil
                self.applied(fresh, to: &snap)
            case .failed(let err):
                if snap.limits.isEmpty { snap.limitsError = err.description }
            }
            completion(snap)
        }
    }

    private func applied(_ usage: ApiUsage?, to snap: inout ProviderSnapshot) {
        guard let usage else { return }
        snap.limits = usage.limits
        snap.limitsFetchedAt = usage.fetchedAt
        if let credits = usage.extraCreditsUSD {
            snap.planDetail = [snap.planDetail, "extra credits \(Formatting.usd(credits))"]
                .compactMap { $0 }.joined(separator: " · ")
        }
    }
}
