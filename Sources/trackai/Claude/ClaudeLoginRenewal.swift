import Foundation

/// Has Claude Code renew its own expired login, so the plan limits keep
/// updating when Claude Code has not been opened for a while.
///
/// `/usage` is one of Claude Code's local commands: `claude -p /usage` reads the
/// plan usage without sending anything to the model. To read it, Claude Code
/// first renews its OAuth login exactly as it does at startup: under its own
/// lock, rotating the refresh token and saving the result to its own store.
/// trackai never handles the refresh token, so it can never race Claude Code
/// for it or log the user out.
enum ClaudeLoginRenewal {
    enum Outcome {
        case ran
        case unavailable(String)
        case failed(String)
    }

    static let arguments = [
        "-p", "/usage", "--output-format", "json",
        "--no-session-persistence",              // write no transcript
        "--strict-mcp-config",                   // start no MCP servers
        // Run none of the user's hooks and keep no auto-memory folder.
        "--settings", #"{"disableAllHooks":true,"autoMemoryEnabled":false}"#,
        // No such model: should a version ever pass `/usage` to the model
        // instead, Claude Code refuses the request before anything is billed.
        "--model", "trackai-no-model",
    ]

    /// A Claude Code version whose `/usage` did not run as the local command.
    /// It is never run again.
    private static let unsupportedVersionKey = "claude.renewalUnsupportedVersion"

    static func run(timeout: TimeInterval = 20) -> Outcome {
        guard let claude = CommandLineTool.find("claude") else {
            return .unavailable("Claude Code's `claude` command was not found")
        }
        // Leave Claude Code's updates to the user's own sessions.
        let env = CommandLineTool.environment(for: claude, adding: ["DISABLE_AUTOUPDATER": "1"])
        guard let version = CommandLineTool.run(claude, arguments: ["--version"], environment: env, timeout: 10)
            .flatMap({ $0.status == 0 ? String(decoding: $0.output, as: UTF8.self) : nil })?
            .trimmingCharacters(in: .whitespacesAndNewlines), !version.isEmpty else {
            return .failed("Claude Code did not report its version")
        }
        if UserDefaults.standard.string(forKey: unsupportedVersionKey) == version {
            return .unavailable("Claude Code \(version) can't renew its login in the background")
        }

        // An empty directory: no project settings, CLAUDE.md or trust prompt.
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("trackai-claude", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)

        guard let result = CommandLineTool.run(claude, arguments: arguments, environment: env,
                                               in: dir, timeout: timeout) else {
            return .failed("Claude Code did not finish renewing its login")
        }
        guard result.status == 0 else {
            return .failed("Claude Code exited with status \(result.status)")
        }
        guard answeredLocally(result.output) else {
            UserDefaults.standard.set(version, forKey: unsupportedVersionKey)
            return .unavailable("Claude Code \(version) can't renew its login in the background")
        }
        return .ran
    }

    /// True when the JSON result says `/usage` ran as a local command: no turn,
    /// no cost. Missing fields prove nothing.
    static func answeredLocally(_ output: Data) -> Bool {
        let text = String(decoding: output, as: UTF8.self)
        let candidates = [text] + text.split(separator: "\n").reversed().map(String.init)
        for candidate in candidates {
            guard let obj = (try? JSONSerialization.jsonObject(with: Data(candidate.utf8))) as? [String: Any],
                  obj["type"] as? String == "result" else { continue }
            guard let turns = obj["num_turns"] as? NSNumber,
                  let cost = obj["total_cost_usd"] as? NSNumber else { return false }
            return obj["local_command"] as? String == "usage" && turns.intValue == 0 && cost.doubleValue == 0
        }
        return false
    }
}
