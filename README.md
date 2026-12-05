<p align="center">
  <img src="screenshots/icon.png" width="128" height="128" alt="trackai icon">
</p>

<h1 align="center">trackai</h1>

<p align="center">
  <img alt="macOS 13+" src="https://img.shields.io/badge/macOS-13%2B-black?logo=apple">
  <img alt="Linux" src="https://img.shields.io/badge/Linux-Ubuntu%2022.04%2B-E95420?logo=ubuntu&logoColor=white">
  <img alt="Claude Code" src="https://img.shields.io/badge/Claude%20Code-supported-D97757">
  <img alt="Codex" src="https://img.shields.io/badge/Codex-supported-black">
  <img alt="GitHub Copilot" src="https://img.shields.io/badge/Copilot-Linux-black?logo=githubcopilot">
  <img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue">
</p>

<p align="center">
  <b>Claude Code, Codex and Copilot usage in your menu bar.</b><br>
  See how much of your session and weekly limits you have left, on macOS or Linux. Nothing to paste, no account to create.
</p>

<p align="center">
  <img src="screenshots/linux-overview.png" alt="trackai overview: session, monthly and weekly usage for Claude Code, Codex and Copilot" width="340">
  <img src="screenshots/linux-detailed.png" alt="trackai detailed page: plan limits, token usage and model breakdown" width="340">
</p>

## Table of contents

- [Features](#features)
- [Requirements](#requirements)
- [Install](#install)
- [Set up](#set-up)
- [Use](#use)
- [Commands](#commands)
- [Troubleshooting](#troubleshooting)
- [Privacy](#privacy)
- [License](#license)

> Building from source or contributing? See [CONTRIBUTING.md](CONTRIBUTING.md).

## Features

- **All your tools in one panel.** Claude Code, Codex and GitHub Copilot CLI side by side, with each plan's 5-hour, weekly or monthly limits and when they reset. (Copilot is Linux-only for now.)
- **Read it at a glance.** The menu bar icon fills up and turns green, orange, then red as you use your limits. Follow a single provider and it shows that provider's logo instead.
- **Overview or detail.** **Overview** shows your limits. **Detailed** adds token counts, estimated cost, and a per-model breakdown.
- **Nothing to set up.** trackai reads the logins Claude Code, Codex and Copilot already keep on your computer.
- **Current without opening anything.** Your limits stay up to date even if you haven't run `claude` or `codex` for days: trackai asks Codex for its live limits and lets Claude Code renew its own login when it expires.
- **Fits your desktop.** On Linux it follows your theme's colours and opens right under the tray icon, including in tiling window managers like i3.

<p align="center">
  <img src="screenshots/settings.png" alt="Settings: provider order, what the icon follows, colour thresholds" width="460"><br>
  <sub>Choose what the icon follows and when it turns orange or red.</sub>
</p>

## Requirements

- **macOS 13** or later (Apple Silicon or Intel), or **Linux** with a system tray (Ubuntu 22.04 or later; tested on 24.04)
- **Claude Code**, **Codex** and/or **GitHub Copilot CLI** (Linux only for now), logged in on this computer

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/sjcsoftware/trackai/main/install.sh | bash
```

The same command works on macOS and Linux. On Linux it may ask for your password to install a few system packages.

To update later:

```sh
trackai update
```

## Set up

1. If you haven't yet, run `claude`, `codex` and/or `copilot` in a terminal and log in.
2. Run `trackai setup`. It finds your logins and starts the app.
3. Click the trackai icon in your menu bar or system tray.

> **GNOME:** Ubuntu shows tray icons out of the box. On other GNOME desktops, install `gnome-shell-extension-appindicator`, then log out and back in.

## Use

| Do this | To |
| --- | --- |
| Click the icon | Open the panel |
| Click **Overview** / **Detailed** | Switch between limits and the full breakdown |
| Click ⟳ | Refresh now |
| Click ⚙ | Open Settings |
| Click anywhere else (or press <kbd>Esc</kbd> on Linux) | Close the panel |

In **Settings** you can:

- turn Claude Code, Codex or Copilot on and off, and change their order
- choose what the icon follows: the session (Copilot: monthly) or weekly limit of one provider (Copilot's AI-credit plans have no weekly limit, so they use the monthly one), or the average or highest across them
- on Linux, choose which providers the tray shows: each gets its own logo and colour (and percentage, if you turn it on), side by side in the provider order; with none chosen, one bolt shows the average
- set when the icon turns orange and red (50% and 80% by default)
- adjust the panel's transparency, the refresh interval, and launch at login
- add a second Claude account by pointing trackai at its config folder
- turn off renewing Claude Code's login or reading Codex's live limits (both on by default)

## Commands

| Command | Does |
| --- | --- |
| `trackai setup` | Find your logins and start the app |
| `trackai start` / `stop` / `restart` | Control the app |
| `trackai status` | Check whether it is running |
| `trackai update` | Install the latest version and restart |
| `trackai stats` | Print your usage as JSON (works over SSH) |
| `trackai logs` | Show recent log output |
| `trackai uninstall` | Remove trackai and keep your settings |

## Troubleshooting

- **No icon on GNOME.** Install `gnome-shell-extension-appindicator`, then log out and back in.
- **`trackai: command not found`.** Add `~/.local/bin` to your `PATH`, or use the full path the installer printed.
- **Claude shows "login expired".** Run `claude` in a terminal and log in again. trackai renews Claude Code's login by itself, so you only see this when Claude Code would ask you to log in too.
- **Codex limits look old.** With **Live Codex limits** off, they update the next time you use Codex. The panel shows when they were last seen.
- **Copilot says "Can't read Copilot's saved login".** Run `copilot login` again. trackai reads the token Copilot keeps in your keyring (or `COPILOT_GITHUB_TOKEN`); if the keyring is locked it shows the limits Copilot cached when it last started.
- **Anything else.** Run `trackai logs` and [open an issue](https://github.com/sjcsoftware/trackai/issues).

## Privacy

- trackai reads Claude Code's, Codex's and Copilot's files on your computer and never uploads them.
- Its only network requests are Claude's and Copilot's read-only usage checks (to Anthropic and GitHub), each at most every five minutes. Codex makes none.
- Claude and Codex costs are estimates at API prices; subscriptions are not billed per token. Copilot costs are the AI credits Copilot logs for each request ($0.01 each).

## License

MIT © 2026 Cha Seungjoon. See [LICENSE](LICENSE).
