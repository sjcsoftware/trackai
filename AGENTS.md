# trackai

Claude Code + Codex usage monitor for the macOS menu bar and Linux system tray
(Linux also tracks GitHub Copilot CLI; macOS support for it comes later).
Swift/SwiftUI on macOS 13+ (universal); Python/GTK 3 on Linux (Ubuntu 22.04+).
MIT, © 2026 Cha Seungjoon.

## Layout

```
Package.swift                 SwiftPM executable, one target
Sources/trackai/
  main.swift                  CLI modes (--setup/--stats/--render/--version) then NSApp
  AppDelegate.swift           status item, borderless NSPanel, settings window
  AppState.swift              refresh loop, snapshots keyed by ProviderKind, menu bar maths
  Settings.swift              UserDefaults-backed prefs + onMain() helper
  StatusIcon.swift            menu bar bolt meter / provider glyph
  ProviderMark.swift          official provider marks as SVG outlines (no image assets)
  Formatting.swift            token/USD/relative-time strings, ISO date parsing
  Providers/
    Provider.swift            UsageEntry, TokenTotals, LocalStats, LimitInfo,
                              ProviderSnapshot, UsageProvider, ProviderRegistry
    ClaudeProvider.swift      local scan + Anthropic OAuth usage endpoint
    CodexProvider.swift       local scan only (limits come from the rollout log)
  Claude/                     credentials, usage API, transcript scanner, pricing
  Codex/                      credentials (JWT claims), session scanner, pricing
  Views/                      Components, ProviderBoxes, PanelView, SettingsView
linux/src/trackai/           GTK app, provider registry, scanners, settings
linux/src/trackai/copilot.py  Copilot login/token lookup, quota fetch, session-log scanner
linux/src/trackai/codex.py    Codex login, rollout-log scanner, `codex app-server` limits client
linux/src/trackai/claude_renewal.py  has Claude Code renew its own expired login
linux/src/trackai/cli_tool.py finds and runs the agents' CLIs (bare PATH, process groups)
linux/src/trackai/provider_mark.py  same outlines drawn with cairo
linux/src/trackai/sni.py      StatusNotifierItem served over Gio D-Bus (no libappindicator)
linux/src/trackai/popup.py    override-redirect panel + seat grab; x11.py finds the bar rect
linux/src/trackai/style.py    palette/CSS from the GTK theme accent
linux/bin/trackai             Linux CLI (separate from signed Mac bundle)
linux/scripts/build.sh        tests + reproducible Linux source archive
linux/scripts/smoke-ui.py     GTK checks and screenshots using synthetic data
linux/tests/                 headless accounting/cache/installer tests
bin/trackai                   macOS CLI (setup/start/stop/stats/update/uninstall)
install.sh                    curl | bash installer; also works from a checkout
scripts/build.sh              universal build → dist/TrackAI.app + .zip + ./trackai
scripts/gen-icon.swift        renders the .iconset
dist/TrackAI.zip              macOS payload
dist/trackai-linux.tar.gz     Linux payload; installer selects by uname
```

## Invariants

1. **No pasted tokens, ever.** Every provider is read from the state the CLIs
   already keep on disk (and the Keychain for Claude). If a change would make a
   user copy a credential, it is the wrong change. Nor does trackai refresh,
   rotate or write a CLI's credentials: when a login needs renewing, the CLI
   itself does it (invariants 3 and 16).
2. **The app bundle embeds `bin/trackai` as `Contents/Resources/trackai-cli`,**
   and the installer takes the CLI from there when not running from a checkout.
   Any edit to `bin/trackai` therefore requires rebuilding `dist/TrackAI.zip`
   on macOS. The Linux launcher is `linux/bin/trackai`; rebuild its source
   archive with `linux/scripts/build.sh` after Linux or packaged-doc changes.
