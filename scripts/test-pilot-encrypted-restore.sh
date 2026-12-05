#!/usr/bin/env bash
# Read-only backup and actual GPG restore rehearsal of an empty pilot.
# No school database mutations, no production keyring extraction.
set -euo pipefail
umask 077
[[ "${1:-}" == --confirm-empty-pilot ]] || {
    echo "Usage: $0 --confirm-empty-pilot [compose-project]" >&2; exit 2;
}
project="${2:-presensi-web-central}"
[[ "$project" =~ ^[a-z0-9][a-z0-9_-]{0,79}$ ]] || exit 2
root="$(cd "$(dirname "$0")/.." && pwd)"
src="$project-db-1"
api="$project-api-1"
[[ "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$src")" == "$project" ]]
[[ "$(docker exec "$api" printenv PRESENSI_WEB_CAPTURE_APPROVED)" == false ]]
query="SELECT (SELECT version_num FROM alembic_version),
 (SELECT count(*) FROM roles), (SELECT count(*) FROM users),
 (SELECT count(*) FROM students), (SELECT count(*) FROM face_templates),
 (SELECT count(*) FROM attendance_sessions), (SELECT count(*) FROM attendance_records)"
source_sql() {
    docker exec "$src" sh -ec 'psql -XqAt --no-password -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"' sh "$1"
}
before="$(source_sql "$query")"
IFS='|' read -r revision roles users students templates sessions attendance <<< "$before"
[[ "$revision" =~ ^[a-z0-9]+$ && "$roles" == 3 && "$students" == 0 && "$templates" == 0 && "$sessions" == 0 && "$attendance" == 0 ]] || {
    echo "Refusing: this rehearsal requires an empty guarded pilot." >&2; exit 3;
}
work="$(mktemp -d)"
suffix="$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
target="presensi-restore-qa-$suffix"
created=0
cleanup() {
    if (( created == 1 )); then
        docker rm -fv "$target" >/dev/null 2>&1 || true
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
mkdir -m 700 "$work/gnupg"
export GNUPGHOME="$work/gnupg"
export PRESENSI_BACKUP_PASSPHRASE_FILE="$work/passphrase"
python3 -c 'import secrets; print(secrets.token_urlsafe(48))' > "$PRESENSI_BACKUP_PASSPHRASE_FILE"
chmod 600 "$PRESENSI_BACKUP_PASSPHRASE_FILE"
start="$(date +%s)"
docker exec "$src" sh -ec 'pg_dump --no-password --format=custom --no-owner --no-privileges --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"' |
    python3 "$root/scripts/core_backup_gpg.py" encrypt "$work/pilot.dump.gpg"
(cd "$work"; sha256sum pilot.dump.gpg > SHA256SUMS; sha256sum --check SHA256SUMS)
python3 "$root/scripts/core_backup_gpg.py" decrypt "$work/pilot.dump.gpg" >/dev/null
echo "PASS encrypted dump and integrity check; seconds=$(( $(date +%s) - start ))"
export POSTGRES_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
docker run --rm -d --name "$target" --network none --cpus 0.5 --memory 768m \
    -e POSTGRES_USER=presensi_restore -e POSTGRES_DB=postgres -e POSTGRES_PASSWORD postgres:16 >/dev/null
created=1
unset POSTGRES_PASSWORD
ready=0
for _ in $(seq 1 60); do
    if docker exec "$target" pg_isready -U presensi_restore -d postgres >/dev/null; then
        # The entrypoint's temporary socket server can be ready before final startup.
        sleep 2
        if docker exec "$target" pg_isready -U presensi_restore -d postgres >/dev/null; then
            ready=1; break
        fi
    fi
    sleep 1
done
[[ "$ready" == 1 ]]
db=presensi_restore_qa
docker exec "$target" createdb --no-password -U presensi_restore -T template0 "$db"
[[ "$(docker exec -i "$target" psql -XqAt --no-password -U presensi_restore -d "$db" -v ON_ERROR_STOP=1 -v expected_database="$db" < "$root/scripts/check_restore_target.sql")" == t ]]
start="$(date +%s)"
python3 "$root/scripts/core_backup_gpg.py" decrypt "$work/pilot.dump.gpg" |
    docker exec -i "$target" pg_restore --no-password --single-transaction --exit-on-error --no-owner --no-privileges -U presensi_restore -d "$db"
after="$(docker exec "$target" psql -XqAt --no-password -v ON_ERROR_STOP=1 -U presensi_restore -d "$db" -c "$query")"
[[ "$before" == "$after" && "$before" == "$(source_sql "$query")" ]]
echo "PASS isolated restore; schema/counts match; seconds=$(( $(date +%s) - start ))"
docker exec "$api" python -c 'from presensi_api.biometric_crypto import FaceTemplateKeyring; FaceTemplateKeyring.from_environment(); print("PASS configured keyring parses (zero active templates)")'
echo "PASS source unchanged; ephemeral archive, passphrase and restore container removed on exit"
echo "This is not a durable backup or proof of decryption of historical face templates."
