#!/usr/bin/env bash
# Read-only inventory of an Onyx EC2 box, for comparing two boxes (e.g. FLI and Wrenly)
# and for rebuilding one like the other. Changes nothing on the box.
# Secrets: env.config values are printed with anything that looks like a secret hidden
# (names containing KEY, SECRET, PASS, TOKEN, CREDENTIAL, DSN, WEBHOOK, and
# user:pass@ parts of URLs). The generated .env and container env are printed as
# NAMES only. SSM parameters are listed by name, never decrypted.
# Run as ec2-user:  bash box-inventory.sh 2>&1 | tee inventory-$(hostname).txt
set -u

section() { printf '\n=== %s ===\n' "$1"; }
hide() {
  sed -E \
    -e 's/^([A-Za-z_][A-Za-z0-9_]*(KEY|SECRET|PASS|TOKEN|CREDENTIAL|DSN|WEBHOOK)[A-Za-z0-9_]*)=.*/\1=<hidden>/I' \
    -e 's#://[^/@[:space:]]+@#://<hidden>@#g'
}

section "host"
uname -m
grep -E '^(NAME|VERSION)=' /etc/os-release
TOKEN=$(curl -s -m 3 -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' 2>/dev/null)
md() { printf '%s: ' "$1"; curl -s -m 3 -H "X-aws-ec2-metadata-token: $TOKEN" "http://169.254.169.254/latest/meta-data/$1" 2>/dev/null; echo; }
md instance-type
md placement/availability-zone
md iam/security-credentials/
echo "cpus: $(nproc)"
free -h | sed -n '1,3p'
swapon --show 2>/dev/null
df -h / | tail -1
docker --version
docker compose version
echo "-- /etc/docker/daemon.json"
cat /etc/docker/daemon.json 2>/dev/null || echo "(none)"
echo "-- docker disk use"
docker system df 2>/dev/null

section "repo"
REPO=""
for d in /home/ec2-user/onyx /home/ec2-user/onyx-local; do
  [ -d "$d/.git" ] || continue
  echo "dir: $d"
  git -C "$d" remote get-url origin | sed -E 's#://[^/@]+@#://<hidden>@#'
  echo "branch: $(git -C "$d" branch --show-current)"
  git -C "$d" log -1 --format='commit: %H %ad %s' --date=short
  echo "-- uncommitted changes (first 30)"
  git -C "$d" status --porcelain | head -30
  git -C "$d" diff --stat | tail -5
  REPO="$d"
done
[ -n "$REPO" ] || echo "no repo found under /home/ec2-user"

section "compose projects and containers"
docker compose ls
echo "-- name | image | image id | started"
for c in $(docker ps --format '{{.Names}}' | sort); do
  docker inspect -f '{{.Name}} | {{.Config.Image}} | {{.Image}} | {{.State.StartedAt}}' "$c"
done
echo "-- status"
docker ps -a --format '{{.Names}} | {{.Status}} | {{.Ports}}' | sort
echo "-- local images (repo:tag | digest | created)"
docker images --digests --format '{{.Repository}}:{{.Tag}} | {{.Digest}} | {{.CreatedAt}}' | sort
echo "-- code revision baked into the app images"
for i in $(docker ps --format '{{.Image}}' | grep -E 'onyx-(backend|web-server|model-server)' | sort -u); do
  printf '%s | ' "$i"
  docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}} | {{index .Config.Labels "org.opencontainers.image.version"}}' "$i" 2>/dev/null || echo "(no labels)"
done

section "systemd"
echo "onyx.service: $(systemctl is-enabled onyx.service 2>&1) / $(systemctl is-active onyx.service 2>&1)"
systemctl cat onyx.service 2>/dev/null | sed -E 's/^(Environment=).*/\1<hidden>/'
echo "-- timers"
systemctl list-timers --all --no-pager 2>/dev/null | head -15
echo "-- crontab (ec2-user)"
crontab -l 2>/dev/null | hide || echo "(none)"
echo "-- crontab (root)"
sudo -n crontab -l 2>/dev/null | hide || echo "(none or no sudo)"