3. **trackai never calls OpenAI for Codex.** The live limits come from the
   Codex CLI itself: `codex.read_rate_limits` (Linux) starts `codex app-server`,
   sends `initialize` and `account/rateLimits/read` over its stdio JSON-RPC,
   and stops it. Codex reads, and when stale renews, its own login; no thread is
   started, so nothing reaches the rollout logs. It is paced by
   `LimitCache(prefix="codex-live")` keyed by account (a failed read also waits
   five minutes, as each read starts a process), and runs only for a ChatGPT
   login with `codexLiveLimits` on and never with `--offline`. The
   `rate_limits` block in `~/.codex/sessions/**/*.jsonl` stays the fallback;
   the newer of the two wins. Limits older than six hours carry a note; they
   must never be silently presented as live. Linux stops a CLI by signalling
   its whole process group: the npm `codex` wrapper leaves its native child
   behind otherwise.
4. **Claude's usage endpoint is rate-limited hard.** Keep the 5-minute freshness
   floor, the 1-minute manual-refresh floor, the persisted cache and the
   exponential 429 back-off in `ClaudeProvider` (Linux: `LimitCache`, which
   Copilot and Codex's app-server reads share).
5. **Provider scans run off-main.** Read `Settings.shared` through `onMain {}`
   from a provider, never directly. Linux captures `Settings.snapshot()` on the
   GTK thread, scans on a worker, and publishes via `GLib.idle_add`.
6. **Adding a provider** should only mean: a `UsageProvider` conformance, a
   `ProviderKind` case, a `ProviderMark` glyph, and a `ProviderRegistry` entry.
   Nothing in the views or settings should need a per-provider branch beyond
   copy. Keep it that way. On Linux, snapshots describe themselves instead
   (`primary_limit`/`primary_name`, `has_weekly`, `cost_is_estimate`,
   `command`, `LimitInfo.detail`), and `Settings.load()` appends kinds missing
   from a stored `providerOrder`.
7. **The Mac app is ad-hoc signed, so a direct Keychain read re-prompts after
   every build.** Claude Code writes `Claude Code-credentials` with
   `/usr/bin/security add-generic-password -U`, which keeps `security` on the
   item's ACL and in its `apple-tool:` partition. "Skip the Keychain password
   prompt" (`claudeSkipKeychainPrompt`, on by default) reads through that tool
   and never shows a dialog. With it off, `ClaudeAuth` first probes with
   `SecKeychainSetUserInteractionAllowed(false)` (the file keychain ignores
   `kSecUseAuthenticationUI`) and floats `KeychainPromptHint` only while the
   real dialog is up. Linux reads files or Secret Service and has no equivalent.

## Data formats relied on

Claude Code transcripts (`~/.claude/projects/**/*.jsonl`): assistant records with
`message.model`, `message.usage.{input_tokens,output_tokens,cache_creation_input_tokens,cache_read_input_tokens}`,
top-level `timestamp` and `requestId`. Deduped by `message.id:requestId`.

Claude's usage endpoint (`/api/oauth/usage`): `limits[]` entries carry `kind`,
`group` (`session`/`weekly`), `percent`, `resets_at`, `is_active` and `scope`.
A plan-wide limit has `scope: null`; a model-scoped one (Max plans:
`kind: "weekly_scoped"`, `scope.model.display_name: "Fable"`, `scope_key:
"fable"`) shares its group but is never read as the plan's own window
(`ApiUsage.limit` skips it). It gets its own row, named "Fable (weekly)" (or
"Fable (5h)" for a session-group one), title faded, after the plan-wide rows.
As of December 2026 Fable has only the weekly scoped limit, no 5-hour one.

The Claude plan: `.credentials.json`'s `subscriptionType`/`rateLimitTier` are
recorded at sign-in (`subscriptionTypeSource: "sign_in"`) and are not updated
on an upgrade. `oauthAccount` in `~/.claude.json` (`<dir>/.claude.json` for an
extra config dir), which Claude Code refreshes, gives `organizationType`
(`claude_max`) and `organizationRateLimitTier` (`default_claude_max_5x`); it wins
when its `accountUuid` matches the credentials', and the badge reads "Max 5x".

Codex rollout logs (`~/.codex/sessions/**/*.jsonl`), two generations:

- Newer: one `token_usage_record` per response, `payload.usage` is that
  response's delta, `payload.response_id` is the dedup key.
- Older: only `event_msg`/`token_count`, where `payload.info.last_token_usage`
  is the delta (`info` is null on the first event of a session).

A file with any `token_usage_record` ignores its `token_count` usage so nothing
is counted twice. `turn_context.model` / `session_meta.model` names the model for
subsequent records. `payload.rate_limits.{primary,secondary}` carry
`used_percent`, `window_minutes` and `resets_at` (epoch seconds); the newest such
block across all sessions wins. Codex's `input_tokens` includes
`cached_input_tokens`, and `output_tokens` includes `reasoning_output_tokens`.

`codex app-server` (newline-delimited JSON-RPC on stdio): `initialize` with
`clientInfo`, then the `initialized` notification and `account/rateLimits/read`.
Its result's `rateLimits.{primary,secondary}` carry `usedPercent`,
`windowDurationMins` and `resetsAt` (epoch seconds), beside `planType` and
`credits.{hasCredits,balance}`. Messages with a `method` are notifications or
server requests and are ignored.

`claude -p /usage --output-format json` prints one `type: "result"` object with
`local_command: "usage"`, `num_turns: 0` and `total_cost_usd: 0`; its `result`
text is not parsed.

Copilot CLI session logs (`$COPILOT_HOME/session-state/<id>/events.jsonl`):
one `session.usage_record` per model call with `data.usage.{model,
inputTokens, outputTokens, cacheReadTokens, cacheWriteTokens, accounting.usageId,
copilotUsage.{totalNanoAiu, tokenDetails[]}}`. `inputTokens` includes cache
reads and writes; `tokenDetails` (`input`/`cache_read`/`cache_write`/`output`)
is preferred. Cost is `totalNanoAiu / 1e9` AI credits at $0.01 each (`cost` is a
premium-request multiplier, not USD). Deduped by `usageId`. `session.shutdown`
aggregates are ignored. The quota response's `quota_snapshots` entries carry
`percent_remaining`, `entitlement`, `credits_used` and `unlimited`; unlimited
ones are skipped and `token_based_billing` names the premium one "AI credits".

## Antigravity

Deliberately not supported. The Antigravity CLI's OAuth token is readable
(Keychain service `gemini`, account `antigravity`), but there is no usable quota
source behind it: `cloudcode-pa.googleapis.com/v1internal:retrieveUserQuotaSummary`
answers `403 SUBSCRIPTION_REQUIRED` for consumer logins, and
`aicode.googleapis.com/v1beta/{parent}:fetchQuotaStatus` (the RPC the CLI actually
uses, `google.cloud.businessaicode.v1main.PredictionService/FetchQuotaStatus`)
is not routed for public HTTP/JSON. Local token counts live in protobuf blobs in
`~/.gemini/antigravity-cli/conversations/*.db` with no documented schema. Revisit
only if Google exposes a quota endpoint that a consumer token can actually call.

## Verification done

- Both providers read correctly on a real machine: Claude Pro (session/weekly
  limits from the API, 195M tokens across Opus 5 + Sonnet 5) and Codex Plus
  (5h/weekly from the rollout log, both rollout-log generations parsed).
- `--render` output checked for the overview page, the detailed page and the
  settings window.
- Universal binary builds for arm64 + x86_64; the app bundle launches and holds
  a status item.
- Provider marks are the official Claude and Codex SVGs (and, on Linux so far,
  Primer Octicons' `copilot-24`), normalised to absolute M/L/C/Z commands on a
  24x24 viewBox. Keep the Swift and Python copies identical; the Swift side
  still needs the Copilot outline when Copilot comes to macOS.
- Command Line Tools whose default SDK is macOS 27 lack the SwiftUI `@State`
  macro plugin, so the build fails. Build against the 26.x SDK:
  `SDKROOT=/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk ./scripts/build.sh <version>`.

## Branches and releases

11. **Linux ships from `linux-gtk`, macOS from `main`,** until `linux-gtk` is
    merged. `install.sh` sets `MACOS_REF`, `LINUX_REF` and `THIS_REF` (the
    branch that copy is committed on, so it is the one line that differs
    between the branches). Without `TRACKAI_REF`, an installer on the wrong
    branch for this OS downloads the right branch's `install.sh` and runs it
    with `TRACKAI_REF` set, so the install steps always match the payload.
    Both CLIs' `update` fetch `main/install.sh`, so plain `trackai update`
    lands on the right branch everywhere. When merging, set `LINUX_REF="main"`
    and keep `THIS_REF` per branch. Linux releases are tagged on `linux-gtk`
    and ship only `trackai-linux.tar.gz`; release notes say plain
    `trackai update`.

## Linux tray

8. **Linux serves its own StatusNotifierItem.** libappindicator marks items
   menu-only, so hosts open a menu on click; ours sets `ItemIsMenu=false` and
   handles `Activate(x, y)` by opening the panel there. There is no hover:
   `Title` and `ToolTip` stay empty (hosts render them as tooltips, and they
   could not keep up with live numbers). Re-register whenever
   `org.kde.StatusNotifierWatcher` reappears (bars restart). With no watcher
   on X11, fall back to `Gtk.StatusIcon` (XEmbed), also without a tooltip.
   "Show percentage" is drawn into the icon, never sent as `XAyatanaLabel`
   (eww, KDE, waybar and XEmbed show no label). `percentPlacement` "under"
   (default) keeps it square, glyph on top and number below, which fits any
   host. "beside" sends one wide pixmap per height (full-size glyph + "64%",
   digits in equal slots so only the digit count changes the width); it needs a
   host that scales pixmaps by height, which stock eww 0.6 does not (it
   squares every pixmap). XEmbed always uses "under".
   **What the tray shows is `iconProviders`** ("Show in tray"): one glyph per
   checked provider, each coloured by its own reading, left to right in
   `providerOrder`, composed into one pixmap per height with a gap between
   (`status_icon.strip_pixmaps`); with "Show percentage" each glyph carries its
   own number, beside or under it. More than one checked is a wide pixmap, so
   it needs the same height-scaling host as "beside". None checked shows the
   bolt for the average of every enabled provider (the default). XEmbed holds
   one square icon: the provider's mark with one checked, else the bolt for
   the average of the checked ones. A pre-0.4.6 `iconMode` is migrated once
   on load ("single" → that provider alone, "average"/"highest" → the bolt),
   and providers added later are not put in the tray unasked.
9. **The panel is an override-redirect popup on X11** with a pointer+keyboard
   seat grab: only Escape or an outside click closes it. Placement uses the
   rect of the top-level window under the click (the bar), because i3 and many
   bars set no `_NET_WORKAREA`/struts. Wayland keeps an undecorated top-level.
   Never style per desktop: colours come from the GTK theme accent.
10. **No provider has a daily limit.** Claude Code's plans have only the
    5-hour session and weekly windows, Codex 5h and weekly, Copilot a monthly
    allowance. There is no Daily row in the panel (never synthesise one from
    local history) and no "daily" icon metric; a stored `colorMetric` of
    `"daily"` falls back to the session (primary) limit. Today's token count
    stays a plain local stat on the detailed page.
12. **Copilot (Linux only for now) has only a monthly allowance.** Its
    snapshots set `primary_limit = "monthly"`, so the overview leads with it
    and the "session" icon metric reads it.
    Token-based (AI credit) plans (`token_based_billing`, kept as
    `ApiUsage.token_based`) also set `has_weekly = False`: no local Weekly row,
    and "weekly" reads the monthly limit. Premium-request plans, or an unknown
    plan, keep the local Weekly row. `COPILOT_CACHE_PREFIX` is versioned so old
    cache entries without that field are not trusted after an update. The quota comes from
    `GET {api}/copilot_internal/user` with the token Copilot CLI already stores
    (never pasted, never written), through `LimitCache(prefix="copilot")` with
    Claude's floors and back-off. Copilot's own
    `~/.cache/copilot/copilot-user-cache.json` is only a labelled fallback
    ("Limits as of Copilot's last start"), never presented as live.
16. **Claude Code renews its own login; trackai never does.** The access token
    lasts about eight hours and only Claude Code refreshes it, under its own
    lock and rotating the refresh token, so trackai must never call the token
    endpoint or write `.credentials.json`/the keyring. On Linux, when the
    stored token has expired, a refresh token is present (and
    `refreshTokenExpiresAt` has not passed), `claudeRenewLogin` is on, the run
    is not `--offline` and `LimitCache.is_due`, `ClaudeLoginRenewal` runs
    `claude -p /usage --output-format json --no-session-persistence
    --strict-mcp-config --settings
    '{"disableAllHooks":true,"autoMemoryEnabled":false}' --model
    trackai-no-model` with `DISABLE_AUTOUPDATER=1` from an empty temp
    directory, then re-reads the login. Extra accounts get `CLAUDE_CONFIG_DIR`;
    the default one never does (that would move its `.claude.json`). At most
    every 15 minutes per account (every minute when forced), recorded in
    `claude-renewal.json` under a lock so the tray and `trackai stats` never
    both run it. `/usage` is a local command: no model call, transcript,
    hooks, MCP servers or memory folder. In `-p` mode an unknown slash command
    does go to the model, so the nonexistent model makes Claude Code refuse
    any such request before it is billed. If a version's JSON result is
    anything but `local_command: "usage"` with explicit zero `num_turns` and
    `total_cost_usd`, that version is stored as `unsupportedVersion` and never
    run again. Child output is kept in memory (it can be a credential:
    `gh auth token`), and a CLI that outlives its timeout gets SIGTERM, then
    SIGKILL.

## Linux verification

- Run `python3 -m unittest discover -s linux/tests -v` (standard library only).
- Tray end-to-end: Xephyr (parented to an unmapped window) on a private
  `dbus-run-session` with a stub watcher; check registration, `ItemIsMenu`,
  placement under a 46px top bar, Escape / outside-click dismissal, page
  switching, and re-registration after the watcher restarts.
- Run `/usr/bin/python3 linux/scripts/smoke-ui.py /tmp/trackai-preview` with a
  display, or prefix with `xvfb-run -a` in CI. It uses synthetic data only.
- `linux/scripts/build.sh` runs tests and regenerates the committed payload.
- The installer must select the OS automatically through the same `main` URL
  (see invariant 11). `TRACKAI_REF` is an optional developer override; never
  mix it with latest-release fallback downloads from another ref.
- Ubuntu 24.04 local Claude/Codex/Copilot accounting and GTK windows have been
  verified (Copilot Business: monthly AI credits live from GitHub, and
  `tokenDetails` matching `inputTokens - cacheRead - cacheWrite` on every record).
  Linux never changes CLI credentials. Its Claude cache uses a cross-process
  lock and persists freshness/back-off, including requests from `stats`.
- Live limits without opening the CLIs on Ubuntu 24.04 (Claude Code 2.1.337,
  Codex 0.173.0): with the stored Claude login forced expired, `trackai stats`
  had Claude Code renew it (new token valid for 8 hours, written by Claude
  Code; result `local_command: "usage"`, 0 turns, $0; no project folder), then
  read the usage endpoint, all in about 4 s with Codex and Copilot. `codex
  app-server` answered `account/rateLimits/read` in about 0.6 s; error,
  exiting and SIGTERM-ignoring fake `codex` binaries fail cleanly and leave no
  process behind (`linux/tests/test_providers.py`).
