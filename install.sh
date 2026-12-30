#!/bin/sh
# Sova Docker Desktop / Engine launcher. No access to the Docker socket from containers.
# Calls are made only after the entire script has arrived on stdin.
set -eu
umask 077

die() { printf '%s\n' "$*" >&2; exit 1; }
valid_port() {
  case "$1" in ''|0*|*[!0-9]*) return 1 ;; esac
  [ "${#1}" -le 5 ] && [ "$1" -ge 1024 ] && [ "$1" -le 65535 ]
}
valid_id() { printf '%s\n' "$1" | LC_ALL=C grep -Eq '^sha256:[a-f0-9]{64}$'; }
inspect_id() { docker image inspect --format '{{.Id}}' "$1" 2>/dev/null; }
private() {
  [ ! -L "$1" ] && mkdir -p "$1" && [ -d "$1" ] && chmod 700 "$1" || die "Check the private directory $1."
}
cleanup() {
  if [ -n "$helper" ]; then docker rm -v "$helper" >/dev/null 2>&1 || :; fi
  if [ -n "$stage" ]; then rm -rf "$stage"; fi
  if [ -n "$locked" ]; then rm -f "$locked/pid"; rmdir "$locked"; fi
}
save_state() {
  printf '%s\n' "$2" > "$stage/state"
  mv -f "$stage/state" "$root/$1"
}
dc() {
  docker compose --env-file "$root/ports.env" -p "$project" -f "$root/${selected#sha256:}/compose.yaml" "$@"
}
select_image() {
  valid_id "$1" || die "Invalid saved image reference."
  selected=$1
  SOVA_IMAGE="sova-local:${selected#sha256:}"
  export SOVA_IMAGE
  [ -f "$root/${selected#sha256:}/compose.yaml" ] || die "Missing Compose configuration."
  if [ "$(inspect_id "$SOVA_IMAGE")" != "$selected" ]; then
    [ "$(inspect_id "$selected")" = "$selected" ] || return 1
    docker image tag "$selected" "$SOVA_IMAGE" || return 1
  fi
}
acquire() {
  ref=$local_image
  if [ -z "$ref" ]; then
    ref="ghcr.io/stixhub/sova:$version"
    docker pull "$ref"
  fi
  target=$(inspect_id "$ref") || die "Docker image unavailable."
  valid_id "$target" || die "Invalid image ID."
  meta=$(docker image inspect --format '{{.Os}}/{{.Architecture}} {{index .Config.Labels "am.sova.storage"}} {{index .Config.Labels "org.opencontainers.image.version"}}' "$target")
  case "$meta" in "linux/$arch 1 "*) ;; *) die "Expected a compatible Sova image for linux/$arch." ;; esac
  if [ -z "$local_image" ] && [ "$meta" != "linux/$arch 1 $version" ]; then die "Image version mismatch."; fi
  bundle="$root/${target#sha256:}"
  if [ ! -d "$bundle" ]; then
    helper=$(docker create --network none --pull=never "$target")
    mkdir "$stage/files"
    docker cp "$helper:/opt/sova/." "$stage/files/"
    docker rm -v "$helper" >/dev/null
    helper=
    for item in compose.yaml install.sh install.ps1; do
      [ -f "$stage/files/$item" ] && [ ! -L "$stage/files/$item" ] || die "Incomplete Sova image."
    done
    mv "$stage/files" "$bundle"
  fi
  docker image tag "$target" "sova-local:${target#sha256:}"
  select_image "$target" || die "Failed to select the local image."
  dc config -q
}
write_launcher() {
  cp "$root/${selected#sha256:}/install.sh" "$stage/cli"
  chmod 700 "$stage/cli"
  mv -f "$stage/cli" "$root/sova"
}
start_stack() {
  dc up -d --pull never --no-build --wait --wait-timeout 90 setup reader web jobs || return 1
  dc up -d --pull never --no-build writer bot
}
open_sova() {
  cid=$(dc ps --status running -q setup)
  [ -n "$cid" ] || die "Start Sova first."
  docker cp "$cid:/launch/Sova.html" "$stage/Sova.html"
  chmod 600 "$stage/Sova.html"
  mv -f "$stage/Sova.html" "$root/Sova.html"
  printf 'Private sign-in file: %s\n' "$root/Sova.html"
  printf 'To open again: "%s/sova" open\n' "$root"
  [ "${SOVA_NO_OPEN:-0}" != 1 ] || return 0
  case "$(uname -s)" in
    Darwin) open "$root/Sova.html" || : ;;
    Linux)
      if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && command -v xdg-open >/dev/null; then
        xdg-open "$root/Sova.html" || :
      fi ;;
  esac
}
backup() {
  name="$project-export-$(basename "$stage" | tr -cd 'a-zA-Z0-9')"
  result=$(dc run -T --pull never --no-deps --name "$name" tools "$1") || {
    if [ "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$name" 2>/dev/null || :)" = "$project" ]; then
      helper=$name
    fi
    printf '%s\n' "Backup did not finish. Check Docker and the archive." >&2
    return 1
  }
  helper=$name
  if [ "$result" != empty ]; then
    printf '%s\n' "$result" | LC_ALL=C grep -Eq '^sova-[0-9]{8}-[0-9]{6}Z-[a-f0-9]{8}\.age$' || return 1
    keys="${XDG_CONFIG_HOME:-$HOME/.config}/sova-docker/$project"
    private "$root/copies"
    private "$keys"
    docker cp "$name:/copies/$result" "$root/copies/$result" || return 1
    docker cp "$name:/recovery/owner.agekey" "$keys/$result.key" || return 1
    chmod 600 "$root/copies/$result" "$keys/$result.key" || return 1
    printf 'Backup: %s\nKeep the key separately: %s\n' "$root/copies/$result" "$keys/$result.key"
  fi
  docker rm -v "$name" >/dev/null || return 1
  helper=
}
restore_archive() {
  [ -f "$1" ] && [ -f "$2" ] && [ ! -L "$1" ] && [ ! -L "$2" ] || die "Provide the backup and its key."
  # Only this child of the mode-0700 staging area is visible in the read-only mount.
  mkdir "$stage/input"
  cp "$1" "$stage/input/archive.age"
  cp "$2" "$stage/input/key"
  chmod 755 "$stage/input"
  chmod 644 "$stage/input/archive.age" "$stage/input/key"
  dc run --rm -T --pull never --no-deps -v "$stage/input:/input:ro" tools restore
}
main() {
  version=0.1.0
  project=${SOVA_INSTANCE:-sova}
  case "$project" in *[!a-z0-9-]*) die "Invalid SOVA_INSTANCE." ;; esac
  printf '%s\n' "$project" | LC_ALL=C grep -Eq '^sova(-[a-z0-9][a-z0-9-]{0,30})?$' || die "Use sova or sova-<name> for SOVA_INSTANCE."
  root="$HOME/.$project-docker"
  local_image=
  if [ "${1-}" = --local ]; then
    [ "$#" -ge 2 ] || die "Supply a local Docker image."
    local_image=$2
    case "$local_image" in ''|-*) die "Invalid local image." ;; esac
    shift 2
  fi
  action=${1:-start}
  if [ "$action" = update ] && [ "$#" = 2 ]; then
    version=$2
    printf '%s\n' "$version" | LC_ALL=C grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+(-rc\.[0-9]+)?$' || die "Expected a release version."
    shift
  fi
  case "$action" in
    start|open|status|stop|doctor|backup|update|rollback|uninstall) [ "$#" -le 1 ] || die "Unexpected argument." ;;
    restore) [ "$#" = 3 ] || die "Use restore ARCHIVE KEY with a new SOVA_INSTANCE." ;;
    *) die "Use start, open, status, stop, doctor, backup, restore, update, rollback or uninstall." ;;
  esac
  [ "$(id -u)" != 0 ] || die "Run as your regular user, without sudo."
  command -v docker >/dev/null || die "Install Docker Desktop or Docker Engine with Compose."
  unset COMPOSE_FILE COMPOSE_ENV_FILES COMPOSE_PROFILES COMPOSE_PROJECT_NAME DOCKER_DEFAULT_PLATFORM SOVA_IMAGE
  export COMPOSE_DISABLE_ENV_FILE=1
  if [ -n "${DOCKER_CONTEXT:-}" ] || [ -z "${DOCKER_HOST:-}" ]; then
    address=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
  else address=$DOCKER_HOST; fi
  case "$address" in unix://*) ;; *) die "Use a local Docker context." ;; esac
  engine=$(docker info --format '{{.OSType}}/{{.Architecture}} {{.ServerVersion}}') || die "Start Docker first."
  case "$engine" in
    linux/aarch64\ *|linux/arm64\ *) arch=arm64 ;;
    linux/x86_64\ *|linux/amd64\ *) arch=amd64 ;;
    *) die "Use Linux containers on x86-64 or ARM64." ;;
  esac
  printf '%s\n' "$engine" | awk 'int($2)>=28 {ok=1} END{exit !ok}' || die "Docker Engine 28+ required."
  docker compose version --short | awk -F. '{sub(/^v/,"",$1); if ($1+0>2 || ($1==2 && $2+0>=24)) ok=1} END{exit !ok}' || die "Docker Compose 2.24+ required."
  setup=${SOVA_SETUP_PORT-8777}
  web=${SOVA_WEB_PORT-8778}
  unset SOVA_WEB_PORT SOVA_SETUP_PORT
  valid_port "$setup" && valid_port "$web" && [ "$setup" != "$web" ] || die "Choose two different ports from 1024 to 65535."
  if [ "$project" = sova ] && [ -f "$HOME/.sova/installation" ] && [ ! -f "$root/active" ] && [ "$action" = start ]; then
    die "Existing file-based installation found. Use its ./sova or restore a backup into a new instance."
  fi
  if [ ! -f "$root/active" ]; then
    case "$action" in start|restore) ;; *) die "Install Sova first." ;; esac
  fi
  private "$root"
  stage= helper= locked=
  trap cleanup EXIT
  trap 'exit 1' HUP INT TERM
  mkdir "$root/.operation" 2>/dev/null || die "Another operation may be in progress. Check $root/.operation."
  locked="$root/.operation"
  printf '%s\n' "$$" > "$locked/pid"
  stage=$(mktemp -d "$root/.stage.XXXXXXXX")
  old=
  labels=$(docker ps -a --filter "label=com.docker.compose.project=$project" --format 'service:{{.Label "am.sova.installation"}}')
  if [ -n "$labels" ] && printf '%s\n' "$labels" | grep -qv '^service:portable-v1$'; then die "Docker project name is in use."; fi
  if [ -f "$root/active" ]; then
    docker volume inspect "${project}_db" >/dev/null 2>&1 || die "Archive volume missing. Check your Docker context or restore to a fresh instance."
    old=$(cat "$root/active")
    valid_id "$old" || die "Check $root/active."
    [ "$action" != restore ] || die "Restore requires a new SOVA_INSTANCE."
    if ! select_image "$old"; then
      acquire
      [ "$target" = "$old" ] || die "Restore the image of your installed version first."
    fi
  else
    printf 'SOVA_SETUP_PORT=%s\nSOVA_WEB_PORT=%s\n' "$setup" "$web" >"$stage/ports"
    mv "$stage/ports" "$root/ports.env"
    acquire
  fi
  case "$action" in
    open) open_sova; return ;;
    status) dc ps -a; return ;;
    stop) dc stop; return ;;
    uninstall) dc down; printf '%s\n' "Containers removed. Data volumes retained."; return ;;
    doctor)
      dc ps -a
      live=$(dc ps --format '{{.Service}} {{.State}} {{.Health}}' | awk '$2=="running" && $3=="healthy" {printf "%s ",$1}')
      dc run --rm -T --pull never --no-deps -e "SOVA_HEALTHY_SERVICES=$live" tools doctor
      for role in setup reader web jobs; do
        case " $live" in *" $role "*) ;; *) die "$role is not ready. Start Sova and retry." ;; esac
      done
      return ;;
    backup) backup backup; return ;;
    update|rollback)
      if [ "$action" = update ]; then acquire
      else
        [ -f "$root/previous" ] || die "No previous image."
        target=$(cat "$root/previous")
        select_image "$target" || die "Previous image unavailable."
      fi
      if [ "$old" = "$target" ]; then printf '%s\n' "Already on this image."; return; fi
      dc run --rm -T --pull never --no-deps tools check
      select_image "$old"
      dc stop
      if ! backup before-update; then start_stack; die "Update cancelled."; fi
      if ! select_image "$target" || ! start_stack; then
        dc stop || :
        select_image "$old" && start_stack || die "Check $root before restarting."
        die "The previous version was restarted."
      fi
      save_state previous "$old"
      save_state active "$selected"
      write_launcher
      return ;;
    restore) restore_archive "$2" "$3" ;;
  esac
  dc run --rm -T --pull never --no-deps tools check
  start_stack
  save_state active "$selected"
  write_launcher
  open_sova
}

main "$@"
