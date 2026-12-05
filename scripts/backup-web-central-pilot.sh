#!/usr/bin/env bash
# Durable encrypted backup for this guarded Compose pilot, not a restore command.
set -euo pipefail
umask 077
base="${PRESENSI_PILOT_HOME:-$HOME/presensi-web-central}"
project=presensi-web-central
src="$project-db-1"
api="$project-api-1"
here="$(cd "$(dirname "$0")" && pwd)"
: "${PRESENSI_BACKUP_PASSPHRASE_FILE:?Provide private credential file path}"
: "${GNUPGHOME:?Provide private GPG home}"
dest="$base/backups"

private_dir() {
    [[ -d "$1" && ! -L "$1" ]]
    [[ "$(stat -c %u "$1")" == "$(id -u)" && "$(stat -c %a "$1")" == 700 ]]
}
[[ "$base" = /* && -d "$base" && ! -L "$base" ]]
private_dir "$dest"
private_dir "$GNUPGHOME"
# Avoid racing the pilot upgrade or another backup.
exec 9>"$base/.upgrade.lock"
flock -sn 9
exec 8>"$dest/.backup.lock"
flock -n 8
[[ "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$src")" == "$project" ]]
[[ "$(docker inspect --format '{{.State.Health.Status}}' "$src")" == healthy ]]
[[ "$(docker exec "$api" printenv PRESENSI_WEB_CAPTURE_APPROVED)" == false ]]
# Pilot-only guard: a populated installation needs approved backup/key custody.
query="SELECT (SELECT count(*) FROM students),
 (SELECT count(*) FROM face_templates),
 (SELECT count(*) FROM attendance_sessions),
 (SELECT count(*) FROM attendance_records)"
counts="$(docker exec "$src" sh -ec 'psql -XqAt --no-password -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"' sh "$query")"
[[ "$counts" == '0|0|0|0' ]] || {
    echo "Backup refused: populated installation requires its approved backup policy." >&2
    exit 3
}
# Keep at least 1 GiB free; do not silently delete retained archives.
[[ "$(df -Pk "$dest" | awk 'NR==2 {print $4}')" -ge 1048576 ]]
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
staged="$(mktemp -d "$dest/.partial.XXXXXXXX")"
cleanup() { rm -rf -- "$staged"; }
trap cleanup EXIT
archive="$staged/presensi.dump.gpg"
docker exec "$src" sh -ec 'pg_dump --no-password --format=custom --no-owner --no-privileges --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"' |
    python3 "$here/core_backup_gpg.py" encrypt "$archive"
# Consume the entire decrypted stream and inspect PostgreSQL dump TOC.
python3 "$here/core_backup_gpg.py" decrypt "$archive" |
    docker exec -i "$src" sh -ec 'pg_restore --list >/dev/null; cat >/dev/null'
(cd "$staged"; sha256sum presensi.dump.gpg > SHA256SUMS; sha256sum --check SHA256SUMS)
release="$(docker inspect --format '{{.Config.Image}}' "$api")"
printf 'created_at_utc=%s\napi_image=%s\nscope=guarded_empty_pilot\n' "$stamp" "$release" > "$staged/metadata.txt"
target="$dest/presensi-$stamp"
test ! -e "$target"
mv -T -- "$staged" "$target"
echo "PASS retained encrypted pilot backup: $(basename "$target")"
