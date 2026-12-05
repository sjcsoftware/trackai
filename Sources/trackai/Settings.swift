import Foundation
import SwiftUI
import ServiceManagement

/// Which number the menu bar (and the overview bars) reports.
/// There is no daily metric: none of the providers has a daily limit. A stored
/// "daily" from an older version falls back to the session limit.
enum UsageMetric: String, CaseIterable, Identifiable, Codable {
    case weekly
    case session

    var id: String { rawValue }

    var label: String {
        switch self {
        case .weekly: return "Weekly limit"
        case .session: return "Session (5h) limit · Copilot: monthly"
        }
    }

    var shortLabel: String {
        switch self {
        case .weekly: return "Weekly"
        case .session: return "Session"
        }
    }
}

/// Reads a value on the main thread. Provider scans run on a utility queue but
/// need settings that only the UI mutates, and blocking there is safe because
/// nothing on main ever waits for a scan.
func onMain<T>(_ body: () -> T) -> T {
    Thread.isMainThread ? body() : DispatchQueue.main.sync(execute: body)
}

final class Settings: ObservableObject {
    static let shared = Settings()
    private let d = UserDefaults.standard

    // Layout
    @Published var providerOrder: [ProviderKind] {
        didSet { d.set(providerOrder.map(\.rawValue), forKey: "providerOrder") }
    }
    @Published var enabledProviders: Set<ProviderKind> {
        didSet { d.set(enabledProviders.map(\.rawValue).sorted(), forKey: "enabledProviders") }
    }

    // Menu bar
    @Published var menuBarMetric: UsageMetric { didSet { d.set(menuBarMetric.rawValue, forKey: "menuBarMetric") } }
    /// Providers drawn in the menu bar, one mark each, left to right in
    /// `providerOrder`. None: one bolt for the average of every enabled provider.
    @Published var menuBarIcons: Set<ProviderKind> {
        didSet { d.set(menuBarIcons.map(\.rawValue).sorted(), forKey: "menuBarIcons") }
    }
    @Published var showPercentInMenuBar: Bool { didSet { d.set(showPercentInMenuBar, forKey: "showPercentInMenuBar") } }

    // Colors
    @Published var warnThreshold: Double { didSet { d.set(warnThreshold, forKey: "warnThreshold") } }
    @Published var critThreshold: Double { didSet { d.set(critThreshold, forKey: "critThreshold") } }

    // Appearance
    @Published var transparency: Double { didSet { d.set(transparency, forKey: "transparency") } }
    @Published var opaqueBackground: Bool { didSet { d.set(opaqueBackground, forKey: "opaqueBackground") } }

    // General
    @Published var refreshInterval: Double { didSet { d.set(refreshInterval, forKey: "refreshInterval") } }
    @Published var launchAtLogin: Bool {
        didSet {
            d.set(launchAtLogin, forKey: "launchAtLogin")
            applyLaunchAtLogin()
        }
    }

    // Provider configuration
    @Published var claudeExtraConfigDirs: [String] {
        didSet { d.set(claudeExtraConfigDirs, forKey: "claudeExtraConfigDirs") }
    }
    @Published var codexHome: String { didSet { d.set(codexHome, forKey: "codexHome") } }
    /// Read Claude Code's Keychain item through `/usr/bin/security` instead of
    /// the Security API, so an ad-hoc-signed update never re-prompts.
    @Published var claudeSkipKeychainPrompt: Bool {
        didSet { d.set(claudeSkipKeychainPrompt, forKey: "claudeSkipKeychainPrompt") }
    }
    /// When Claude Code's login has expired, have Claude Code renew it
    /// (`claude -p /usage`, a local command) instead of waiting to be opened.
    @Published var claudeRenewLogin: Bool { didSet { d.set(claudeRenewLogin, forKey: "claudeRenewLogin") } }
    /// Ask `codex app-server` for the current limits instead of waiting for the
    /// next Codex session to log them.
    @Published var codexLiveLimits: Bool { didSet { d.set(codexLiveLimits, forKey: "codexLiveLimits") } }

