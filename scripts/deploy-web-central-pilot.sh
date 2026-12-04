#!/usr/bin/env bash
# Install an isolated, fail-closed AI Web Central pilot from a prebuilt release.
# Build the pinned Docker images on the workstation; do not build on the server.
set -euo pipefail
umask 077
release="$(cd "$(dirname "$0")/.." && pwd)"
base="$(cd "$release/../.." && pwd)"
revision="$(basename "$release")"
case "$revision" in
    *[!a-f0-9]*|"") echo "Release directory must be named with its commit hash." >&2; exit 2 ;;
esac
test -s "$release/apps/web/dist/index.html"
test -s "$base/models/face_detection_yunet_2023mar.onnx"
test -s "$base/models/face_recognition_sface_2021dec.onnx"
test -s "$base/models/anti-spoof-mn3.onnx"
docker image inspect "presensi-core-api:$revision" "presensi-central-ai:$revision" >/dev/null
docker network inspect genfity-edge >/dev/null
envfile="$base/production.env"
if [ -f "$base/release-overrides.env" ]; then
    echo "Pilot has been upgraded; use the explicit upgrade/operations runbook."
    exit 3
fi
python3 - "$base" "$release" "$revision" <<'PY'
import base64
import json
import os
import secrets
import sys
from pathlib import Path
base, release = map(Path, sys.argv[1:3])
revision = sys.argv[3]
target = base / "production.env"
if target.exists():
    values = dict(line.split("=",1) for line in target.read_text().splitlines()
                  if "=" in line and not line.startswith("#"))
    if values.get("PRESENSI_RELEASE_TAG") != revision:
        raise SystemExit("Existing environment belongs to a different release; use an explicit upgrade procedure.")
    if values.get("PRESENSI_WEB_CAPTURE_APPROVED") != "false":
        raise SystemExit("Existing configuration is not a guarded pilot.")
    print("Existing pilot environment retained.")
else:
    values = dict(line.split("=",1) for line in
        (release/"infra/deployment/ai-web-central.env.example").read_text().splitlines()
        if "=" in line and not line.startswith("#"))
    values.update({
        "PRESENSI_RELEASE_TAG": revision,
        "POSTGRES_DB": "presensi_web_central",
        "POSTGRES_USER": "presensi_web_owner",
        "POSTGRES_PASSWORD": secrets.token_urlsafe(32),
        "PRESENSI_APP_DB_USER": "presensi_web_api",
        "PRESENSI_APP_DB_PASSWORD": secrets.token_urlsafe(32),
        "PRESENSI_MODELS_DIR": str(base/"models"),
        "API_PORT": "18000",
        "JWT_SECRET": secrets.token_hex(32),
        "PRESENSI_AI_CONFIG_SYNC_TOKEN": secrets.token_urlsafe(48),
        "PRESENSI_WEB_CAPTURE_SHARED_SECRET": secrets.token_urlsafe(48),
        "PRESENSI_FACE_TEMPLATE_KEYS": json.dumps({"pilot-v1":base64.b64encode(secrets.token_bytes(32)).decode()}, separators=(",",":")),
        "PRESENSI_FACE_TEMPLATE_ACTIVE_KEY_ID": "pilot-v1",
        "PRESENSI_ENROLLMENT_MODEL_VERSION": "opencv-zoo-sface-2021dec",
        "PRESENSI_WEB_CAPTURE_APPROVED": "false",
        "PRESENSI_AI_LIVENESS_ENABLED": "false",
        "PRESENSI_AI_LIVENESS_REQUIRED": "false",
        "PRESENSI_WEB_DIST_DIR": str(release/"apps/web/dist"),
        "PRESENSI_WEB_PORT": "18080",
        "PRESENSI_ORIGIN_NETWORK": "genfity-edge",
    })
    fd = os.open(target, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")
    print("Created protected independent pilot environment.")
PY
chmod 600 "$envfile"
dc() {
    docker compose --env-file "$envfile" --project-name presensi-web-central --project-directory "$release" \
      -f "$release/infra/deployment/compose.ai-edge.yml" \
      -f "$release/infra/deployment/compose.ai-web-central.yml" \
      -f "$release/infra/deployment/compose.web-frontend.yml" \
      -f "$release/infra/deployment/compose.cloudflare-origin.yml" \
      -f "$release/infra/deployment/compose.resources-4c6g.yml" "$@"
}
dc config --quiet
if [ -n "$(dc ps --status running -q api ai-service web)" ]; then
    echo "Application services already running; refusing to run concurrent migration."
    exit 3
fi
# Run migration and role seed with only the database active. No build or
# concurrent application containers can exceed the runtime resource budget.
dc up --no-build -d --wait --wait-timeout 90 db
# Trust only the actual private project network for Nginx-to-Core forwarded IP.
# The Cloudflare network is not trusted by Core, and web rewrites X-Forwarded-For.
python3 - "$envfile" <<'PY_PROXY'
import ipaddress,json,os,subprocess,sys,tempfile
from pathlib import Path
p=Path(sys.argv[1])
network=json.loads(subprocess.check_output(
    ["docker","network","inspect","presensi-web-central_default"],text=True
))[0]
assert network["Labels"]["com.docker.compose.project"] == "presensi-web-central"
cidrs=[ipaddress.ip_network(item["Subnet"]) for item in network["IPAM"]["Config"]]
assert cidrs and all(c.is_private and c.version==4 and c.prefixlen>=16 for c in cidrs)
lines=[line for line in p.read_text().splitlines()
       if not line.startswith("PRESENSI_TRUSTED_PROXY_CIDR=")]
lines.append("PRESENSI_TRUSTED_PROXY_CIDR="+",".join(map(str,cidrs)))
fd,temp=tempfile.mkstemp(dir=p.parent)
with os.fdopen(fd,"w") as f:
    f.write("\n".join(lines)+"\n")
os.replace(temp,p)
print("Private project proxy subnet verified.")
PY_PROXY
dc config --quiet
dc --profile ops run --rm migrate
dc run --rm api python -m presensi_api.db.seed_roles
dc up --no-build -d --wait --wait-timeout 120 api ai-service web
dc ps
curl -fsS http://127.0.0.1:18080/health
echo
python3 - <<'PY'
import json,subprocess
ids=subprocess.check_output(["docker","ps","-q","--filter","label=com.docker.compose.project=presensi-web-central"],text=True).split()
items=json.loads(subprocess.check_output(["docker","inspect",*ids],text=True))
services={item["Config"]["Labels"]["com.docker.compose.service"]: item for item in items}
assert set(services)=={"db","api","ai-service","web"}, set(services)
cpu=sum(item["HostConfig"]["NanoCpus"] for item in items)
mem=sum(item["HostConfig"]["Memory"] for item in items)
assert cpu==4_000_000_000 and mem==6*1024**3,(cpu,mem)
for item in items:
    cfg=item["HostConfig"]
    assert cfg["MemorySwap"]==cfg["Memory"]
    assert item["State"]["Running"] and not item["State"]["OOMKilled"]
for service in ("db","ai-service"):
    assert not services[service]["HostConfig"]["PortBindings"]
print("Verified Docker runtime caps: 4 vCPU, 6144 MiB, no extra swap.")
PY
echo "Guarded pilot ready. Create the first admin with the documented interactive create_user command; verify public authentication and HTTPS before publishing."
