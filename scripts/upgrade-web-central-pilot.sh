#!/usr/bin/env bash
# Upgrade the guarded pilot without database migrations or volume recreation.
# Run on the Linux host after staging reviewed source, images and frontend.
set -euo pipefail
umask 077
base="$(realpath "$HOME/presensi-web-central")"
project=presensi-web-central
rev="${1:?Usage: upgrade-web-central-pilot.sh REVISION}"
[[ "$rev" =~ ^[a-f0-9]{8,40}$ ]] || { echo "Invalid revision"; exit 2; }
target="$base/releases/$rev"
envfile="$base/production.env"
override="$base/release-overrides.env"
test "$(stat -c %a "$envfile")" = 600
exec 9>"$base/.upgrade.lock"
flock -n 9 || { echo "Another upgrade is active"; exit 3; }
current_image="$(docker inspect "$project-api-1" --format '{{.Config.Image}}')"
[[ "$current_image" =~ ^presensi-core-api:([a-f0-9]{8,40})$ ]] || exit 4
oldrev="${BASH_REMATCH[1]}"
old="$base/releases/$oldrev"
[[ "$oldrev" != "$rev" ]] || { echo "Already at requested revision"; exit 0; }
test "$(docker inspect "$project-ai-service-1" --format '{{.Config.Image}}')" = "presensi-central-ai:$oldrev"
old_approval="$(docker exec "$project-api-1" printenv PRESENSI_WEB_CAPTURE_APPROVED)"
[[ "$old_approval" == true || "$old_approval" == false ]] || { echo "Invalid current approval state."; exit 4; }
for dir in "$old" "$target"; do
    test -s "$dir/apps/web/dist/index.html"
    test -s "$dir/infra/deployment/compose.ai-web-central.yml"
done
# Validate the public static assets before stopping the existing origin.
dist="$target/apps/web/dist"
if [[ -n "$(find "$dist" -type l -print -quit)" ]] ||
   [[ -n "$(find "$dist" -type d ! -perm -005 -print -quit)" ]] ||
   [[ -n "$(find "$dist" -type f ! -perm -004 -print -quit)" ]]; then
    echo "Frontend staging is not readable by Nginx. Review static asset permissions (directories 755, files 644)." >&2
    exit 4
fi
diff -qr "$old/apps/api/migrations" "$target/apps/api/migrations"
cmp "$old/apps/api/alembic.ini" "$target/apps/api/alembic.ini"
cmp "$old/apps/api/src/presensi_api/db/models.py" "$target/apps/api/src/presensi_api/db/models.py"
docker image inspect "presensi-core-api:$rev" "presensi-central-ai:$rev" >/dev/null
docker image inspect "presensi-core-api:$oldrev" "presensi-central-ai:$oldrev" >/dev/null
db_id="$(docker inspect "$project-db-1" --format '{{.Id}}')"
test "$(docker inspect "$project-db-1" --format '{{.State.Health.Status}}')" = healthy
subnet="$(python3 - <<'PY'
import ipaddress, json, subprocess
network = json.loads(subprocess.check_output(
    ["docker", "network", "inspect", "presensi-web-central_default"], text=True
))[0]
assert network["Labels"]["com.docker.compose.project"] == "presensi-web-central"
cidrs = [ipaddress.ip_network(x["Subnet"]) for x in network["IPAM"]["Config"]]
assert cidrs and all(x.version == 4 and x.is_private and x.prefixlen >= 16 for x in cidrs)
print(",".join(map(str, cidrs)))
PY
)"
# Approval is never created by an upgrade. It can be retained only when
# the deployed execution artifacts and deployment configuration are identical.
test "$(stat -c %a "$override")" = 600
test "$(grep -c '^PRESENSI_WEB_CAPTURE_APPROVED=' "$override")" = 1
grep -Fx "PRESENSI_WEB_CAPTURE_APPROVED=$old_approval" "$override" >/dev/null
grep -Fx "PRESENSI_RELEASE_TAG=$oldrev" "$override" >/dev/null
old_dist="$(docker inspect "$project-web-1" --format '{{range .Mounts}}{{if eq .Destination "/usr/share/nginx/html"}}{{.Source}}{{end}}{{end}}')"
test -n "$old_dist"
test -d "$old_dist"
old_api_id="$(docker inspect "$project-api-1" --format '{{.Image}}')"
old_ai_id="$(docker inspect "$project-ai-service-1" --format '{{.Image}}')"
new_api_id="$(docker image inspect "presensi-core-api:$rev" --format '{{.Id}}')"
new_ai_id="$(docker image inspect "presensi-central-ai:$rev" --format '{{.Id}}')"
next_approval="$(python3 "$target/scripts/web_central_upgrade_policy.py" "$old_approval" "$old_api_id" "$new_api_id" "$old_ai_id" "$new_ai_id" "$old_dist" "$dist" "$old/infra/deployment" "$target/infra/deployment")"
[[ "$next_approval" == true || "$next_approval" == false ]]
if [[ "$old_approval" == true && "$next_approval" == false ]]; then
    echo "Execution artifacts changed; capture remains disabled until the changed release is reviewed."
elif [[ "$next_approval" == true ]]; then
    echo "Existing authorization retained: execution artifacts and deployment configuration unchanged."
