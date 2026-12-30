<p align="center">
  <img src="web/public/sova.jpg" alt="" width="88" height="88">
</p>

<h1 align="center">Sova</h1>
<p align="center"><strong>Search your Telegram chats on your own computer or server.</strong></p>
<p align="center">
  <strong>English</strong> · <a href="README.ru.md">Русский</a>
</p>
<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#try-the-demo">Demo</a> ·
  <a href="docs/self-hosted.en.md">Guide</a> ·
  <a href="SECURITY.md">Privacy</a> ·
  <a href="CHANGELOG.md">Releases</a>
</p>

Find a link someone shared months ago, read the replies and jump back to the original message in Telegram. You choose which chats to save on your machine.

**AI is off by default.** Search works without a model, a bot or a Sova Cloud account. Each installation is for one person. The app is currently in Russian.

## Quick start

Start Docker Desktop on macOS or Windows, or use Docker Engine with Compose on Linux. On Windows, use Linux containers. [System requirements](docs/self-hosted.en.md)

**macOS and Linux**

```sh
curl -fsSL https://sova.am/install | sh
```

**Windows PowerShell**

```powershell
Invoke-RestMethod https://sova.am/install.ps1 | Invoke-Expression
```

Review the [shell](install.sh) or [PowerShell](install.ps1) script before running it, or use [Docker Compose](docs/self-hosted.en.md#docker-compose) directly.

The installer opens a local setup page. Enter your [Telegram API ID and hash](https://my.telegram.org/apps), scan the QR code with Telegram on your phone and choose which chats to import.

[`ghcr.io/stixhub/sova`](https://github.com/StixHub/sova/pkgs/container/sova) · [Remote server setup](docs/self-hosted.en.md#remote-linux-server) · [Build from source](docs/self-hosted.en.md#build-from-source) · [Backups and updates](docs/self-hosted.en.md#backups-and-updates)

<p align="center">
  <img src="docs/screens/home.png" alt="Five synthetic chats and search status" width="31%">
  <img src="docs/screens/answer.png" alt="A follow-up question with a link to the original message" width="31%">
  <img src="docs/screens/history.png" alt="A scheduled digest with numbered sources" width="31%">
</p>

## What you can do

- **Search across chats.** Group related conversations in folders and look up a phrase in one project or your whole selected archive.
- **Ask a follow-up.** Connect your model and enable questions. Check each answer against the linked messages.
- **Schedule digests.** Pick the chats and time. Digests run with the browser closed while the host stays on. Your personal bot can deliver a copy in Telegram.
- **Keep an encrypted backup.** Save a separate recovery key and restore to a fresh installation with account verification.

## Try the demo

Try Sova with sample chats, no sign-in required. Run this from the repository root.

```sh
docker compose -f compose.demo.yaml up
```

[Open the demo](http://127.0.0.1:8765/). Press **Ctrl+C** in the terminal to stop it.

## Data and access

Sova is an independent client using the Telegram API. Linking creates a Telegram session and lists your dialogs. Only chats you select are imported. Protect your Docker host and sign-in file. Keep both local ports on loopback. Before enabling AI, review the data your chosen provider will receive, your permissions to share it and the [Telegram content terms](https://telegram.org/tos/content-licensing).

[Contributing](CONTRIBUTING.md) · [Architecture](docs/architecture.md) · [Report a security issue](SECURITY.md) · [Verify the image](docs/verification.md)

Sova is licensed under the [GNU Affero General Public License, version 3 only](LICENSE) (`AGPL-3.0-only`), without warranty. [Third-party notices](THIRD_PARTY_NOTICES.txt).
