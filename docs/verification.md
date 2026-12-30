# Verify the Docker image · Проверка образа

The pre-release uses `ghcr.io/stixhub/sova:0.1.0`. The image is a multi-platform OCI index for `linux/amd64` and `linux/arm64`. Docker selects the appropriate Linux image, including on Docker Desktop for Windows and macOS.

## Inspect without running the application

Review the [release](https://github.com/StixHub/sova/releases), its Git tag and the image digest. Compare the registry digest with the published, signed image metadata before using a new release. These commands inspect the registry and local image without starting the app.

```sh
docker buildx imagetools inspect ghcr.io/stixhub/sova:0.1.0
docker pull ghcr.io/stixhub/sova:0.1.0
docker image inspect --format '{{json .Config.Labels}}' ghcr.io/stixhub/sova:0.1.0
```

Check the labels for revision, version, license and source repository. Labels document the build. They do not authenticate the publisher. For an exact deployment, pin `SOVA_IMAGE` to `ghcr.io/stixhub/sova@sha256:DIGEST` in your Compose environment and inspect `docker compose config` before starting.

For official builds, the source links in setup, settings and the personal bot's `/source` reply point to the Git revision recorded in `image.json`. Check that `source_url` ends in that revision, and that `license` and the image label both read `AGPL-3.0-only`. The image contains the [license](../LICENSE) in `/app/LICENSE`.

## Signed metadata

The public key in [allowed_signers](keys/allowed_signers) is for the `sova-release` namespace. Obtain the expected Ed25519 fingerprint independently. From the repository root with `image.json` and `image.json.sig` from the same release, check the key and signature using OpenSSH.

```text
SHA256:dgvuUb0kKLjWL335+FTdWwpAXrCEGSc2O9PEiOJRGRw
```

```sh
ssh-keygen -Y verify -f docs/keys/allowed_signers -I sova-release -n sova-release -s image.json.sig < image.json
```

The `index` field is the digest of the multi-platform manifest. Each platform lists its own manifest, configuration, Linux packages and Python distributions. The `installers` section lists hashes of the Compose file and both launchers. The committed [third-party notices](../THIRD_PARTY_NOTICES.txt) list the upstream sources for application dependencies. The container also carries the Sova license and those notices in `/app`.

If a signature is missing, a digest differs, or the Git revision does not match, stop and check the release with the maintainer. A local rebuild can legitimately have a different digest because of timestamps and toolchain differences.

## По-русски

В официальных образах ссылка на исходный код есть в мастере, настройках и ответе личного бота на команду `/source`. Сверьте адрес с полем `source_url` и коммитом `revision` в подписанном файле `image.json`. Поле `license` и метка образа должны содержать `AGPL-3.0-only`.

Образ `ghcr.io/stixhub/sova:0.1.0` объединяет варианты для Linux x86-64 и ARM64. На Windows и macOS выбором управляет Docker Desktop. Первые три команды показывают сведения о публикации, загружают образ и выводят его метки. Приложение при этом не запускается.

Сверьте отпечаток ключа по независимому каналу и проверьте подпись файла `image.json` через OpenSSH. В PowerShell команду с перенаправлением ввода можно выполнить через `cmd.exe`. Сравните поле `index` с идентификатором в реестре и поле `revision` с коммитом тега. В `installers` приведены хеши обоих скриптов и файла Compose. При расхождении остановите установку и уточните версию у автора. Проверенный образ можно закрепить через `SOVA_IMAGE` по его полному идентификатору.