fi
newvars="$(mktemp "$base/.upgrade-new.XXXXXX")"
oldvars="$(mktemp "$base/.upgrade-old.XXXXXX")"
write_overrides() {
    printf '%s\n' "PRESENSI_RELEASE_TAG=$1" \
        "PRESENSI_WEB_DIST_DIR=$base/releases/$1/apps/web/dist" \
        "PRESENSI_TRUSTED_PROXY_CIDR=$subnet" \
        "PRESENSI_WEB_CAPTURE_APPROVED=$next_approval" >"$2"
}
write_overrides "$rev" "$newvars"
# Keep the exact active override (a previous frontend-only promotion can
# differ from the Core image revision). Never reconstruct rollback settings.
test "$(stat -c %a "$override")" = 600
cp -- "$override" "$oldvars"
grep -Fx "PRESENSI_RELEASE_TAG=$oldrev" "$oldvars" >/dev/null
grep -Fx "PRESENSI_WEB_CAPTURE_APPROVED=$old_approval" "$oldvars" >/dev/null
dc() {
    local release="$1" vars="$2"
    shift 2
    docker compose --project-name "$project" --project-directory "$release" \
        --env-file "$envfile" --env-file "$vars" \
        -f "$release/infra/deployment/compose.ai-edge.yml" \
        -f "$release/infra/deployment/compose.ai-web-central.yml" \
        -f "$release/infra/deployment/compose.web-frontend.yml" \
        -f "$release/infra/deployment/compose.cloudflare-origin.yml" \
        -f "$release/infra/deployment/compose.resources-4c6g.yml" "$@"
}
touched=0
cleanup() {
    local result=$?
    trap - EXIT
    if (( result != 0 && touched == 1 )); then
        echo "Upgrade failed; restoring previous application release."
        if dc "$target" "$newvars" stop web ai-service api &&
           dc "$old" "$oldvars" up -d --no-build --no-deps --wait --wait-timeout 120 api &&
           dc "$old" "$oldvars" up -d --no-build --no-deps --wait --wait-timeout 120 ai-service web &&
           curl -fsS --max-time 8 http://127.0.0.1:18080/health >/dev/null; then
            echo "Previous release restored."
        else
            echo "Rollback failed; operator intervention required." >&2
        fi
    fi
    rm -f "$newvars" "$oldvars"
    exit "$result"
}
trap cleanup EXIT
dc "$old" "$oldvars" config --quiet
dc "$target" "$newvars" config --quiet
docker exec "$project-web-1" getent hosts cloudflared >/dev/null
# Recheck the open-session gate under the upgrade lock, not just in
# an operator's earlier preflight. No active lesson may be interrupted.
assert_no_open_sessions() {
    local count
    count="$(docker exec "$project-db-1" sh -ec 'psql -XqAt --no-password -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"' sh 'SELECT count(*) FROM attendance_sessions WHERE closed_at IS NULL')"
    [[ "$count" == 0 ]] || { echo "Upgrade refused: attendance session is open." >&2; return 3; }
}
assert_no_open_sessions
echo "Preflight passed: unchanged schema, healthy database and no open sessions."
touched=1
dc "$old" "$oldvars" stop web ai-service
assert_no_open_sessions
dc "$target" "$newvars" up -d --no-build --no-deps --wait --wait-timeout 120 api
dc "$target" "$newvars" up -d --no-build --no-deps --wait --wait-timeout 120 ai-service web
test "$db_id" = "$(docker inspect "$project-db-1" --format '{{.Id}}')"
docker exec "$project-web-1" nginx -t
test "$(docker exec "$project-api-1" printenv PRESENSI_WEB_CAPTURE_APPROVED)" = "$next_approval"
python3 - "$rev" <<'PY'
import json, subprocess, sys, urllib.request, urllib.error
rev = sys.argv[1]
project = "presensi-web-central"
names = [f"{project}-{s}-1" for s in ("db", "api", "ai-service", "web")]
items = json.loads(subprocess.check_output(["docker", "inspect", *names], text=True))
assert all(i["State"]["Health"]["Status"] == "healthy" and not i["State"]["OOMKilled"] for i in items)
assert sum(i["HostConfig"]["NanoCpus"] for i in items) == 4_000_000_000
assert sum(i["HostConfig"]["Memory"] for i in items) == 6 * 1024**3
assert all(i["HostConfig"]["MemorySwap"] == i["HostConfig"]["Memory"] for i in items)
assert items[1]["Config"]["Image"] == "presensi-core-api:" + rev
assert items[2]["Config"]["Image"] == "presensi-central-ai:" + rev
assert not items[0]["HostConfig"]["PortBindings"] and not items[2]["HostConfig"]["PortBindings"]
for path, expected in (("/", 200), ("/health", 200), ("/api/v1/auth/me", 401),
                       ("/api/v1/browser-capture/capabilities", 401),
                       ("/docs", 404), ("/internal/web-capture/metrics", 404)):
    try:
        with urllib.request.urlopen("http://127.0.0.1:18080" + path, timeout=8) as response:
            code = response.status
            if path == "/":
                assert response.headers.get("Strict-Transport-Security")
    except urllib.error.HTTPError as exc:
        code = exc.code
    assert code == expected, (path, code, expected)
    print(f"PASS {path}: {code}")
print("PASS runtime limits, release images, private services, no OOM.")
PY
mv "$newvars" "$override"
touched=0
echo "Upgrade complete: $rev. Database container unchanged; capture approval: $next_approval."
echo "Use both production.env and release-overrides.env for subsequent Compose operations."
