# Deployment to Production (EC2)

Complete guide to deploying code changes to the production EC2 instance running Onyx via Docker Compose.

---

## Prerequisites

| Item | Value |
|------|-------|
| EC2 IP / Host | `<set via PROD_HOST env var>` |
| SSH Key | `<set via SSH_KEY_PATH env var>` |
| SSH User | `<set via SSH_USER env var>` |
| Repo on EC2 | `/home/ec2-user/onyx-local` |
| Compose file | `deployment/docker_compose/docker-compose.prod.yml` |

Services in the stack: `api_server`, `background`, `web_server`, `inference_model_server`, `indexing_model_server`, `nginx`, `relational_db`, `cache`, `index`, `minio`, `certbot`, `code-interpreter`

Before running any SSH commands, set these local shell variables:

```bash
export PROD_HOST="<prod host or ip>"
export SSH_USER="<ssh username>"
export SSH_KEY_PATH="<absolute path to ssh key>"
```

---

## Step 1: Commit and Push (Local Machine)

From your local `onyx-local` repository root:

```bash
git add -A
git commit -m "your commit message"
git push origin main
```

---

## Step 2: SSH In, Pull, and Rebuild (EC2)

```bash
ssh -i "${SSH_KEY_PATH}" "${SSH_USER}@${PROD_HOST}"
```

Once on EC2:

```bash
cd /home/ec2-user/onyx-local
git pull origin main
```

Rebuild and restart all changed services:

```bash
ONYX_VERSION=$(git rev-parse --short HEAD) docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build --force-recreate api_server background web_server
```

- `--build` rebuilds images from source (required since we are not using pre-built images).
- `--force-recreate` ensures containers are fully recreated even if the image hash appears unchanged.
- List only the services you changed, or omit service names to rebuild everything.
- `ONYX_VERSION=$(git rev-parse --short HEAD)` stamps containers with the current commit SHA so footer/system version reflects deployed code.

---

## Step 3: Restart nginx (CRITICAL)

**This step is mandatory after rebuilding ANY service.** Nginx caches the internal Docker container IP addresses. When a container is recreated, it gets a new IP, but nginx still points to the old one. This causes `502 Bad Gateway` or `Connection refused` errors.

```bash
docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx
```

> **Rule of thumb:** If you rebuilt anything, restart nginx. Always. Every time. No exceptions.

---

## Step 4: Verify

Check that all containers are running:

```bash
docker compose -f deployment/docker_compose/docker-compose.prod.yml ps
```

Check logs for a specific service:

```bash
docker compose -f deployment/docker_compose/docker-compose.prod.yml logs -f api_server --tail=100
docker compose -f deployment/docker_compose/docker-compose.prod.yml logs -f web_server --tail=100
docker compose -f deployment/docker_compose/docker-compose.prod.yml logs -f nginx --tail=100
```

Hit the site in a browser and confirm it loads without errors.

---

## Quick One-Liner (Full Deploy)

Run this single SSH command from your local machine to pull, rebuild all application services, and restart nginx in one shot:

```bash
ssh -i "${SSH_KEY_PATH}" "${SSH_USER}@${PROD_HOST}" "cd /home/ec2-user/onyx-local && git pull origin main && ONYX_VERSION=\$(git rev-parse --short HEAD) docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build --force-recreate api_server background web_server && docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx"
```

---

## Partial Rebuilds

### Backend only (API + background workers)

```bash
ONYX_VERSION=$(git rev-parse --short HEAD) docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build --force-recreate api_server background
docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx
```

### Frontend only (Next.js web server)

```bash
ONYX_VERSION=$(git rev-parse --short HEAD) docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build --force-recreate web_server
docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx
```

### Backend + Frontend

```bash
ONYX_VERSION=$(git rev-parse --short HEAD) docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build --force-recreate api_server background web_server
docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx
```

### Everything (nuclear option)

```bash
ONYX_VERSION=$(git rev-parse --short HEAD) docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build --force-recreate
```

This rebuilds and recreates every service in the stack. Nginx is included so no separate restart is needed.

---

## Changing Environment Variables (bootstrap-env.sh boxes)

