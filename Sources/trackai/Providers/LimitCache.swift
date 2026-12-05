import Foundation

/// Polling discipline for a rate-limited usage endpoint: at most every 5 minutes,
/// at most once a minute even when forced, the last good result persisted across
/// restarts, exponential back-off on HTTP 429. Holds no tokens.
final class LimitCache {
    typealias Fetch = (String, @escaping (Result<ApiUsage, UsageAPIError>) -> Void) -> Void

    enum Outcome {
        case notDue
        case backingOff
        case fetched(ApiUsage)
        case failed(UsageAPIError)
    }

    private var cached: ApiUsage?
    private var backoffUntil = Date.distantPast
    private var consecutive429 = 0
    private var lastAttempt = Date.distantPast
    private var failure: String?
    private var lastFailure = Date.distantPast
    private let freshness: TimeInterval = 300
    private let forceFloor: TimeInterval = 60
    /// How long a failed fetch waits before the next unforced one.
    private let failureFloor: TimeInterval
    private let lock = NSLock()
    private let persistKey: String

    init(persistKey: String, failureFloor: TimeInterval = 0) {
        self.persistKey = persistKey
        self.failureFloor = failureFloor
    }

    /// The last good result, loading the persisted one on first use.
    func current() -> ApiUsage? {
        lock.lock()
        defer { lock.unlock() }
        loadPersistedIfNeeded()
        return cached
    }

    /// Why the latest fetch failed, until one succeeds.
    var lastError: String? {
        lock.lock()
        defer { lock.unlock() }
        return failure
    }

    func refresh(token: String?, force: Bool, fetch: Fetch, completion: @escaping (Outcome) -> Void) {
        let now = Date()

        lock.lock()
        loadPersistedIfNeeded()
        let inBackoff = backoffUntil > now
        let due = wantsFetch(force: force, now: now)
        if due && !inBackoff && token != nil { lastAttempt = now }
        lock.unlock()

        if inBackoff { completion(.backingOff); return }
        guard let token, due else { completion(.notDue); return }

        fetch(token) { [self] result in
            switch result {
            case .success(let fresh):
                lock.lock()
                cached = fresh
                backoffUntil = .distantPast
                consecutive429 = 0
                failure = nil
                lastFailure = .distantPast
                persist(fresh)
                lock.unlock()
                completion(.fetched(fresh))
            case .failure(let err):
                lock.lock()
                failure = err.description
                lastFailure = Date()
                if case .rateLimited(let retryAfter) = err {
                    consecutive429 += 1
                    // 5 → 10 → 20 → 40 → 60 min, or Retry-After when it is longer.
                    var delay = min(3600, 300 * pow(2, Double(consecutive429 - 1)))
                    if let retryAfter, retryAfter > delay { delay = retryAfter }
                    backoffUntil = Date().addingTimeInterval(delay)
                }
                lock.unlock()
                completion(.failed(err))
            }
        }
    }

    /// Whether `refresh` would call the endpoint now, so a provider can skip
    /// the work of getting a token when it would not.
    func isDue(force: Bool) -> Bool {
        let now = Date()
        lock.lock()
        defer { lock.unlock() }
        loadPersistedIfNeeded()
        return backoffUntil <= now && wantsFetch(force: force, now: now)
    }

    /// Call with `lock` held.
    private func wantsFetch(force: Bool, now: Date) -> Bool {
        // Even a manual refresh will not hammer the endpoint more than once a minute.
        if force { return now.timeIntervalSince(lastAttempt) > forceFloor }
        if now.timeIntervalSince(lastFailure) < failureFloor { return false }
        return !(cached.map { now.timeIntervalSince($0.fetchedAt) < freshness } ?? false)
    }

    private func loadPersistedIfNeeded() {
        guard cached == nil,
              let data = UserDefaults.standard.data(forKey: persistKey),
              let dict = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let usage = ApiUsage.fromDict(dict) else { return }
        cached = usage
    }

    private func persist(_ usage: ApiUsage) {
        if let data = try? JSONSerialization.data(withJSONObject: usage.toDict()) {
            UserDefaults.standard.set(data, forKey: persistKey)
        }
    }
}
