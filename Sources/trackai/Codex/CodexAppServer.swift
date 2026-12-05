import Foundation

/// Reads the account's live rate limits from the Codex CLI itself, over the
/// JSON-RPC protocol `codex app-server` speaks on stdio (the one Codex's IDE
/// extension and desktop app use). Codex loads its own login and renews it when
/// stale; trackai never sees a token and never calls OpenAI. No thread is
/// started, so nothing is added to the rollout logs.
enum CodexAppServer {
    static func readRateLimits(home: URL, timeout: TimeInterval = 15,
                               completion: @escaping (Result<ApiUsage, UsageAPIError>) -> Void) {
        guard let codex = CommandLineTool.find("codex") else {
            completion(.failure(.tool("Codex's `codex` command was not found")))
            return
        }
        // Writing to an app-server that has already quit must fail, not kill us.
        signal(SIGPIPE, SIG_IGN)

        let proc = Process()
        proc.executableURL = codex
        proc.arguments = ["app-server"]
        proc.environment = CommandLineTool.environment(for: codex, adding: ["CODEX_HOME": home.path])
        proc.currentDirectoryURL = FileManager.default.temporaryDirectory
        let input = Pipe()
        let output = Pipe()
        proc.standardInput = input
        proc.standardOutput = output
        proc.standardError = FileHandle.nullDevice

        let session = Session(proc: proc, input: input.fileHandleForWriting,
                              output: output.fileHandleForReading, completion: completion)
        output.fileHandleForReading.readabilityHandler = { handle in
            let data = handle.availableData
            if data.isEmpty {
                session.finish(.failure(.tool("Codex closed the connection")))
            } else {
                session.receive(data)
            }
        }
        // Stdout reaches EOF once its last answer has been read; this is only a
        // fallback for a helper process that keeps stdout open.
        proc.terminationHandler = { _ in
            DispatchQueue.global().asyncAfter(deadline: .now() + 1) {
                session.finish(.failure(.tool("Codex quit before answering")))
            }
        }
        do {
            try proc.run()
        } catch {
            session.finish(.failure(.tool("Couldn't start Codex: \(error.localizedDescription)")))
            return
        }
        session.send(["id": 1, "method": "initialize",
                      "params": ["clientInfo": ["name": "trackai", "title": "trackai", "version": AppInfo.version]]])
        DispatchQueue.global().asyncAfter(deadline: .now() + timeout) {
            session.finish(.failure(.tool("Codex did not answer")))
        }
    }

    /// `account/rateLimits/read`'s result: `rateLimits.{primary,secondary}`
    /// carry `usedPercent`, `windowDurationMins` and `resetsAt` (epoch seconds).
    static func parse(_ result: [String: Any], at date: Date = Date()) -> ApiUsage? {
        guard let snapshot = result["rateLimits"] as? [String: Any] else { return nil }
        var limits: [LimitInfo] = []
        for (key, kind) in [("primary", "session"), ("secondary", "weekly")] {
            guard let window = snapshot[key] as? [String: Any] else { continue }
            limits.append(CodexRateLimits.window(
                kind: kind,
                percent: (window["usedPercent"] as? NSNumber)?.doubleValue ?? 0,
                minutes: (window["windowDurationMins"] as? NSNumber)?.intValue ?? 0,
                resetsAt: (window["resetsAt"] as? NSNumber).map { Date(timeIntervalSince1970: $0.doubleValue) }))
        }
        guard !limits.isEmpty else { return nil }

        var usage = ApiUsage(limits: limits, extraCreditsUSD: nil, fetchedAt: date)
        if let plan = snapshot["planType"] as? String, plan != "unknown" { usage.plan = plan }
        if let credits = snapshot["credits"] as? [String: Any], credits["hasCredits"] as? Bool == true,
           let balance = credits["balance"] as? String {
            usage.planDetail = "credits \(balance)"
        }
        return usage
    }

    /// One request/response exchange. Messages are newline-delimited JSON.
    private final class Session {
        private let proc: Process
        private let input: FileHandle
        private let output: FileHandle
        private var completion: ((Result<ApiUsage, UsageAPIError>) -> Void)?
        private var buffer = Data()
        private let lock = NSLock()

        init(proc: Process, input: FileHandle, output: FileHandle,
             completion: @escaping (Result<ApiUsage, UsageAPIError>) -> Void) {
            self.proc = proc
            self.input = input
            self.output = output
            self.completion = completion
        }

        func send(_ message: [String: Any]) {
            guard var data = try? JSONSerialization.data(withJSONObject: message) else { return }
            data.append(0x0A)
            try? input.write(contentsOf: data)
        }

        func receive(_ data: Data) {
            lock.lock()
            buffer.append(data)
            var lines: [Data] = []
            while let newline = buffer.firstIndex(of: 0x0A) {
                lines.append(Data(buffer[buffer.startIndex..<newline]))
                buffer = Data(buffer[buffer.index(after: newline)...])
            }
            lock.unlock()
            lines.forEach(handle)
        }

        private func handle(_ line: Data) {
            // Notifications and the server's own requests carry a method; only
            // responses to our requests matter.
            guard let message = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any],
                  message["method"] == nil,
                  let id = (message["id"] as? NSNumber)?.intValue else { return }
            if let error = message["error"] as? [String: Any] {
                finish(.failure(.tool((error["message"] as? String) ?? "Codex could not read the limits")))
                return
            }
            switch id {
            case 1:
                send(["method": "initialized"])
                send(["id": 2, "method": "account/rateLimits/read"])
            case 2:
                if let result = message["result"] as? [String: Any], let usage = CodexAppServer.parse(result) {
                    finish(.success(usage))
                } else {
                    finish(.failure(.badResponse))
                }
            default:
                break
            }
        }

        func finish(_ result: Result<ApiUsage, UsageAPIError>) {
            lock.lock()
            let done = completion
            completion = nil
            lock.unlock()
            guard let done else { return }

            output.readabilityHandler = nil
            proc.terminationHandler = nil
            try? input.close()
            CommandLineTool.stop(proc)
            done(result)
        }
    }
}
