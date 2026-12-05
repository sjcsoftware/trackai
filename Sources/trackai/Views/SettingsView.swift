import SwiftUI
import UniformTypeIdentifiers

struct SettingsView: View {
    @ObservedObject var settings = Settings.shared
    @ObservedObject var state: AppState
    @State private var newClaudeDir = ""
    @State private var dragging: ProviderKind?

    var body: some View {
        Form {
            orderSection
            menuBarSection
            thresholdSection
            appearanceSection
            providerSection
            generalSection
        }
        .formStyle(.grouped)
        .frame(width: 460, height: 620)
    }

    // MARK: 1. Box order

    private var orderSection: some View {
        Section {
            HStack(spacing: 10) {
                ForEach(settings.providerOrder) { kind in
                    orderTile(kind)
                        .onDrag {
                            dragging = kind
                            return NSItemProvider(object: kind.rawValue as NSString)
                        }
                        .onDrop(of: [.text],
                                delegate: ProviderDropDelegate(target: kind,
                                                               dragging: $dragging,
                                                               order: $settings.providerOrder))
                }
                Spacer()
            }
            .animation(.easeInOut(duration: 0.18), value: settings.providerOrder)
            Text("Drag the logos through each other to change the order the boxes appear in.")
                .font(.system(size: 10)).foregroundStyle(.secondary)
        } header: {
            Text("Provider order")
        }
    }

