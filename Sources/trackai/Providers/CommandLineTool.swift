import Foundation

/// Finds and runs the agents' own CLIs (`gh`, `claude`, `codex`).
enum CommandLineTool {
    /// An app started from the menu bar or at login has only the system PATH,
    /// which leaves out the usual Homebrew, npm and user install locations.
    static var searchPath: [String] {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let inherited = (ProcessInfo.processInfo.environment["PATH"] ?? "").split(separator: ":").map(String.init)
        var extra = ["/opt/homebrew/bin", "/usr/local/bin", "\(home)/.local/bin",
                     "\(home)/.claude/local", "\(home)/.npm-global/bin", "\(home)/.bun/bin",
                     "\(home)/.volta/bin", "/usr/bin", "/bin"]
        // nvm keeps one bin directory per Node version; prefer the newest.
        let nvm = "\(home)/.nvm/versions/node"
        if let versions = try? FileManager.default.contentsOfDirectory(atPath: nvm) {
            extra += versions.sorted { $0.compare($1, options: .numeric) == .orderedDescending }
                .map { "\(nvm)/\($0)/bin" }
        }
        var seen = Set<String>()
        return (inherited + extra).filter { !$0.isEmpty && seen.insert($0).inserted }
    }

    static func find(_ name: String) -> URL? {
        let fm = FileManager.default
        for dir in searchPath {
            let candidate = URL(fileURLWithPath: dir).appendingPathComponent(name)
            if fm.isExecutableFile(atPath: candidate.path) { return candidate }
        }
        return nil
    }

    /// Our environment, with a PATH that also reaches the interpreter an npm
    /// install starts with (`#!/usr/bin/env node`).
    static func environment(for tool: URL, adding extra: [String: String] = [:]) -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = ([tool.deletingLastPathComponent().path] + searchPath).joined(separator: ":")
        env.merge(extra) { _, new in new }
        return env
    }

    /// Runs `tool` with stdin closed and returns its exit status and stdout, or
    /// nil when it could not start or had to be stopped after `timeout`.
    /// Output stays in memory: it can be a credential (`gh auth token`).
    static func run(_ tool: URL, arguments: [String], environment: [String: String]? = nil,
                    in directory: URL? = nil, timeout: TimeInterval) -> (status: Int32, output: Data)? {
        let proc = Process()
        proc.executableURL = tool
        proc.arguments = arguments
        proc.environment = environment ?? self.environment(for: tool)
        if let directory { proc.currentDirectoryURL = directory }
        let pipe = Pipe()
        proc.standardInput = FileHandle.nullDevice
        proc.standardOutput = pipe
        proc.standardError = FileHandle.nullDevice

        let output = Output()
        pipe.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            if chunk.isEmpty {
                handle.readabilityHandler = nil
                output.close()
            } else {
                output.append(chunk)
            }
        }
        guard (try? proc.run()) != nil else {
            pipe.fileHandleForReading.readabilityHandler = nil
            return nil
        }

        let watchdog = DispatchWorkItem {
            output.timedOut = true
            stop(proc)
        }
        DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: watchdog)
        proc.waitUntilExit()
        watchdog.cancel()
        // A helper the tool left running can hold stdout open; don't wait on it.
        _ = output.closed.wait(timeout: .now() + 2)
        pipe.fileHandleForReading.readabilityHandler = nil

        guard proc.terminationReason == .exit, !output.timedOut else { return nil }
        return (proc.terminationStatus, output.data)
    }

    /// SIGTERM, then SIGKILL if the process is still there after `grace`.
    static func stop(_ proc: Process, grace: TimeInterval = 2) {
        guard proc.isRunning else { return }
        proc.terminate()
        let pid = proc.processIdentifier
        DispatchQueue.global().asyncAfter(deadline: .now() + grace) {
            if proc.isRunning { kill(pid, SIGKILL) }
        }
    }

    private final class Output {
        private let lock = NSLock()
        private var buffer = Data()
        private var didTimeOut = false
        let closed = DispatchSemaphore(value: 0)

        var data: Data {
            lock.lock(); defer { lock.unlock() }
            return buffer
        }

        var timedOut: Bool {
            get { lock.lock(); defer { lock.unlock() }; return didTimeOut }
            set { lock.lock(); didTimeOut = newValue; lock.unlock() }
        }

        func append(_ chunk: Data) {
            lock.lock(); buffer.append(chunk); lock.unlock()
        }

        func close() { closed.signal() }
    }
}
