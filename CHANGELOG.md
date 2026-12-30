# Release notes

[Русский](#что-нового)

## 0.1.0

This is the first public pre-release of Sova. One Docker image supports Linux x86-64 and ARM64, including Docker Desktop on macOS and Windows.

- Start with a shell or PowerShell, or run Docker Compose directly. The image serves the same setup flow on Docker Desktop and Linux Engine.
- Sova is licensed under [GNU AGPLv3 only](LICENSE). The setup page, settings and personal bot command `/source` link to the source for the installed release.
- Docker volumes keep the database, Telegram session and integration credentials separate. The host only needs the launcher, configuration, temporary sign-in file and exported backups.
- AI features require individual opt-in. Answers, digests and background processing start disabled. Upgrading preserves existing choices.
- The demo now has its own `compose.demo.yaml`. It never uses the personal archive.
- Back up before upgrading. Existing file-based installations can stay on `./sova` or [move to Docker volumes](docs/self-hosted.en.md#backups-and-updates) using a tested backup. The UI is currently in Russian.

## Что нового

**0.1.0** — первый публичный пререлиз Совы. Один Docker-образ работает на x86-64 и ARM64, в том числе через Docker Desktop на macOS и Windows.

- Установку можно запустить через PowerShell, обычную оболочку или напрямую через Docker Compose. Данные и конфигурация служб хранятся в именованных томах.
- Лицензия Совы — [GNU AGPLv3](LICENSE). Исходный код установленного выпуска доступен по ссылке в мастере, настройках и по команде `/source` в личном боте.
- Вопросы, дайджесты и фоновый разбор выключены при новой установке. Ранее сохранённые разрешения сохраняются при обновлении.
- Для демо используется отдельный `compose.demo.yaml` с вымышленными сообщениями.
- Владельцы файловой установки могут продолжать пользоваться `./sova` или [перенести архив](docs/self-hosted.md#копии-и-обновления) в Docker через зашифрованную копию. Сохраните ключ отдельно.
