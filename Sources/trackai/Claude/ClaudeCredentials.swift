import Foundation
import Security

struct ClaudeCredentials {
    let accessToken: String
    let expiresAt: Date?
    // Both as of sign-in: Claude Code does not rewrite them when the plan
    // changes, so the profile's plan (`ClaudeProfile.currentPlan`) wins.
    let subscriptionType: String?
    let rateLimitTier: String?
    var accountUuid: String?
    /// Claude Code holds a refresh token that has not lapsed, so it can renew
    /// this login itself. trackai only checks that one is there, never uses it.
    var canRenew = false

    var isExpired: Bool {
        guard let expiresAt else { return false }
        return expiresAt.timeIntervalSinceNow < 60
    }
}

/// The `oauthAccount` profile Claude Code keeps refreshing in its claude.json:
/// who is signed in, and the plan as it is now ("max", on the
/// "default_claude_max_5x" tier), which the credentials do not track.
struct ClaudeProfile {
    var email: String?
    var organization: String?
    var accountUuid: String?
    var plan: String?
    var planTier: String?

    /// (plan, tier) for this login: the profile's when it is the same account,
    /// else what the credentials recorded at sign-in.
    func currentPlan(_ creds: ClaudeCredentials) -> (plan: String?, tier: String?) {
        let same = accountUuid == nil || creds.accountUuid == nil || accountUuid == creds.accountUuid
        if same, let plan { return (plan, planTier ?? creds.rateLimitTier) }
        return (creds.subscriptionType, creds.rateLimitTier)
    }

    /// `claude_max` -> `max`, `claude_pro` -> `pro`, and so on.
    static func plan(fromOrganizationType value: Any?) -> String? {
        guard let raw = (value as? String)?.trimmingCharacters(in: .whitespaces).lowercased(),
              !raw.isEmpty else { return nil }
        return raw.hasPrefix("claude_") && raw.count > 7 ? String(raw.dropFirst(7)) : raw
    }

    /// What the badge says: "Max 5x" for `max` on a `default_claude_max_5x`
    /// tier, else the plan capitalised.
    static func label(plan: String?, tier: String?) -> String? {
        guard let plan, !plan.isEmpty else { return nil }
        var label = plan.replacingOccurrences(of: "_", with: " ").split(separator: " ")
            .map { $0.prefix(1).uppercased() + $0.dropFirst() }.joined(separator: " ")
        if let tier, tier.lowercased().contains(plan.lowercased()),
           let range = tier.range(of: #"_(\d+x)$"#, options: .regularExpression) {
            label += " " + tier[range].dropFirst()
        }
        return label
    }
}

/// Reads the login Claude Code already established, so the user never pastes a token.
enum ClaudeAuth {
    static let keychainService = "Claude Code-credentials"