On boxes managed by `onyx.service` (FLI/FLF prod-tunnel setups), **never edit `deployment/docker_compose/.env` directly** — it is regenerated from scratch on every service start. `systemctl start/restart onyx.service` runs `bootstrap-env.sh` as an `ExecStartPre`, which rebuilds `.env` from two sources and overwrites the old file:

1. **`deployment/docker_compose/env.config`** — the durable template for all non-secret settings. Put ordinary env vars here (e.g. `LLM_SOCKET_READ_TIMEOUT=500`).
2. **AWS SSM parameters under `/onyx/prod/secrets/`** — secrets, fetched with decryption and appended. On a key collision, the SSM value wins over `env.config`.

So the procedure for any env change is:

```bash
cd /home/ec2-user/onyx/deployment/docker_compose
echo "MY_SETTING=value" >> env.config      # non-secret settings
sudo systemctl restart onyx.service        # regenerates .env + recreates changed containers
```

Verify it reached the running container (not just the file):

```bash
grep MY_SETTING .env
docker exec onyx-stack-api_server-1 env | grep MY_SETTING
```

Notes:
- Secrets go in SSM (`aws ssm put-parameter --name /onyx/prod/secrets/MY_SECRET ...`), not `env.config`. If the EC2 instance role cannot *write* SSM, put-parameter must run from an admin credential (FLI's role can write, as of 2026-12-10); if that's blocked, a non-secret-sensitive value can live in `env.config` (chmod 600) as a fallback.
- A plain `docker compose restart` does not re-read `.env` — containers must be recreated, which the systemd unit's `up -d` does automatically when the env differs.
- This bit us on 2026-08-03: `LLM_SOCKET_READ_TIMEOUT=500` appended to `.env` silently vanished on restart and the container kept running with the 60s default.

---

## Deploying a new build to a tunnel box (FLI)

Everything above the previous section describes the older build-on-the-box setup. A tunnel box (`onyx.service`, project `onyx-stack`, `docker-compose.prod-tunnel.yml`) runs images that CI builds, and never builds on the box.

Since 2026-12-10 FLI's `env.config` names a fixed `sha-<commit>` tag for `IMAGE_TAG` and the three `ONYX_*_IMAGE` values. A push to `main` builds new images but does not change what FLI runs. To deploy:

1. Push `main` and wait for the "build-images" workflow to finish. The new tag is `sha-` plus the first seven characters of the pushed commit.
2. On the box as `ec2-user`, back up the database, pull the code and name the new tag:

   ```bash
   docker exec onyx-stack-relational_db-1 pg_dump -U postgres -Fc postgres > ~/onyx-pre-deploy-$(date +%F-%H%M).dump
   cd /home/ec2-user/onyx && git pull origin main
   cd deployment/docker_compose
   NEW=sha-xxxxxxx
   sed -i -E "s/^IMAGE_TAG=.*/IMAGE_TAG=$NEW/; s#^(ONYX_(BACKEND|WEB_SERVER|MODEL_SERVER)_IMAGE=[^:]+):.*#\1:$NEW#" env.config
   grep -E '^(IMAGE_TAG|ONYX_.*_IMAGE)=' env.config
   ```

3. Pull the images, then recreate the containers that changed:

   ```bash
   ./bootstrap-env.sh
   docker compose -f docker-compose.prod-tunnel.yml -p onyx-stack pull
   docker compose -f docker-compose.prod-tunnel.yml -p onyx-stack up -d --no-build
   docker restart onyx-stack-nginx-1
   ```

   `up` leaves Redis running, so users stay signed in. Use `sudo systemctl restart onyx.service` instead when the pull changed the compose file's services; that restarts everything and signs everyone out.

4. Check `docker compose ... ps`, `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/api/health` (200) and the site.

To go back, set the previous tag in `env.config` and repeat step 3. If the new build ran database migrations, the old build also needs the dump restored.

Steps 2 to 4 were run this way on the Wrenly test box on 2026-12-10 (`staging-sha-b4afcc0`): healthy after about a minute, and a signed-in browser session stayed signed in.

### Trying a build on the Wrenly test box first

Wrenly follows the `staging` branch: its `env.config` names the floating `:staging` tag. Push the commit to `staging` (`git push origin main:staging`), wait for the "build-images" workflow, then on the box run `git pull origin staging` and step 3. While the test mail server is in use there, add `-f docker-compose.test-mail.yml` to both `docker compose` commands, or the recreated API and background containers lose the test CA bundle and the test IMAP connector fails. Push `main` after the check passes.

---

## Upgrading a tunnel box past the Vespa removal

Applies to boxes that run `docker-compose.prod-tunnel.yml` through `onyx.service` (project `onyx-stack`). Upstream removed Vespa. The backend now talks to OpenSearch only, and the tunnel compose starts an `opensearch` service in place of the Vespa `index` service.

The upgrade has two stages, so that the search index is copied instead of rebuilt:

- **Stage 1, on the old build:** start OpenSearch next to Vespa and let the old build copy every chunk across.
- **Stage 2:** switch to the new code and images. Vespa goes away, and OpenSearch already holds the index.

Do not skip stage 1. The new build cannot read Vespa, and it drops the tables that track the copy. A plain re-index does not reliably refill an empty index: unchanged documents are skipped, and text sent through the ingestion API exists only in the index.

This was rehearsed on the Wrenly box on 2026-12-09 (4,793 documents, 8,139 chunks). OpenSearch was ready in about 35 seconds, the copy took under a minute once its task ran, and the stage 2 restart took 98 seconds until `/api/health` answered.

### Before you start

1. **Pin the images.** `onyx.service` pulls the images on every start. If `env.config` names `:latest`, a restart after `main` has been pushed puts the new backend on the old compose file. Set `IMAGE_TAG` and the three `ONYX_*_IMAGE` values in `env.config` to the build the box runs now (for example `sha-8eb4fca`). Do this before `main` is pushed. No restart is needed.

2. **Check memory.** For a few minutes both engines run at once. OpenSearch takes about 2.7 GB from the start. `free -h` must show at least 3.5 GB under `available`. If it does not, add temporary swap first:

   ```bash
   sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
   # After stage 2: sudo swapoff /swapfile && sudo rm /swapfile
   ```

3. **Set the host sysctl.** OpenSearch needs `vm.max_map_count` of 262144 or more. The compose file does not set it.

   ```bash
   sysctl vm.max_map_count
   # Only if the value is below 262144:
   echo 'vm.max_map_count=262144' | sudo tee /etc/sysctl.d/99-opensearch.conf
   sudo sysctl --system
   ```

4. **Create the SSM parameter.** Run it on the box if its role may write SSM (FLI's can, as of 2026-12-10), otherwise as an admin. Use the same region and type as the other parameters under the prefix. Add `--key-id <alias>` to use their key; without it the parameter is encrypted with the account's default SSM key, which is how FLI's was created.

   ```bash
   aws ssm put-parameter --region us-east-2 --type SecureString \
     --name /onyx/prod/secrets/OPENSEARCH_ADMIN_PASSWORD --value '<password>'
   ```

   Then check that the box can read every parameter under the prefix. `bootstrap-env.sh` reads them in one call, and it runs before every service start, so one unreadable parameter stops the stack from starting. This prints names only:

   ```bash
   aws ssm get-parameters-by-path --region us-east-2 --path /onyx/prod/secrets \
     --with-decryption --query 'Parameters[].Name' --output text | tr '\t' '\n'
   ```

   - The password needs 8 or more characters, with an uppercase letter, a lowercase letter, a digit and a special character. OpenSearch does not start with a weaker one.
   - Create it before the first start. OpenSearch reads the password only when its data volume is empty. A later change of the parameter does not change the password, and the backend can then no longer log in.

5. **Back up Postgres.**

   ```bash
   docker exec onyx-stack-relational_db-1 pg_dump -U postgres -Fc postgres > ~/onyx-pre-opensearch-$(date +%F).dump
   ls -lh ~/onyx-pre-opensearch-*.dump    # must not be empty
   ```

### Stage 1: copy the index (old build keeps running)

Keep this stage short, and do not change connector access or document sets while it runs.

1. **Get the override file without changing the checkout.**

   ```bash
   cd /home/ec2-user/onyx
   git fetch origin main
   git show origin/main:deployment/docker_compose/docker-compose.vespa-migration.yml \
     > deployment/docker_compose/docker-compose.vespa-migration.yml
   ```

2. **Regenerate `.env` and start OpenSearch with dual-write on.** Use `docker compose up`, not `systemctl restart`. Users stay signed in. If the image tags in `env.config` are the ones the stack was started with, only `api_server` and `background` are recreated. If you have just pinned them (`:latest` to `:sha-...`), the web and model servers are recreated too, so allow two to three minutes and pull the pinned tags beforehand.

   ```bash
   cd /home/ec2-user/onyx/deployment/docker_compose
   ./bootstrap-env.sh
   grep -c '^OPENSEARCH_ADMIN_PASSWORD=' .env     # 1
   docker compose -f docker-compose.prod-tunnel.yml -f docker-compose.vespa-migration.yml -p onyx-stack up -d --no-build
   ```

   The API server log shows `Document index VespaIndexPair setup complete` and then `Document index OpenSearchIndexPair setup complete`.

   If the site answers `502 Bad Gateway` after the API server is healthy, run `docker restart onyx-stack-nginx-1`. This command recreates the API and web containers, and nginx can keep the address of an old one.

3. **Wait for the copy.** A background task runs every 2 minutes. Run this until `migration_completed_at` has a value:

   ```bash
   docker exec onyx-stack-relational_db-1 psql -U postgres -d postgres -c \
     "SELECT migration_completed_at, total_chunks_migrated, total_chunks_errored, approx_chunk_count_in_vespa FROM opensearch_tenant_migration_record;"
   ```

   It returns 0 rows until the task's first run, a few minutes after the containers start. If it is still empty after 5 minutes, check that the override was applied (`docker exec onyx-stack-background-1 env | grep ENABLE_OPENSEARCH_INDEXING_FOR_ONYX` prints `true`) and look for `Starting chunk-level migration` in `/var/log/celery_worker_light.log` inside the `background` container. `approx_chunk_count_in_vespa` is an exact count taken from Vespa.

4. **Check the counts.** All three numbers must match, and `total_chunks_errored` must be 0. Run these before stage 2, because stage 2 drops the tracking table.

   ```bash
   # Chunks Postgres expects. Only COMPLETED user files count: a FAILED one can
   # keep a chunk_count although it never reached the index (FLI had 16 such
   # files, 76 chunks).
   docker exec onyx-stack-relational_db-1 psql -U postgres -d postgres -Atc \
     "SELECT (SELECT coalesce(sum(chunk_count),0) FROM document) + (SELECT coalesce(sum(chunk_count),0) FROM user_file WHERE status = 'COMPLETED');"
   # Chunks in OpenSearch (the index is the search_settings row with status PRESENT)
   docker exec onyx-stack-opensearch-1 sh -c \
     'curl -sk -u "admin:$OPENSEARCH_INITIAL_ADMIN_PASSWORD" "https://localhost:9200/_cat/indices?h=index,docs.count" | grep -v "^\."'
   ```

   If the Postgres number differs, compare per document. This lists how many documents and chunks are on one side only, and removes its temporary files:

   ```bash
   docker exec onyx-stack-opensearch-1 sh -c 'curl -sk -u "admin:$OPENSEARCH_INITIAL_ADMIN_PASSWORD" -H "Content-Type: application/json" "https://localhost:9200/danswer_chunk_*/_search" -d "{\"size\":0,\"track_total_hits\":true,\"aggs\":{\"d\":{\"terms\":{\"field\":\"document_id\",\"size\":50000}}}}"' > /tmp/os.json
   jq -r '.aggregations.d.buckets[] | [.key, .doc_count] | @tsv' /tmp/os.json | sort > /tmp/os.tsv
   docker exec onyx-stack-relational_db-1 psql -U postgres -d postgres -AtF $'\t' -c "SELECT id, chunk_count FROM document WHERE coalesce(chunk_count,0) > 0 UNION ALL SELECT id::text, chunk_count FROM user_file WHERE coalesce(chunk_count,0) > 0" | sort > /tmp/pg.tsv
   awk -F'\t' 'NR==FNR{os[$1]=$2; next} {pg[$1]=$2} END{for(k in pg){ if(!(k in os)){m++; mc+=pg[k]} else if (os[k]!=pg[k]){d++; dc+=pg[k]-os[k]} } for(k in os) if(!(k in pg)){e++; ec+=os[k]} printf "in Postgres only: %d docs, %d chunks\nin both, counts differ: %d docs, net %d chunks\nin OpenSearch only: %d docs, %d chunks\n", m, mc, d, dc, e, ec}' /tmp/os.tsv /tmp/pg.tsv
   rm -f /tmp/os.json /tmp/os.tsv /tmp/pg.tsv
   ```

   Documents in Postgres only were not in Vespa either (on FLI, FAILED user files), so nothing is lost. Anything in OpenSearch only, or a count that differs, needs a look before stage 2.

5. **Optional: search from OpenSearch on the old build.** Signed in as an admin, run this in the browser console, then ask a question that needs internal search:

   ```js
   await fetch('/api/admin/opensearch-migration/retrieval', {method: 'PUT',
     headers: {'Content-Type': 'application/json'},
     body: JSON.stringify({enable_opensearch_retrieval: true})}).then(r => r.json())
   ```

To back out of stage 1, start the stack again without the override file (`docker compose -f docker-compose.prod-tunnel.yml -p onyx-stack up -d --no-build --remove-orphans`). Vespa was never touched.

### Stage 2: switch to the new build

1. **Pull the code and name the new images.**

   ```bash
   cd /home/ec2-user/onyx
   rm -f deployment/docker_compose/docker-compose.vespa-migration.yml
   git pull origin main
   ```

   Remove the stage 1 copy of the override file first. It is untracked, `main` tracks the same path, and git refuses to pull over an untracked file even when the contents are identical. The running containers do not need the file, and the pull puts it back.

   Set `IMAGE_TAG` and the three `ONYX_*_IMAGE` values in `env.config` to the new build (`latest`, or better its `sha-<commit>` tag). No OpenSearch setting is needed. Telemetry is off by default (`DISABLE_TELEMETRY=true` in the compose file).

2. **Pull the images first.** This keeps the restart short. The unit's start timeout is 10 minutes.

   ```bash
   cd /home/ec2-user/onyx/deployment/docker_compose
   ./bootstrap-env.sh
   docker compose -f docker-compose.prod-tunnel.yml -p onyx-stack pull
   ```

3. **Restart.**

   ```bash
   sudo systemctl restart onyx.service
   ```

   - The stop step prints `Network onyx-stack_default Resource is still in use`. That is the old Vespa container. The start step then removes it.
   - Everyone is signed out, as with any full restart: sessions live in Redis, which keeps nothing on disk.

4. **Check.**

   ```bash
   cd /home/ec2-user/onyx/deployment/docker_compose
   docker compose -f docker-compose.prod-tunnel.yml -p onyx-stack ps     # opensearch is up, no index service
   docker exec onyx-stack-relational_db-1 psql -U postgres -d postgres -Atc "SELECT version_num FROM alembic_version;"
   docker exec onyx-stack-api_server-1 env | grep -E '^(OPENSEARCH_HOST|DISABLE_TELEMETRY|ONYX_VERSION)='
   docker exec onyx-stack-opensearch-1 sh -c 'curl -sk -u "admin:$OPENSEARCH_INITIAL_ADMIN_PASSWORD" "https://localhost:9200/_cat/indices?h=index,docs.count" | grep -v "^\."'
   docker logs onyx-stack-api_server-1 2>&1 | grep -E "Running upgrade|setup complete|startup complete|ERROR" | tail -20
   free -h
   ```

   - The chunk count is the same as at the end of stage 1.
   - The API server log shows the migrations and then `Application startup complete`.
   - `ERROR ... 404: Not Found` lines are expected: the web app asks for enterprise routes this build does not have (`/enterprise-settings`, `/license`, billing). List the paths with `docker logs onyx-stack-api_server-1 2>&1 | grep -E '" 404' | sed -E 's/.*"([A-Z]+) ([^ ?"]+)[^"]*" 404.*/\1 \2/' | sort | uniq -c | sort -rn | head`.
   - The site loads through the tunnel, and a question that needs internal search returns cited sources.
   - A file uploaded to a project is answered from, with a citation. Attach it through a project, not to the message: a file attached to a message can be read without the index.

Known after the upgrade:

- Agents limited to particular Notion folders may miss documents until the connector next re-indexes them. The copy does not carry the folder ancestry. Document sets are not affected.
- The background log shows `cleanup_idle_sandboxes ... Failed to load Kubernetes configuration` once a minute. It is the same on upstream and on the previous build, and it affects nothing on a compose box.

To back out of stage 2: put the old commit and image tags back, restore the Postgres dump, and restart. The old volume `onyx-stack_vespa_volume` is no longer mounted, but nothing deletes it. Keep it until the new build has run for a while, then remove it by hand (`docker volume rm onyx-stack_vespa_volume`).

---

## Troubleshooting

### "Backend unavailable" or 502 errors after deploy

**Cause:** Nginx is still pointing to a stale container IP.

**Fix:**

```bash
docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx
```

### Container IP mismatch after rebuild

Same root cause as above. Whenever Docker recreates a container, it may assign a new internal IP. Nginx resolves service names to IPs at startup and caches them.

**Fix:** Restart nginx (see above).

### Redirect loops

**Cause:** Stale cookies or cached redirects, sometimes combined with nginx holding stale IPs.

**Fix:**
1. Restart nginx.
2. Clear browser cookies for the site (or use an incognito window).
3. If the issue persists, check nginx logs for clues:

```bash
docker compose -f deployment/docker_compose/docker-compose.prod.yml logs nginx --tail=200
```

### Checking logs for each service

```bash
# Live tail (Ctrl+C to stop)
docker compose -f deployment/docker_compose/docker-compose.prod.yml logs -f <service_name> --tail=100

# Common services to check:
#   api_server    - backend API
#   background    - background workers / tasks
#   web_server    - Next.js frontend
#   nginx         - reverse proxy
#   relational_db - PostgreSQL
```

### Running SQL against the database

Exec into the PostgreSQL container and open psql:

```bash
docker exec -it onyx-local-relational_db-1 psql -U postgres -d postgres
```

If the container name differs, find it first:

```bash
docker ps --filter "name=relational_db" --format "{{.Names}}"
```

Then use that name with `docker exec -it <name> psql -U postgres -d postgres`.

Useful queries:

```sql
-- List all tables
\dt

-- Check alembic migration version
SELECT * FROM alembic_version;

-- Exit psql
\q
```

### Docker buildx version issue

**Symptom:** Build fails with errors related to `docker buildx` or the builder not being found.

**Fix:** Ensure the buildx plugin is installed and the default builder is set:

```bash
# Check current buildx version
docker buildx version

# If outdated (needs 0.17.0+ for Docker Compose v5), update it:
# For ARM64 (m7g instances):
sudo curl -L https://github.com/docker/buildx/releases/download/v0.21.1/buildx-v0.21.1.linux-arm64 -o /usr/libexec/docker/cli-plugins/docker-buildx
sudo chmod +x /usr/libexec/docker/cli-plugins/docker-buildx

# For x86_64 instances:
# sudo curl -L https://github.com/docker/buildx/releases/download/v0.21.1/buildx-v0.21.1.linux-amd64 -o /usr/libexec/docker/cli-plugins/docker-buildx
# sudo chmod +x /usr/libexec/docker/cli-plugins/docker-buildx

# Verify
docker buildx version
```

### Container won't start / port conflicts

```bash
# See what is using a port
docker ps --format "table {{.Names}}\t{{.Ports}}"

# Force remove a stuck container
docker compose -f deployment/docker_compose/docker-compose.prod.yml rm -f <service_name>

# Then bring it back up
docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build <service_name>
docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx
```

---

## Summary Checklist

```
[ ] Code committed and pushed to origin/main
[ ] SSH into EC2
[ ] git pull origin main
[ ] docker compose up -d --build --force-recreate <services>
[ ] docker compose restart nginx    <-- DO NOT SKIP
[ ] Verify site loads in browser
[ ] Check logs if anything looks off
```
