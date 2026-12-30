# Run Sova with Docker

Each installation is for one Telegram account. The app interface is currently in Russian.

| Host | Requirements |
| --- | --- |
| Windows 10 or 11 | Docker Desktop in Linux container mode. Run PowerShell as your regular user. |
| macOS | Docker Desktop on Apple Silicon or Intel. Use Terminal. |
| Linux | A local Docker Engine 28+ with the Compose plugin 2.24+. Run as an unprivileged user with Docker access. |

Check the [Docker Desktop requirements for Windows](https://docs.docker.com/desktop/setup/install/windows-install/). Typically the backend uses WSL 2. The installer does not require opening a WSL terminal or installing Python, Git or Node. Windows-native containers, 32-bit CPUs and remote Docker contexts are outside this configuration.

## Quick start

**macOS and Linux**

```sh
curl -fsSL https://sova.am/install | sh
```

**Windows PowerShell**

```powershell
Invoke-RestMethod https://sova.am/install.ps1 | Invoke-Expression
```

These commands execute code from the project. Read [install.sh](../install.sh) or [install.ps1](../install.ps1) first. Use the Compose instructions below if you prefer to avoid executing a downloaded script.

The installer pulls `ghcr.io/stixhub/sova:0.1.0`. Docker chooses the ARM64 or x86-64 variant. One image starts several services so that the Telegram reader, model and bot have separate access. Your data lives in Docker-managed Linux volumes. Settings for the local launcher and a short-lived sign-in file live in `.sova-docker` under your home directory. Keep this folder private.

The browser opens automatically on a desktop. To refresh the private invitation, use the installed launcher.

```sh
~/.sova-docker/sova open
```

```powershell
& "$HOME\.sova-docker\sova.ps1" open
```

If local PowerShell scripts are restricted, use plain Docker Compose. No change to your security policy is required.

## Docker Compose

From the repository root, use the same commands in a terminal on all three platforms. Choose a private working directory. Do not mix the manual Compose setup and the installer in the same project.

```sh
docker compose up -d --wait
docker compose cp setup:/launch/Sova.html ./Sova.html
```

Open `Sova.html` in your browser and delete the copy after use. Repeat the second command for a new sign-in. `docker compose stop` stops the services. `docker compose up -d --wait` starts them again. `docker compose down` preserves the named volumes. Adding `-v` may delete your data.

## Build from source

Build the image from the repository root with internet access for the dependencies.

```sh
docker build -t sova:local .
```

Use this image with the launcher on macOS and Linux

```sh
sh install.sh --local sova:local
```

Or use it from PowerShell

```powershell
.\install.ps1 -LocalImage sova:local
```

To use manual Compose instead, set `export SOVA_IMAGE=sova:local` in a POSIX shell or `$env:SOVA_IMAGE = "sova:local"` in PowerShell before starting Compose.

## Ports and multiple installations

The two listeners bind to `127.0.0.1` on ports 8777 and 8778. Set `SOVA_SETUP_PORT` and `SOVA_WEB_PORT` to two free high ports before the first run to change them. Use a unique `SOVA_INSTANCE` such as `sova-test` for each additional installation. For example, with a locally built image

```sh
SOVA_INSTANCE=sova-test SOVA_SETUP_PORT=18777 SOVA_WEB_PORT=18778 sh install.sh --local sova:local
```

```powershell
$env:SOVA_INSTANCE = "sova-test"
$env:SOVA_SETUP_PORT = "18777"
$env:SOVA_WEB_PORT = "18778"
.\install.ps1 -LocalImage sova:local
```

The installer saves the ports under `~/.sova-test-docker` in this example. Use the same `SOVA_INSTANCE` for subsequent actions. Each installation needs a distinct project and port pair. Do not share a project between operating-system users.

## Connect Telegram

Enter your application's **API ID** and **API hash** from [my.telegram.org/apps](https://my.telegram.org/apps) on the local setup page. Use Telegram's device settings on your phone to scan the QR code on your own screen. If Telegram requires your two-step verification password, enter it on the local setup page. Never send codes or passwords in chat. Check the profile before confirming the account.

Linking creates a Telegram session on the host and loads your chat list. Choose which chats to import and how far back to go. Some service and protected chats may be unavailable. Search works as soon as the first messages arrive. Keep the computer on to receive new messages and run scheduled tasks.

## Optional model and bot

You can skip either integration during setup and add it later in settings.

**AI starts off.** Choose an OpenAI-compatible Chat Completions server with JSON responses. Enter its URL ending in `/v1`, model name and key if required. Remote providers require HTTPS. A typical address for a local model accessible from Docker is `http://host.docker.internal:11434/v1`. Sova does not download the model. The setup check sends a synthetic phrase and may incur a charge.

- **Questions** send your prompt and relevant excerpts to the model you choose.
- **Digests** summarize selected chats on a schedule. Previewing a digest can also make a model request.
- **Background processing** can cover new messages only or the entire selected history. You can also leave it off. Check your rights to process the content, the [Telegram content terms](https://telegram.org/tos/content-licensing) and your provider's retention policy.
- **Daily request limit** applies to all model calls, including background work. A single answer can require several calls.

To get messages in Telegram, create a dedicated personal bot via [BotFather](https://t.me/BotFather). Enter its token in the setup page and send `/start` to your new bot. Ordinary bot messages require no public web server. The browser and bot maintain separate question histories. Delivery to Telegram creates another copy.

## Remote Linux server

Run the installer on the server over SSH. To suppress browser launch, set `export SOVA_NO_OPEN=1`. Keep both HTTP ports on loopback. On your computer open a tunnel and keep it open.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8777:127.0.0.1:8777 -L 127.0.0.1:8778:127.0.0.1:8778 user@server
```

In a second local terminal get a fresh launch file and open it. Substitute your SSH destination, paths and ports. Tunnel port numbers must agree on both ends.

```sh
ssh user@server '~/.sova-docker/sova open'
scp user@server:.sova-docker/Sova.html ./Sova.html
```

The file grants a single invitation that expires within five minutes. Delete that copy after use. Never forward the setup or archive port publicly.

## Backups and updates

Use the installed command for your platform. After Telegram is connected, `backup` exports an encrypted copy and prints the path to its separate key.

```sh
~/.sova-docker/sova status
~/.sova-docker/sova doctor
~/.sova-docker/sova backup
```

```powershell
& "$HOME\.sova-docker\sova.ps1" status
& "$HOME\.sova-docker\sova.ps1" doctor
& "$HOME\.sova-docker\sova.ps1" backup
```

The exported key is under `~/.config/sova-docker/INSTANCE` or XDG config in a POSIX shell, or `~/.sova-recovery/INSTANCE` in PowerShell. Store the archive and key separately off the host. Docker also keeps the backup and recovery key in separate volumes. Remove obsolete copies separately. For a manual Compose setup, use an unused container name and export from the stopped helper.

```sh
docker compose run --name sova-export -T --no-deps tools backup
docker cp sova-export:/copies/. ./sova-backups
docker cp sova-export:/recovery/owner.agekey ./owner.agekey
docker rm sova-export
```

**Restore** into a new instance. Stop the old instance first if it uses the same ports. From a checkout of the desired version, run one of these commands. To use your own image, add `--local sova:local` before `restore` in the shell or `-LocalImage sova:local` in PowerShell.

```sh
SOVA_INSTANCE=sova-restored sh install.sh restore /path/backup.age /path/backup.age.key
```

```powershell
$env:SOVA_INSTANCE = "sova-restored"
.\install.ps1 restore -Archive "C:\Private\backup.age" -RecoveryKey "D:\Keys\backup.age.key"
```

Sign in with the same Telegram account to recheck access. Configure your bot and model again. Review the restored data before re-enabling schedules and delivery. A backup may contain records you removed later.

**Update** to a version from [Releases](https://github.com/StixHub/sova/releases), without the leading `v`. Replace the example version below with your target. Keep a verified backup and both Docker images until the update succeeds. The installer automatically backs up non-empty data before switching images.

```sh
~/.sova-docker/sova update 0.1.0
```

```powershell
& "$HOME\.sova-docker\sova.ps1" update -ImageVersion 0.1.0
```

Run `doctor` after updating. Use `rollback` to switch back to a compatible previous image. It keeps the current database. To return to an earlier data snapshot, restore a backup separately. For a manual Compose installation, back up first and use the new release's Compose file with the same project name and ports. Check `docker compose config` before starting.

**Remove** the containers with `uninstall`. This keeps volumes and launcher settings. Disconnect Telegram, check Telegram → Settings → Devices and revoke integration keys before permanently deleting data. Only remove verified project volumes and local copies when you are ready. Resetting Docker Desktop can erase volumes.

## File-based installation

The existing macOS and Linux launcher `./sova` builds from source and stores data under `~/.sova` or `SOVA_ROOT`. It remains available for earlier installations and the optional Linux Mini App socket. The two storage layouts are independent. To move to Docker-managed volumes, run `./sova backup` and `./sova stop` and use the resulting archive and `owner.agekey` for a fresh restore.

The optional Mini App needs its own HTTPS hostname and a trusted reverse proxy on the same Linux machine. Run `./sova miniapp https://mini.example.org` after connecting your bot. Route only the private Unix socket printed by the command. Do not publish either local port. Run `./sova miniapp off` and remove the proxy route to disable it.