    private init() {
        let storedOrder = (d.stringArray(forKey: "providerOrder") ?? []).compactMap(ProviderKind.init(rawValue:))
        // Append any provider added by a later version so nothing silently vanishes.
        providerOrder = storedOrder + ProviderKind.defaultOrder.filter { !storedOrder.contains($0) }

        // Providers added since these settings were saved start out enabled.
        // `providerOrder` cannot say which ones are new: it is only stored once
        // the user reorders. Versions before this marker knew Claude and Codex.
        let defaults = d
        let known = defaults.stringArray(forKey: "knownProviders")?.compactMap(ProviderKind.init(rawValue:))
            ?? [.claude, .codex]
        let added = ProviderKind.allCases.filter { !known.contains($0) }
        defaults.set(ProviderKind.allCases.map(\.rawValue), forKey: "knownProviders")

        func storedSelection(_ key: String) -> Set<ProviderKind> {
            guard let stored = defaults.stringArray(forKey: key) else { return Set(ProviderKind.allCases) }
            let selection = Set(stored.compactMap(ProviderKind.init(rawValue:))).union(added)
            if !added.isEmpty { defaults.set(selection.map(\.rawValue).sorted(), forKey: key) }
            return selection
        }

        let enabled = storedSelection("enabledProviders")
        enabledProviders = enabled

        menuBarMetric = UsageMetric(rawValue: d.string(forKey: "menuBarMetric") ?? "") ?? .session
        // Providers added later are not put in the menu bar unasked: a new
        // mark would widen the item.
        if let stored = defaults.stringArray(forKey: "menuBarIcons") {
            menuBarIcons = Set(stored.compactMap(ProviderKind.init(rawValue:)))
        } else {
            let icons = Self.legacyMenuBarIcons(defaults, enabled: enabled)
            menuBarIcons = icons
            defaults.set(icons.map(\.rawValue).sorted(), forKey: "menuBarIcons")
            for key in ["menuBarMode", "menuBarProviders", "menuBarSingleProvider"] { defaults.removeObject(forKey: key) }
        }
        showPercentInMenuBar = d.object(forKey: "showPercentInMenuBar") as? Bool ?? true

        warnThreshold = d.object(forKey: "warnThreshold") as? Double ?? 50
        critThreshold = d.object(forKey: "critThreshold") as? Double ?? 80

        transparency = d.object(forKey: "transparency") as? Double ?? 0.65
        opaqueBackground = d.bool(forKey: "opaqueBackground")

        refreshInterval = d.object(forKey: "refreshInterval") as? Double ?? 120
        launchAtLogin = d.bool(forKey: "launchAtLogin")

        claudeExtraConfigDirs = d.stringArray(forKey: "claudeExtraConfigDirs") ?? []
        codexHome = d.string(forKey: "codexHome") ?? ""
        claudeSkipKeychainPrompt = d.object(forKey: "claudeSkipKeychainPrompt") as? Bool ?? true
        claudeRenewLogin = d.object(forKey: "claudeRenewLogin") as? Bool ?? true
        codexLiveLimits = d.object(forKey: "codexLiveLimits") as? Bool ?? true
    }

    /// Before 0.5.2 the menu bar showed one thing, picked by `menuBarMode`;
    /// keep that look. "single" becomes that provider alone; "average" and
    /// "highest" become the bolt, unless only one provider was ticked, which
    /// already showed that provider's mark.
    private static func legacyMenuBarIcons(_ d: UserDefaults, enabled: Set<ProviderKind>) -> Set<ProviderKind> {
        if d.string(forKey: "menuBarMode") == "single" {
            return [ProviderKind(rawValue: d.string(forKey: "menuBarSingleProvider") ?? "") ?? .claude]
        }
        guard let stored = d.stringArray(forKey: "menuBarProviders") else { return [] }
        let ticked = Set(stored.compactMap(ProviderKind.init(rawValue:))).intersection(enabled)
        return ticked.count == 1 ? ticked : []
    }

    /// The providers whose boxes are shown, in the user's order.
    var visibleProviders: [ProviderKind] {
        providerOrder.filter { enabledProviders.contains($0) }
    }

    /// The providers drawn in the menu bar, left to right.
    var menuBarProviders: [ProviderKind] {
        visibleProviders.filter { menuBarIcons.contains($0) }
    }

    /// Red never sits below orange, however the user drags the two sliders.
    private var effectiveCrit: Double { max(critThreshold, warnThreshold) }

    func usageColor(percent: Double) -> Color {
        if percent < warnThreshold { return .green }
        if percent < effectiveCrit { return .orange }
        return .red
    }

    func usageNSColor(percent: Double) -> NSColor {
        if percent < warnThreshold { return .systemGreen }
        if percent < effectiveCrit { return .systemOrange }
        return .systemRed
    }

    private func applyLaunchAtLogin() {
        guard Bundle.main.bundleIdentifier != nil else { return }
        do {
            if launchAtLogin {
                try SMAppService.mainApp.register()
            } else {
                try SMAppService.mainApp.unregister()
            }
        } catch {
            NSLog("trackai: launch-at-login change failed: \(error)")
        }
    }
}