section "database"
DB=$(docker ps --format '{{.Names}}' | grep relational_db | head -1)
API=$(docker ps --format '{{.Names}}' | grep api_server | head -1)
echo "db container: ${DB:-none}   api container: ${API:-none}"
q() {
  docker exec "$DB" sh -c 'psql -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}" -Atc "$1"' sh "$1" 2>/dev/null \
    || echo "(query failed: $(printf '%s' "$1" | cut -c1-50))"
}
if [ -n "$DB" ]; then
  q "select 'postgres: ' || current_setting('server_version')"
  q "select 'alembic: ' || version_num from alembic_version"
  q "select 'db size: ' || pg_size_pretty(pg_database_size(current_database()))"
  q "select 'users: ' || count(*) from \"user\""
  q "select 'chat sessions: ' || count(*) from chat_session"
  q "select 'documents: ' || count(*) from document"
  q "select 'connectors: ' || string_agg(src || ' x' || n, ', ') from (select source::text src, count(*) n from connector group by 1) s"
  q "select 'crm contacts: ' || count(*) from crm_contact"
  q "select 'custom jobs: ' || count(*) from custom_job"
  q "select 'personas: ' || count(*) from persona where not deleted"
  q "select 'llm providers: ' || string_agg(provider, ', ') from llm_provider"
  q "select 'embedding: ' || model_name || ' dim ' || model_dim || ' (' || status::text || ')' from search_settings order by id desc limit 3"
fi

section "search index and file store"
docker ps --format '{{.Names}} | {{.Image}}' | grep -Ei 'index|vespa|opensearch|minio|object-store' || echo "none running"
echo "-- volumes"
docker volume ls --format '{{.Name}}'
echo "-- volume sizes (needs sudo)"
sudo -n sh -c 'du -sh /var/lib/docker/volumes/*/ 2>/dev/null' || echo "(no passwordless sudo)"

section "environment"
if [ -n "$REPO" ]; then
  E="$REPO/deployment/docker_compose"
  echo "-- files in $E that are not in git"
  git -C "$REPO" status --porcelain --ignored -- deployment/docker_compose | head -20
  for f in env.config .env .env.nginx; do
    [ -f "$E/$f" ] && echo "$f: $(grep -cE '^[A-Za-z_][A-Za-z0-9_]*=' "$E/$f") vars, mode $(stat -c %a "$E/$f"), changed $(stat -c %y "$E/$f" | cut -d. -f1)"
  done
  if [ -f "$E/env.config" ]; then
    echo "-- env.config (secret-looking values hidden)"
    grep -E '^[A-Za-z_][A-Za-z0-9_]*=' "$E/env.config" | hide
  fi
  if [ -f "$E/.env" ]; then
    echo "-- .env names that are NOT in env.config (these come from SSM)"
    comm -23 \
      <(grep -oE '^[A-Za-z_][A-Za-z0-9_]*' "$E/.env" | sort -u) \
      <(grep -oE '^[A-Za-z_][A-Za-z0-9_]*' "$E/env.config" 2>/dev/null | sort -u) | tr '\n' ' '
    echo
  fi
  if [ -f "$E/.env.nginx" ]; then
    echo "-- .env.nginx"
    grep -E '^[A-Za-z_][A-Za-z0-9_]*=' "$E/.env.nginx" | hide
  fi
fi
if [ -n "$API" ]; then
  echo "-- api_server container env names"
  docker exec "$API" env | grep -oE '^[A-Za-z_][A-Za-z0-9_]*' | sort | tr '\n' ' '
  echo
  echo "-- selected non-secret values from the running api_server"
  docker exec "$API" env | grep -E '^(AUTH_TYPE|IMAGE_TAG|ONYX_VERSION|SECRET_ENCRYPTION_MODE|SECRET_ENCRYPTION_REQUIRED|FILE_STORE_BACKEND|LICENSE_ENFORCEMENT_ENABLED|ENABLE_CUSTOM_JOBS|DISABLE_TELEMETRY|DISABLE_VECTOR_DB|ONYX_DISABLE_VESPA|ENABLE_OPENSEARCH_INDEXING_FOR_ONYX|VESPA_HOST|OPENSEARCH_HOST|AWS_REGION_NAME|USE_IAM_AUTH|CODE_INTERPRETER_BETA_ENABLED|SHOW_EXTRA_CONNECTORS|LOG_LEVEL|NEXT_PUBLIC_WHITELABEL_NAME|WHITELABEL_NAME|WEB_DOMAIN|MULTI_TENANT)=' | sort
fi

section "cloudflared and ingress"
cloudflared --version 2>/dev/null || echo "cloudflared: not on host"
echo "cloudflared service: $(systemctl is-active cloudflared 2>&1)"
docker ps --format '{{.Names}} | {{.Ports}}' | grep -Ei 'nginx|certbot' || echo "no nginx/certbot container"

section "aws identity of the box"
aws sts get-caller-identity --query Arn --output text 2>&1 | head -1
echo "-- SSM parameter names (values are not read)"
REGION=$(curl -s -m 3 -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/placement/region 2>/dev/null)
aws ssm get-parameters-by-path --path /onyx/prod/secrets/ --recursive --region "${REGION:-us-east-2}" --query 'Parameters[].Name' --output text 2>&1 | tr '\t' '\n' | head -60

section "done"