    private func orderTile(_ kind: ProviderKind) -> some View {
        let on = settings.enabledProviders.contains(kind)
        return VStack(spacing: 5) {
            ProviderMarkView(kind: kind, size: 24)
            Text(kind.displayName)
                .font(.system(size: 9.5, weight: .medium))
                .foregroundStyle(.secondary)
        }
        .frame(width: 96, height: 60)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color.primary.opacity(dragging == kind ? 0.16 : 0.07))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.10), lineWidth: 0.5)
        )
        .opacity(on ? 1 : 0.4)
        .help(on ? "Drag to reorder" : "Disabled — enable it under Providers")
    }

    // MARK: 2. What the menu bar follows

    private var menuBarSection: some View {
        Section {
            VStack(alignment: .leading, spacing: 2) {
                Text("Show in menu bar").font(.system(size: 11)).foregroundStyle(.secondary)
                ForEach(settings.providerOrder) { kind in
                    Toggle(isOn: Binding(
                        get: { settings.menuBarIcons.contains(kind) },
                        set: { on in
                            if on { settings.menuBarIcons.insert(kind) }
                            else { settings.menuBarIcons.remove(kind) }
                        })) {
                        HStack(spacing: 6) {
                            ProviderMarkView(kind: kind, size: 13)
                            Text(kind.displayName)
                        }
                    }
                    // A disabled provider has no data to draw.
                    .disabled(!settings.enabledProviders.contains(kind))
                }
            }
            Picker("Metric", selection: $settings.menuBarMetric) {
                ForEach(UsageMetric.allCases) { Text($0.label).tag($0) }
            }
            Toggle("Show percentage next to each icon", isOn: $settings.showPercentInMenuBar)
            Text(menuBarExplanation)
                .font(.system(size: 10)).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        } header: {
            Text("Menu bar")
        }
    }

    private var menuBarExplanation: String {
        let metric: String
        switch settings.menuBarMetric {
        case .weekly: metric = "your plan's weekly window (local 7-day usage when a provider has no weekly limit; Copilot's AI-credit plans use their monthly limit)"
        case .session: metric = "your plan's rolling 5-hour window (Copilot: its monthly limit)"
        }
        if settings.menuBarProviders.isEmpty {
            return "With none ticked, one bolt shows the average across the enabled providers of \(metric)."
        }
        return "Each ticked provider gets its own logo and colour, in the provider order above, using \(metric)."
    }

    // MARK: 3. Colour thresholds

    private var thresholdSection: some View {
        Section {
            thresholdSlider("Orange above", value: warnBinding)
            thresholdSlider("Red above", value: critBinding)
            HStack(spacing: 0) {
                ForEach(0..<50) { i in
                    Rectangle()
                        .fill(settings.usageColor(percent: Double(i) * 2))
                        .frame(height: 6)
                }
            }
            .clipShape(Capsule())
        } header: {
            Text("Colour thresholds")
        } footer: {
            Text("Red cannot be dragged below orange — it stops there.")
                .font(.system(size: 10)).foregroundStyle(.secondary)
        }
    }

    /// Both sliders share a range and step so they render identically, and the
    /// labels share a width so the two tracks line up.
    private func thresholdSlider(_ label: String, value: Binding<Double>) -> some View {
        HStack {
            Text(label).frame(width: 92, alignment: .leading)
            Slider(value: value, in: Self.thresholdRange, step: Self.thresholdStep)
            Text("\(Int(value.wrappedValue))%").monospacedDigit().frame(width: 40, alignment: .trailing)
        }
    }

    private static let thresholdRange: ClosedRange<Double> = 10...95
    private static let thresholdStep: Double = 5

    // Dragging either handle past the other stops at it, so red is never below
    // orange and the three colour bands stay in order.
    private var warnBinding: Binding<Double> {
        Binding(get: { settings.warnThreshold },
                set: { settings.warnThreshold = min($0, settings.critThreshold) })
    }

    private var critBinding: Binding<Double> {
        Binding(get: { settings.critThreshold },
                set: { settings.critThreshold = max($0, settings.warnThreshold) })
    }

    // MARK: 4. Appearance

    private var appearanceSection: some View {
        Section {
            Toggle("Opaque background", isOn: $settings.opaqueBackground)
            if !settings.opaqueBackground {
                HStack {
                    Text("Transparency")
                    Slider(value: $settings.transparency, in: 0.1...1.0)
                }
            }
        } header: {
            Text("Appearance")
        }
    }

    // MARK: 5. Providers

    private var providerSection: some View {
        Section {
            ForEach(ProviderKind.allCases) { kind in
                VStack(alignment: .leading, spacing: 4) {
                    Toggle(isOn: Binding(
                        get: { settings.enabledProviders.contains(kind) },
                        set: { on in
                            if on { settings.enabledProviders.insert(kind) }
                            else { settings.enabledProviders.remove(kind) }
                        })) {
                        HStack(spacing: 6) {
                            ProviderMarkView(kind: kind, size: 14)
                            Text(kind.displayName)
                        }
                    }
                    Text(statusLine(kind))
                        .font(.system(size: 10)).foregroundStyle(.secondary)
                        .padding(.leading, 2)
                    if kind == .claude { claudeOptions }
                    if kind == .codex { codexOptions }
                }
                .padding(.vertical, 2)
            }
        } header: {
            Text("Providers")
        } footer: {
            Text("trackai reads the logins the CLIs already store on this Mac. Log into one of them and it shows up here — nothing to paste.")
                .font(.system(size: 10)).foregroundStyle(.secondary)
        }
    }

    private func statusLine(_ kind: ProviderKind) -> String {
        guard let snap = state.snapshots[kind] else { return "checking…" }
        var bits = [snap.status.summary]
        if let label = snap.accountLabel { bits.append(label) }
        if let plan = snap.planName { bits.append(plan.capitalized) }
        return bits.joined(separator: " · ")
    }

    @ViewBuilder
    private var claudeOptions: some View {
        VStack(alignment: .leading, spacing: 4) {
            Toggle("Skip the Keychain password prompt", isOn: $settings.claudeSkipKeychainPrompt)
                .font(.system(size: 11))
                .onChange(of: settings.claudeSkipKeychainPrompt) { _ in state.refresh() }
            Text("Reads Claude Code's login through Apple's security tool. Claude Code saves the login with that tool, so macOS already trusts it and never asks for your password, even after a trackai update.")
                .font(.system(size: 9.5)).foregroundStyle(.tertiary)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.bottom, 4)
            Toggle("Keep the login fresh without opening Claude Code", isOn: $settings.claudeRenewLogin)
                .font(.system(size: 11))
                .onChange(of: settings.claudeRenewLogin) { _ in state.refresh(force: true) }
            Text("When Claude Code's login expires, trackai runs `claude -p /usage`. That local command renews the login the way opening Claude Code does, and sends nothing to Claude.")
                .font(.system(size: 9.5)).foregroundStyle(.tertiary)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.bottom, 4)
            ForEach(settings.claudeExtraConfigDirs, id: \.self) { dir in
                HStack {
                    Text(dir).font(.system(size: 10, design: .monospaced)).lineLimit(1)
                    Spacer()
                    Button(action: {
                        settings.claudeExtraConfigDirs.removeAll { $0 == dir }
                        state.refresh()
                    }) { Image(systemName: "minus.circle") }
                    .buttonStyle(.plain)
                }
            }
            HStack {
                TextField("~/.claude-work", text: $newClaudeDir)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 11))
                Button("Add") {
                    let trimmed = newClaudeDir.trimmingCharacters(in: .whitespaces)
                    guard !trimmed.isEmpty else { return }
                    settings.claudeExtraConfigDirs.append(trimmed)
                    newClaudeDir = ""
                    state.refresh()
                }
            }
            Text("Extra CLAUDE_CONFIG_DIR paths to fold into Claude Code's totals.")
                .font(.system(size: 9.5)).foregroundStyle(.tertiary)
        }
        .padding(.leading, 20)
    }

    @ViewBuilder
    private var codexOptions: some View {
        VStack(alignment: .leading, spacing: 4) {
            Toggle("Live limits without running Codex", isOn: $settings.codexLiveLimits)
                .font(.system(size: 11))
                .onChange(of: settings.codexLiveLimits) { _ in state.refresh(force: true) }
            Text("Asks `codex app-server` for your current limits every few minutes. Codex uses its own login and sends nothing to the model. Off: limits update only when you use Codex.")
                .font(.system(size: 9.5)).foregroundStyle(.tertiary)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.bottom, 4)
            HStack {
                TextField("~/.codex (default)", text: $settings.codexHome)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 11))
                Button("Rescan") { state.refresh(force: true) }
            }
            Text("Override CODEX_HOME if your Codex data lives elsewhere.")
                .font(.system(size: 9.5)).foregroundStyle(.tertiary)
        }
        .padding(.leading, 20)
    }

    // MARK: 6. General

    private var generalSection: some View {
        Section {
            Toggle("Launch at login", isOn: $settings.launchAtLogin)
            HStack {
                Text("Refresh every")
                Picker("", selection: $settings.refreshInterval) {
                    Text("30s").tag(30.0)
                    Text("1m").tag(60.0)
                    Text("2m").tag(120.0)
                    Text("5m").tag(300.0)
                }
                .pickerStyle(.segmented)
                .onChange(of: settings.refreshInterval) { _ in state.rescheduleTimer() }
            }
            HStack {
                Button("Refresh now") { state.refresh(force: true) }
                Spacer()
                Button("Quit trackai") { NSApp.terminate(nil) }
            }
        } header: {
            Text("General")
        } footer: {
            Text("trackai \(AppInfo.version) · MIT · © 2026 Cha Seungjoon")
                .font(.system(size: 10)).foregroundStyle(.tertiary)
        }
    }
}

/// Live-swapping drop target: dragging one logo across another reorders them
/// immediately rather than waiting for the drop.
struct ProviderDropDelegate: DropDelegate {
    let target: ProviderKind
    @Binding var dragging: ProviderKind?
    @Binding var order: [ProviderKind]

    func dropEntered(info: DropInfo) {
        guard let dragging, dragging != target,
              let from = order.firstIndex(of: dragging),
              let to = order.firstIndex(of: target) else { return }
        order.move(fromOffsets: IndexSet(integer: from), toOffset: to > from ? to + 1 : to)
    }

    func dropUpdated(info: DropInfo) -> DropProposal? {
        DropProposal(operation: .move)
    }

    func performDrop(info: DropInfo) -> Bool {
        dragging = nil
        return true
    }
}

enum AppInfo {
    static var version: String {
        (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? "0.1.0"
    }
}