    /// ~/.claude, or $CLAUDE_CONFIG_DIR when set.
    static var defaultConfigDir: URL {
        if let env = ProcessInfo.processInfo.environment["CLAUDE_CONFIG_DIR"], !env.isEmpty {
            return URL(fileURLWithPath: (env as NSString).expandingTildeInPath)
        }
        return FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".claude")
    }

    /// Every config dir we should scan: the default plus user-added ones.
    static func configDirs(extra: [String]) -> [URL] {
        var dirs: [URL] = [defaultConfigDir]
        var seen = Set([defaultConfigDir.standardizedFileURL.path])
        for raw in extra {
            let expanded = (raw as NSString).expandingTildeInPath
            var isDir: ObjCBool = false
            guard FileManager.default.fileExists(atPath: expanded, isDirectory: &isDir), isDir.boolValue else { continue }
            let url = URL(fileURLWithPath: expanded)
            guard seen.insert(url.standardizedFileURL.path).inserted else { continue }
            dirs.append(url)
        }
        return dirs
    }

    /// The `oauthAccount` profile from claude.json next to the config dir:
    /// `~/.claude.json` for the default dir, `<dir>/.claude.json` for others.
    static func profile(configDir: URL) -> ClaudeProfile {
        var candidates = [configDir.appendingPathComponent(".claude.json")]
        let home = FileManager.default.homeDirectoryForCurrentUser
        if configDir.standardizedFileURL.path == home.appendingPathComponent(".claude").path {
            candidates.append(home.appendingPathComponent(".claude.json"))
        }
        for url in candidates {
            guard let data = try? Data(contentsOf: url),
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let oauth = obj["oauthAccount"] as? [String: Any] else { continue }
            func text(_ key: String) -> String? {
                (oauth[key] as? String).flatMap { $0.isEmpty ? nil : $0 }
            }
            return ClaudeProfile(email: text("emailAddress"),
                                 organization: text("organizationName"),
                                 accountUuid: text("accountUuid"),
                                 plan: ClaudeProfile.plan(fromOrganizationType: oauth["organizationType"]),
                                 planTier: text("userRateLimitTier") ?? text("organizationRateLimitTier"))
        }
        return ClaudeProfile()
    }

    /// Credentials file first, then the Keychain (default config dir only).
    static func load(configDir: URL, isDefault: Bool, skipKeychainPrompt: Bool) -> ClaudeCredentials? {
        if let creds = readCredentialsFile(configDir: configDir) { return creds }
        if isDefault { return readKeychain(skipPrompt: skipKeychainPrompt) }
        return nil
    }

    static func readCredentialsFile(configDir: URL) -> ClaudeCredentials? {
        guard let data = try? Data(contentsOf: configDir.appendingPathComponent(".credentials.json")) else { return nil }
        return parse(data: data)
    }

    /// Claude Code saves this item with `/usr/bin/security add-generic-password -U`,
    /// so Apple's `security` tool stays on the item's access list and reads it
    /// without a prompt. trackai itself is ad-hoc signed: each build has a new
    /// code hash, so a direct read asks for the login password again after every
    /// update, however often the user clicks "Always Allow".
    static func readKeychain(skipPrompt: Bool) -> ClaudeCredentials? {
        if skipPrompt { return readKeychainViaCLI() }
        switch copyKeychainItem(interactive: false) {
        case .found(let data): return parse(data: data)
        case .missing: return nil
        case .needsPrompt: break
        }
        KeychainPromptHint.show()
        defer { KeychainPromptHint.hide() }
        if case .found(let data) = copyKeychainItem(interactive: true) { return parse(data: data) }
        // Fall back to the `security` CLI, which can succeed when the direct
        // API is denied.
        return readKeychainViaCLI()
    }

    private enum KeychainRead { case found(Data), missing, needsPrompt }

    private static func copyKeychainItem(interactive: Bool) -> KeychainRead {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        // The file-based login keychain ignores kSecUseAuthenticationUI; this
        // process-wide switch is the only way to ask without showing a dialog.
        if !interactive { SecKeychainSetUserInteractionAllowed(false) }
        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if !interactive { SecKeychainSetUserInteractionAllowed(true) }
        if status == errSecSuccess, let data = result as? Data { return .found(data) }
        if status == errSecItemNotFound || interactive { return .missing }
        return .needsPrompt
    }

    private static func readKeychainViaCLI() -> ClaudeCredentials? {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/security")
        proc.arguments = ["find-generic-password", "-s", keychainService, "-w"]
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = Pipe()
        guard (try? proc.run()) != nil else { return nil }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        proc.waitUntilExit()
        guard proc.terminationStatus == 0 else { return nil }
        return parse(data: data)
    }

    private static func parse(data: Data) -> ClaudeCredentials? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        let oauth = (obj["claudeAiOauth"] as? [String: Any]) ?? obj
        guard let token = oauth["accessToken"] as? String, !token.isEmpty else { return nil }
        var expires: Date?
        if let ms = oauth["expiresAt"] as? Double { expires = Date(timeIntervalSince1970: ms / 1000) }
        let hasRefresh = (oauth["refreshToken"] as? String).map { !$0.isEmpty } ?? false
        let refreshLapsed = (oauth["refreshTokenExpiresAt"] as? Double).map { $0 / 1000 < Date().timeIntervalSince1970 } ?? false
        return ClaudeCredentials(accessToken: token,
                                 expiresAt: expires,
                                 subscriptionType: oauth["subscriptionType"] as? String,
                                 rateLimitTier: oauth["rateLimitTier"] as? String,
                                 accountUuid: (oauth["accountUuid"] as? String).flatMap { $0.isEmpty ? nil : $0 },
                                 canRenew: hasRefresh && !refreshLapsed)
    }
}
