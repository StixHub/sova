# How Sova runs

One installation belongs to one Telegram owner. The default [Compose project](../compose.yaml) starts the personal archive using one multi-platform Linux image. The separate [demo](../compose.demo.yaml) uses fictional data. It does not import the owner's database.

## From setup to search

1. The launcher pins a local image ID and creates a Compose project with Linux named volumes. The browser entry is copied out of a private temporary volume. The host chooses two local ports. The setup page and archive listen on different loopback ports. A private launch file grants a short-lived first entry.
2. The owner provides Telegram API credentials, scans the QR code and confirms the profile. The reader keeps the Telegram session separately from the message store. Message history starts with an explicit chat selection.
3. The reader updates the local SQLite store. Search works on available rows while older messages arrive. A source change invalidates prior selections and stale results.
4. The owner can configure a model, a personal bot or both. Answers, digests and background processing have independent permissions and share a per-installation usage meter. The model service accepts local requests through a Unix socket.
5. The scheduler records releases. The bot can deliver a notification or text. Closing a tab has no effect on a running Docker installation. A stopped or sleeping host cannot run scheduled work.

## Processes

| Service | Responsibility |
| --- | --- |
| `setup` | Local settings, integration checks, profile confirmation and launch file |
| `reader` | Telegram session, dialog list and selected history |
| `web` | Archive, local search, conversations and settings |
| `writer` | Optional model requests and usage accounting |
| `jobs` | Scheduling and local background work |
| `bot` | Optional personal Telegram bot and delivery |
| `tools` | Short-lived doctor, backup and recovery commands without network access |
| `miniapp` | Optional private socket in the Linux file-based installation |

See [Docker volume mounts](../compose.yaml), [file-based mounts](../ops/standalone.yaml), [startup](../assistant/standalone.py), [model permissions](../assistant/home_usage.py) and [security boundaries](../SECURITY.md). Having a provider connection alone does not grant any of the three permissions. The connection check sends a synthetic phrase. Enabling background processing for all history has a much broader scope than asking one question.

## Data and recovery

In a standard installation, the live database, Telegram session, credential scopes, usage meter and backups live in distinct Docker-managed volumes. The installer stores its local configuration and temporary invitation under `~/.sova-docker`. Backup exports go to its `copies` directory. Protect the host and Docker storage with disk encryption. Keep the recovery key separate and off the machine. The file-based launcher uses `~/.sova` instead. Backups exclude Telegram sessions and provider credentials. Recovery uses a new directory, the original owner and an access recheck. Review schedules after recovery.

The [recovery implementation](../assistant/recovery.py) handles archive format 1. Compatibility fixtures are synthetic. They exist so that changing internal tables does not silently discard existing data. The [upgrade check](../ops/check_upgrade.py) runs on two local images of the same architecture and tests rollback and restoration.

## Source boundaries

The web and connection clients share UI code across build modes. `standalone` uses only local setup and owner-defined integrations. `managed` accepts a host and bot supplied at build time for deployments with an external gateway. The self-hosted image contains no hosted control plane. Its installed UI is built in standalone mode. Neither an operator account nor the gateway is needed to run it.

The [folder contract](folders.md) and [conversation contract](conversations.md) describe how the browser follows source revisions, citations and ongoing requests.
