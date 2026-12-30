# Contributing to Sova · Участие в разработке

Issues and pull requests are welcome in English or Russian. Give a reproducible example with synthetic data, describe the result and list your checks. For changes to permissions, archive format or delivery, include regression tests and describe upgrade behavior. For UI work, include a small-screen example. Keep private messages, login files and keys out of code, screenshots and reports. Report security issues [privately](SECURITY.md). Contributions use [AGPL-3.0-only](LICENSE).

[Architecture](docs/architecture.md) · [Install](docs/self-hosted.en.md) · [Browser tests](web/e2e/README.md)

## Local checks

Use Python 3.13, uv 0.14.0, Node.js 22+, Docker Engine 28+ with Compose 2.24+ and Buildx. For Playwright use a local Chrome installation and a test WebKit runtime. On Linux set `PLAYWRIGHT_BROWSERS_PATH` to an absolute directory before installing and running the browsers. Browser dependencies may be needed on a new test host.

```sh
uv sync --locked --extra dev --no-install-project
npm ci --ignore-scripts --prefix web
npm ci --ignore-scripts --prefix connector/ui
web/node_modules/.bin/playwright install webkit
.venv/bin/python scripts/notices.py --check
.venv/bin/ruff check assistant tests web/e2e ops scripts connector desktop
.venv/bin/python -m pytest -q
npm test --prefix web
npm run build --prefix web
npm run build --prefix connector/ui
.venv/bin/python web/e2e/setup.py
NIT_E2E_BROWSER=webkit .venv/bin/python web/e2e/setup.py
.venv/bin/python web/e2e/run.py
.venv/bin/python web/e2e/personal.py --stream
.venv/bin/python web/e2e/personal.py --site
```

For dependency updates, install the locked versions, run `.venv/bin/python scripts/notices.py` and review any license changes. Check in the updated lockfiles and notices together.

## Exercise a local Docker image

Use a disposable test host. The scripts use unique Compose projects, fictional messages, offline Telegram and model doubles and temporary browser profiles. The optional PowerShell check requires `pwsh`. On a headless Linux machine with the Playwright Chromium runtime, set `SOVA_TEST_BUNDLED_CHROMIUM=1`. The Docker-based test harness runs on macOS and Linux. The Windows launcher is a native PowerShell script.

```sh
docker build -t sova:ci .
.venv/bin/python ops/check_portable.py sova:ci
.venv/bin/python ops/check_portable.py sova:ci --launcher pwsh --mode maintenance
NIT_E2E_BROWSER=webkit .venv/bin/python ops/check_portable.py sova:ci --mode enable
.venv/bin/python ops/check_standalone.py sova:ci
.venv/bin/python ops/check_standalone_browser.py sova:ci
```

The file-backed check exercises legacy migration, encrypted backups, restore, rollback and the optional Mini App socket. To verify a previous compatible version, use `.venv/bin/python ops/check_upgrade.py OLD_LOCAL_IMAGE NEW_LOCAL_IMAGE` with both images already present on the same host. Run `.venv/bin/python scripts/home_scale.py` separately to measure search and ingestion on fictional data.

## Source for a modified deployment

If you modify Sova and let people use it over a network, offer those users the corresponding source of your version at no charge. See [section 13 of the GNU AGPL](LICENSE). Keep the source link visible and include your modifications and the scripts needed to build and install them.

The release builder links to the exact Git revision. For your own build, pass a public HTTPS URL for the matching source to Docker. Replace the example with your own URL.

```sh
docker build --build-arg SOVA_SOURCE_URL=https://example.org/sova/tree/REVISION -t sova:local .
```

Check the source link in setup, settings and the personal bot's `/source` reply. Make sure users can access the linked code without your credentials. Keep private data, keys and runtime files out of the source tree.

## Native Windows acceptance

On a Windows machine with Docker Desktop in Linux container mode, use a fresh PowerShell profile and a disposable project. Check the installed browser entry file at the path printed by the launcher. Skip signing into a real account unless you are its owner. Confirm the diagnostics, stop, restart and fresh invitation. The uninstall action leaves data volumes in place.

```powershell
$env:SOVA_INSTANCE = "sova-check-windows"
docker build -t sova:ci .
.\install.ps1 -LocalImage sova:ci
.\install.ps1 doctor
.\install.ps1 stop
.\install.ps1 start
.\install.ps1 open
.\install.ps1 uninstall
```

## Local release rehearsal

Commit the intended tree and check its version. Buildx must support both Linux platforms. The following command reads the committed revision, builds an OCI layout outside the repository and verifies the manifest, layers, scripts, labels and runtime components. It writes `oci/` and `image.json` locally. It never publishes an image.

```sh
output=$(mktemp -d)
.venv/bin/python scripts/build_image.py --output "$output"
```

Validate the same image on each supported Docker platform. Record host coverage, real-account steps and known limitations separately from synthetic tests. Keep the matching source available with each distribution. Sign the release metadata for the exact published digest. See [verification](docs/verification.md). The [CI workflow](.github/workflows/self-hosted.yml) uses read-only repository access and requires no production credentials.

## По-русски

Принимаем изменения и вопросы на обоих языках. Работайте с вымышленными данными и отдельной установкой. Опишите способ воспроизведения и перечислите результаты проверок. Для изменений прав доступа, хранения и доставки добавьте тест и опишите обновление. Проблемы безопасности обсуждаем [приватно](SECURITY.md). Условия участия — AGPL-3.0-only.

Первые команды проверяют исходники и обе клиентские сборки. Следующая группа проверяет локальный образ Docker. Проверку PowerShell на macOS или Linux дополняет отдельная проверка в Windows. Для сборки обеих архитектур из текущего коммита используйте `scripts/build_image.py`. Команда и CI не публикуют файлы.

Если вы изменили Сову и предоставляете доступ к ней по сети, предложите пользователям бесплатный доступ к исходному коду именно этой версии согласно [разделу 13 GNU AGPL](LICENSE). При сборке укажите адрес своих исходников через `SOVA_SOURCE_URL`. Проверьте ссылку в мастере, настройках и ответе личного бота на `/source`.
