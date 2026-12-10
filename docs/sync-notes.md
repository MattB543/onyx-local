# Sync Notes — 2026-07-29 upstream sync (774 commits behind at start)

Rolling per-batch learnings for the sync from merge-base `c424edb511` toward `upstream/main`.
Fold stable patterns into `docs/git-sync-playbook.md` after the sync completes.

## Batch 1 — ec84e6efb1 (2026-07-29, 122 commits, 774→652 behind)

- Conflicts: 9 (8 content + 1 modify/delete). New files not in the recurring table:
  - `backend/onyx/onyxbot/slack/icons.py` — upstream replaced the if-chain with a
    `_SOURCE_IMAGE_FILENAMES: Mapping[DocumentSource, str]` dict + bare subscript
    (returns `str`, raises `KeyError` on unmapped sources). Fork-added
    `DocumentSource` members (GOOGLE_CALENDAR) must be added to the dict AND have
    their PNG in the new `web/public/slackbot-source-icons/` directory.
  - `backend/onyx/connectors/google_utils/resources.py` — upstream factored
    impersonation into `get_impersonated_creds()`; our Calendar service extends the
    return union. Both sides keep touching this file — expect re-conflicts.
  - `web/src/components/settings/lib.ts` — deleted upstream; live path is
    `web/src/lib/settings/svcSS.ts`. Our 404-tolerance guards were ported there
    (status !== 404 on enterprise-settings and analytics-script fetches).
    `SettingsError` enum is dead — dropped.
- Deviations from playbook defaults: none. Alembic heads merged per-batch
  (revision `f75baf85603b`) rather than deferred to post-sync.
- New upstream patterns:
  - `SECRET` → `USER_AUTH_SECRET` rename landed (app_configs, helm, env.template).
    Confirm prod `.env` uses the new name before next deploy.
  - `@onyx-ai/shared` / `@onyx-ai/opal` are workspace packages resolved through
    built `dist/`, not source. Verifying in a bare worktree needs real
    `node_modules` (or a tsconfig paths override to `lib/shared/src`), else tsc
    emits hundreds of phantom `ButtonProps` errors against a stale dist.
  - `web/package.json` changed (added highlightjs-sap-abap, dropped
    react-loader-spinner, several bumps) — reinstall deps before `next build`.
  - Fork-only `web/eslint.config.mjs` (import-x plugin, tseslint strict) means our
    eslint-disable comments conflict with upstream blank lines — recurring cosmetic
    conflict class.
- Orchestration learnings:
  - Agent worktrees branch from the session-start snapshot, NOT current main. If
    main has newer commits, `--ff-only` merge-back fails. Fix: each worktree
    agent's FIRST command is `git merge --ff-only main`; the orchestrator must
    also not commit to main while an implementation worktree is active.
    (Batch 1 recovered via: reset main to worktree branch, cherry-pick main's
    extra commits back on top — overlap was 2 files, clean.)
  - `scripts/sync-verify.sh` treated rc 2 as SKIP, but `tsc` exits 2 on type
    errors — a failing typecheck read as SKIP/0-failed. Fixed on main after
    batch 1.
  - Broken pyenv shim: bare `python` fails on this box; use `.venv/Scripts/python.exe`
    (sync-verify.sh does this via `$REPO_ROOT/.venv`).
- Codex sanity check: FAIL → fixed on main (ae5470d65f). Two findings:
  1. (blocker) The resources.py blend dropped upstream's `# ty: ignore[invalid-return-type]`
     comments on the five service getters — would fail upstream's `ty check` CI.
     Restored on all five (incl. our `get_calendar_service`). Lesson: when blending,
     preserve upstream's type-suppression comments even if the code reformats.
  2. (minor) GOOGLE_CALENDAR icon mapped to `Google.png`, but the Slack icon base URL
     serves from upstream's repo (raw.githubusercontent.com/onyx-dot-app/onyx/main),
     which has no Google.png → 404 in Slack. Remapped to upstream-hosted
     `GoogleDrive.png`. Fork-only sources must map to upstream-hosted filenames.
  Also from Codex: focused backend tests 125/125 pass; no leftover markers; alembic
  merge migration verified pure.

## Batch 2 — c86993bcd2 (2026-07-29, 1 commit isolated: refresh-pages/ → views/ rename, 652→651 behind)

- Conflicts: 30, ALL benign "CONFLICT (file location)" advisories — git's directory-rename
  detection auto-moved all 108 files (incl. our 30 fork-only CRM files) to `web/src/views/`
  with correct content. Resolution was a single `git add web/src/views/`. NO `git mv` needed —
  running one would have corrupted the index. Zero content conflicts.
- Also renamed: `web/src/ee/refresh-pages/` → `web/src/ee/views/` (no fork files there).
  `web/src/refresh-components/` NOT renamed — stays.
- Fork-side work: `@/refresh-pages/` → `@/views/` rewrites in 18 files (~65 occurrences:
  7 CRM route shims, 1 test, 10 self-references in moved files), jest.config.js testMatch
  globs (upstream FORGOT these — 4 suites incl. upstream's own InviteOnlyCard.test.tsx
  would have silently stopped running), e2e comment, 3 fork docs.
- Deviations from playbook defaults: none.
- Verification on main: jest 5 suites / 34 tests pass (suites confirmed executing);
  tsc 0 errors after `bun run build` in `web/lib/shared` (stale-dist phantom errors
  otherwise — 495 ButtonProps errors from a Jun 21 dist; rebuild before trusting tsc).
- Codex sanity check: PASS (all 30 fork files byte-preserved, route shims valid,
  jest globs verified, refresh-components intact, EE relocation counts match).

## Batch 3 — 11554205b8 (2026-07-29, 150 commits, 651→501 behind)

- Conflicts: 8 (4 content, 3 modify/delete, 1 rename+content). New files not in the
  recurring table:
  - `backend/onyx/db/chat.py` — looked like keep-ours but was dead reformatting;
    upstream's last-activity retention query (47475038f0) taken.
  - `web/src/lib/projects/svc.ts` + NEW `types.ts` — upstream extracted types; our
    `ProjectFile.attachment_source`/`index_for_later` fields ported into types.ts
    (TWO-file fix; marker-only resolution would silently break 6 consumer files).
  - `web/src/lib/userSS.ts` — deleted upstream, split into `web/src/lib/auth/svcSS.ts`
    + `auth/types.ts`. Our auth-type hardening (AUTH_TYPE_VALUES, resolveAuthType,
    buildFallbackAuthTypeMetadata, try/catch getAuthTypeMetadataSS) ported into
    auth/svcSS.ts. Future auth edits go there.
  - `web/src/components/MultiSelectDropdown.tsx` — deleted; react-select removed
    from package.json entirely. Do not resurrect.
  - `backend/ee/onyx/server/oauth/google_drive.py` — KEEP OURS (scope-sync via
    GOOGLE_SCOPES); upstream's only delta was a docs-URL comment.
- Deviations from playbook defaults: none. Alembic merge migration `fb9bb92cc072`
  (parents f75baf85603b + 2e0b2b146de1). Upstream added UserUsage/ModelCostOverride
  models+migration (no consumers yet — code lands in a later batch).
- New upstream patterns:
  - Span-replacement gotcha: when both conflict sides share a trailing suffix, git
    parks that suffix AFTER the last >>>>>>> marker — inspect ~5 lines past the
    marker before whole-span replacements (models.py near-miss).
  - Large web refactor: lib/user.ts→lib/users/svc.ts, hooks/useCurrentUser→
    lib/users/hooks.ts, lib/hooks/useProjects→lib/projects/hooks.ts,
    app/app/services/fileUtils→lib/projects/utils.ts. No fork dangling imports.
  - Stale `.next/` build artifacts caused 4 phantom tsc errors after upstream
    deleted routes (craft/v1/skills/manage) — `rm -rf web/.next` before trusting tsc.
  - Alembic DOES run from a worktree using the main checkout's venv python.
- Verification on main: sync-verify --batch all 7 PASS (tsc 0 after bun install +
  lib/shared rebuild + .next clear; CRM jest 34/34; backend custom suites green).
- Codex sanity check: PASS (models.py blend verified, chat retention AST-equivalent,
  auth fallback faithful, email triggers intact, alembic parents correct).

## Batch 4 — d318c47220 (2026-07-29, 49 commits, 501→452 behind)

- Conflicts: 10. Dominant theme: upstream's Google-credential architecture rewrite
  (07c235d978, 0aec0aa8f9, 12b6de9bdb) — app creds moved from KV store onto the
  credential row (`DB_CREDENTIALS_DICT_APP_CREDENTIAL_KEY`), 18 admin endpoints and
  6 google_kv.py functions deleted, `get_auth_url` +2 params, `build_service_account_creds`
  takes the key directly.
- DECISION (Option A, taken): ported our Google Calendar connector to the row-based
  flow instead of keeping a fork-local KV island. Frontend gcalendar pages rewritten
  from the merged gdrive equivalents (single-section auth UI, −~490 lines);
  `setupGoogleCalendarOAuth` now sends `google_app_credential` in credential_json;
  calendar service-account endpoint mirrors gdrive's. Existing prod Calendar
  credentials keep working (client id/secret ride in the stored token blob via
  upstream's `_app_cred_on_row` fallback; service-account keys already lived in
  credential_json). Old KV rows `google_calendar_*` are orphaned/harmless.
  USER-VISIBLE: Calendar admin setup UI is now the one-section flow (release note).
- Silent-break traps (no conflict markers): upstream's import deletions auto-merged
  while our code using them sat inside a conflict hunk (NameError trap); two
  signature changes broke auto-merged fork call sites (`get_auth_url` in our
  calendar authorize route, `build_service_account_creds` in our SA endpoint).
  Both fixed. LESSON: after big-deletion batches run RUFF, not just ast.parse —
  it also caught a leftover unused `current_admin_user` import.
- Cheap assertion for take-theirs-wholesale files: `git diff <upstream-sha> -- <file>`
  should be empty (credential.py verified byte-identical).
- Our batch-3 auth hardening in web/src/lib/auth/svcSS.ts survived upstream's
  requireAuth/requireAdminAuth move into the same file (import-union blend only).
- Alembic merge migration `a1c7d4e90b62` (parents fb9bb92cc072 + 8c8ff08f8035).
- DEPLOY FLAGS:
  1. Upstream migration `1fc2904131a3` (sso_provider seed) calls
     `encrypt_string_to_bytes` AT MIGRATION TIME — with our KMS envelope encryption,
     prod `alembic upgrade` needs KMS/SSM reachable IF the SAML/OIDC env-seed path
     fires (AUTH_TYPE=saml/oidc env config present with no existing row).
  2. Upstream switched model-server entrypoint to `python -m model_server` and
     dropped the DISABLE_MODEL_SERVER shell wrapper from compose — check whether
     the prod overlay still sets DISABLE_MODEL_SERVER (now a no-op).
- Verification on main: sync-verify --batch all 7 PASS.

- Codex sanity check (batch 4): 1 minor, no blockers. Finding: rewritten Calendar
  OAuth no longer sets GOOGLE_CALENDAR_AUTH_IS_ADMIN_COOKIE_NAME, so admins land on
  /user/connectors after OAuth. INVESTIGATED: upstream removed the cookie setters
  for ALL THREE Google connectors in this refactor — the callback route's cookie
  check is dead code upstream too; gmail/gdrive behave identically. DECISION:
  accept upstream parity, no fork-only fix (3-line patch possible later if the
  admin redirect is missed). Everything else PASS: payloads/scopes/API paths
  consistent, fork features intact, alembic verified.

## Batch 5 — 2ffae2fe02 (2026-07-29, 1 commit isolated: encrypted-KV table, 452→451 behind)

- Conflicts: only 2 (google_kv.py imports; store.py store()). The feared KMS collision
  was a NON-EVENT: upstream's new `encrypted_key_value_store.value` is an
  EncryptedJson column, which already routes through our KMS envelope primitives —
  zero changes to utils/encryption.py. Upstream's migration f6b0949ea33d is a pure
  SQL ciphertext copy (NO crypto at migration time, no KMS/SSM needed for alembic).
- Fork work: PgRedisKVStore.store() encrypt flag dropped (upstream shape taken);
  Unstructured API key relocated to encrypted_kv_store ({"value":...} wrap +
  unwrap_str) — ATOMIC with the store() change; ~10 fork regression tests
  retired/reframed; new structural test (test_encrypted_kv_no_cache.py, AST-based)
  locks "encrypted store has no cache path". load()'s encrypted_value fallback KEPT
  for pre-migration rows.
- LATENT FORK BUG FOUND: old encrypt=True write path for the Unstructured key
  raised TypeError (EncryptedJson requires dict, we passed str) — masked by an
  over-mocked test. Fixed by the relocation; no data migration needed (no valid
  row can exist). Deliberate contract call: delete_unstructured_api_key still
  PROPAGATES KvKeyNotFoundError (matches pre-existing endpoint behavior).
- Upstream bonus: 1h TTL + one-time-use on Google OAuth handshake state fixes the
  unbounded-CSRF-state regression our KMS commit had introduced. In-flight OAuth
  handshakes break across the deploy (restart flow; release note).
- DEPLOY FLAGS: (1) post-deploy, re-enter Unstructured API key in admin if used;
  (2) run reencrypt_secret_values.py dry-run post-deploy (auto-covers new table);
  (3) telemetry customer_uuid may regenerate if prod row was plaintext-only —
  precheck: SELECT key, value IS NOT NULL, encrypted_value IS NOT NULL FROM
  key_value_store WHERE key IN ('customer_uuid','instance_domain');
  (4) future upstream DROP COLUMN encrypted_value must remove our load() fallback
  + its test in the same change.
- Alembic merge migration c3b81de70f45 (parents a1c7d4e90b62 + f6b0949ea33d).
- Verification: worktree pytest 27/27 (KV + unstructured + google credential
  storage), ruff clean; main sync-verify --batch all 7 PASS.
- Codex sanity check: pending (batch qualifies as security-sensitive; per user
  policy Codex now runs ONLY on risky batches — mechanical batches skip it).
- Codex batch 5 verdict: BLOCKER (existing Unstructured API keys not migrated).
  Adjudication: partially right. Our fork's encrypt=True write path was broken
  post-KMS (TypeError), so no KMS-era row exists — but a PRE-KMS row (bare string,
  legacy Fernet/AES-CBC ciphertext readable via our decrypt fallback chain) could
  exist and would have been silently orphaned. Fixed on main: lazy read-repair in
  get_unstructured_api_key() (fallback to legacy kv row, migrate forward on first
  read, tolerate str or dict shapes). Codex's suggested pure-SQL ciphertext copy
  would have been WRONG — the legacy plaintext is a bare JSON string, not
  {"value": ...}; a byte copy would produce unwrap_str failures. All other
  security invariants independently verified by Codex: KMS files byte-unchanged,
  no secret writer on the cached path, handshake hardening + Calendar intact.

## Batch 6 — 9cdc575958 (2026-07-29, 150 commits, 451→301 behind)

- Conflicts: 14 (11 content, 3 modify/delete). Highlights:
  - Dockerfile.model_server TRAP: upstream moved installs into /app/.venv; keep-ours
    (--system) would ship an image with an empty venv. Blend = theirs' --python flag
    minus --require-hashes.
  - backend/onyx/utils/encryption.py: upstream added restore_masked_credentials
    (HARD BOOT DEP via sso_admin_router) — appended to our KMS module verbatim;
    kept our input_str spelling (upstream has intput_str typo; body uses ours).
  - web/src/lib/auth/svcSS.ts: hand-blended again (3rd batch in a row touching it);
    our fallback architecture + upstream's password-policy fields + sso_providers
    mapping; AuthType now imported from @/lib/auth/types NOT constants.
  - EmailPasswordForm/SignInButton moved into web/src/lib/auth/components.tsx;
    our type="email" ported. components/credentials/* moved to lib/credentials/*.
  - AppSidebar: upstream dropped wrapper div; crmButton re-inserted.
- Out-of-marker trap: @/hooks/useToast + ToastProvider moved into @opal/layouts —
  4 fork files (gcalendar Credential, CreateContactModal, CrmContactDetailPage,
  CrmOrganizationDetailPage) silently broken by auto-merge; fixed.
- ENVIRONMENT: upstream added readerwriterlock dep (installed into .venv);
  requirements/default.txt now pulls audioop-lts (Python>=3.13) — venv is 3.11.
  POST-SYNC TASK: check upstream's target Python + rebuild venv accordingly.
- ruff format --check fails repo-wide pre-existing (format vs lint); ruff CHECK is
  the gate. CRLF on disk — Python-script edits with \n patterns silently no-op.
- Alembic merge migration (parents c3b81de70f45 + b7e9a3c1d2f4) → head e4f7a2b91c08.
- Verification: worktree pytest 46/46 (KMS/ee/config/KV); main sync-verify --batch
  7/7 PASS after installing readerwriterlock.
- Codex batch 6 (focused review of 4 hand-blends): PASS — restore_masked_credentials
  composes with fork masking (no MASK_PREFIX dependency), svcSS mapping verified,
  Dockerfile venv coherent, tsc passed.

## Batch 7 — 4fe09b28d7 (2026-07-29, 64 commits, 301→237 behind)

- Conflicts: 5. Big theme: upstream REMOVED the AuthType enum + legacy
  single-provider SSO (9a9ad1e101, 577342f5cc, fa0287e2d2). svcSS.ts became a
  shape migration (AuthTypeMetadata: multiTenant replaces authType/autoRedirect);
  fork keeps only the never-throw fallback wrapper — file should be quieter now.
  AUTH_TYPE in docker-compose.prod-tunnel.yml is now inert/harmless.
- prompt-placeholder consolidation: handle_onyx_date_awareness deleted upstream;
  apply_prompt_placeholders gained our timezone kwarg (two-file fix:
  chat/prompt_utils.py + prompts/prompt_utils.py). Optional fork follow-up:
  thread timezone through process_prompt_template (4 llm_loop call sites) —
  NOT a regression, deferred.
- Out-of-marker trap: refresh-components/Modal + ConfirmationModalLayout moved
  into @opal/components / @opal/layouts — 6 fork CRM files silently broken;
  pure import swaps (APIs byte-identical).
- Known environmental failure: test_save_chat.py csv/TABULAR (Windows mimetypes
  registry) — already in the playbook's known-failures list; passes on Linux.
- Alembic merge migration f1a6d0c93b27 (parents e4f7a2b91c08 + 9cc89a7b96de).
- Verification: worktree pytest 514/515 (1 known env), ruff clean; main:
  sync-verify --batch 7/7 PASS, tsc 0 after bun install (45 new packages).
- Codex: skipped rename/format-class items; batch 6 focused review was PASS.

## Batch 8 — 46af76e98a + 9881c03822 (2026-07-29, 2 fmt commits isolated, 237→235 behind)

- Conflicts: 26, ALL pure import-block conflicts. Mechanical recipe worked:
  checkout --ours (semantic superset) → ruff --select I --fix + ruff format on
  the conflicted set, with upstream's new isort config (force-single-line and
  order-by-type removed) from the auto-merged pyproject.toml.
- Repo-wide fallout: the config change flagged 71 FORK-ONLY files (crm, custom
  jobs, calendar, ee encryption + tests) with I001 — import-sorted them too
  (--select I --fix only, NO repo-wide ruff format). New import style is
  multi-line-combined everywhere; future fork code should follow it.
- ruff format dirty-set shrank 70→63 files (strict subset — nothing newly
  dirtied). Pre-existing baseline issues noted: F811 duplicate
  TestGetBedrockAvailableModels in test_fetch_models_api.py (~line 1657) +
  12 F401s in alembic merge migrations — separate cleanup, not sync scope.
- embed_and_save.py will never be byte-identical to upstream (first-party
  resolution of `scripts` differs); ours is what repo-root ruff wants. Fine.
- No new migrations; single head f1a6d0c93b27 unchanged. Codex: skipped
  (mechanical batch, per policy).
- Verification: worktree pytest 181/181; main sync-verify --batch 7/7 PASS.

## Batch 9 — 4ea5da046c = upstream tip (2026-07-29, 235 commits, 235→0 behind. SYNC MERGE COMPLETE)

- Conflicts: 9. Key items:
  - chat_utils.py load_chat_file: upstream's lazy rewrite deleted the only call
    sites of fork-only chat_file_utils.py — fork fallback re-added under
    `if not user_file_id_str:` (raw uploads would have silently gotten
    token_count=0). ADD chat_file_utils.py to the recurring watch list.
  - Compose files are now GENERATED from docker-compose.template.yml
    (docker-compose-sync pre-commit hook; ods is a Go binary with no win32 wheel —
    hook no-ops locally but runs in CI). Our ONYX_VERSION args added to the
    template with `#!for prod,no-letsencrypt` scoping so the default variant and
    the embedded CLI copy (drift-tested) stay byte-identical. prod-tunnel.yml
    (fork-only) got `target: runtime` (dev stage is now the default last stage).
  - svcSS.ts: kept fork never-throw fallback + added REQUIRED passwordAuthEnabled
    (default true — otherwise password login vanishes when /auth/type hiccups).
  - env.prod.template: ours + upstream's commented legacy-SSO block. Env-based
    SSO deprecated, removal planned v4.5 — migrate prod to DB-backed SSO rows.
  - app_configs.py: upstream tenant-sharding block added (no-op unless
    ONYX_DB_SHARDS set). POSTGRES_HOSTS (ours) has zero consumers — candidate
    for removal.
- Alembic: final merge migration 563e4c5f4903 (parents f1a6d0c93b27 +
  f57f35403f6c); alembic_tenants separate single head b1c4e9d72f38 (multi-tenant
  only). NOTE: upstream migration 1e0a3e4226f7 calls encrypt_string_to_bytes at
  migration time — ONLY if llm_provider rows with provider='ollama_chat' exist.
  Pre-deploy check: SELECT id FROM llm_provider WHERE provider = 'ollama_chat';
  If rows exist, api_server needs KMS/SSM reachable at startup.
- DEPLOY FLAGS (batch 9 additions):
  - Runtime docker image lost curl/vim/nano/ps/psql (dev stage has them,
    published with -dev tag). Check prod runbooks/healthchecks that exec into
    api_server/background.
  - jest 29→30 + @types/jest 30, Storybook 8→10 (addon-essentials/blocks
    removed), oxfmt 0.59, ruff 0.16, dnd-kit sortable 8→10, azure blob deps new.
  - cryptography pin drift pre-existing: pyproject 46.0.5 vs requirements/uv.lock
    48.0.1 (Docker uses requirements → inert; reconcile later).
- Verification: worktree pytest 616/617 (1 known Windows env failure), ruff clean,
  all compose files parse + build blocks verified, rev-list vs upstream = 0.
- Codex batch 9 (final) verdict: PASS — all 9 resolutions verified, chat_utils
  token_count fallback flows correctly into ChatLoadedFile.lazy_loaded, compose
  scoping validated (default + embedded copies byte-identical), svcSS produces
  every required AuthTypeMetadata field on both paths, migration parents correct,
  all fork-feature spot-checks present.

## Batch 2026-08-03 — b87d5e1513 (single-batch, 80 commits)

- Conflicts: 0 (pure auto-merge; none of the recurring table files fired despite
  both sides touching llm_step/llm_loop/process_message — disjoint hunks)
- Deviations from playbook defaults: none. Stages 1-3 collapsed into one
  implementation agent (zero-conflict probe).
- Rode along with the sync: fork fix be0cc5db51 (explicit max_tokens for Claude
  models — Bedrock 4096-default truncation/EmptyLLMResponseError). Upstream
  954c514a7d + 374f2f1136 land MODEL_REFUSAL classification (closes the Opus 5
  refusal misdiagnosis; complements the max_tokens fix).
- New upstream patterns: 4 new migrations (heads merged in ebf99a6ad57e);
  Bifrost admin-selectable API mode (ad70f68e4c); license reclaim tasks (EE).
- Learnings:
  - Worktree base drift: the agent worktree branched 1 commit behind main and
    the "clean" merge silently dropped be0cc5db51 until the critical-file check
    caught it. Before merging in a worktree, assert
    `git merge-base --is-ancestor main HEAD`.
  - web/ has only bun.lock — `npm ci` fails; use `bun install --frozen-lockfile`.
  - test_litellm_monkey_patches.py::test_bridge_check_delegates_without_prefix
    fails on local venv (litellm 1.81.6 vs pin 1.93.0) — clears after venv
    rebuild; not merge damage.
- Codex sanity check: PASS (fix byte-intact, refusal integration coherent,
  25 targeted tests passed, alembic single head ebf99a6ad57e, imports OK).
  Noted stale playbook path: whitelabel logo now in web/src/lib/app/components.tsx
  (was refresh-components/Logo.tsx).

# Sync Notes — 2026-09-08 upstream sync (522 commits behind at start)

Merge-base `b87d5e1513` → `upstream/main` tip `5bf03a2c0f`. Backup branch
`pre-sync-backup-2026-09-08` (e1c7a8d161). Probe from start: N125=7, N150=11,
N200=18, N250=22, N350=23 (flat), N400=38, N450=49 (i18n extraction), N522=50.

## Batch 1 — 43e1bd4d6a (2026-09-08, 125 commits, 522→397 behind)

- Conflicts: 7 (exactly as probed). 1 fork-authored (`multi_llm.py`: Claude
  max_tokens be0cc5db51 + capacity backoff 6ea39ca4f0 vs upstream's Vertex
  stream-options rename 16a34b1fbd — blend; both sides verified present), 1
  semantic surprise (`web/next.config.js` — see deviations), 5 cosmetic
  take-theirs (`SandboxStatusIndicator.tsx`, `SearchUI.tsx`,
  `MCPAuthenticationModal.tsx`, `ChatUI.tsx`, `anonymous_chat.spec.ts`).
- Deviations from playbook defaults: `web/next.config.js` was assumed cosmetic
  but carries fork-only `allowedDevOrigins` (ngrok host) and `"mime"` in
  `transpilePackages` (4b17ea2b05). Promoted to the recurring table.
- New upstream patterns:
  - Cosmetic eslint-collision class: `SandboxStatusIndicator`, `SearchUI`,
    `MCPAuthenticationModal`, `ChatUI` all conflict solely because of fork
    commit b4a033ab62 (Feb 2026 eslint-disable / `memo` / `Record<string,never>`
    rewrites). Cheap signal: `git log --no-merges <merge-base>..main -- <file>`
    resolving to only b4a033ab62 ⇒ take theirs. Expect the same set again.
  - `/admin/settings` is now PATCH with partial-merge (#13266); fork
    `whitelabel_name` is env-forced on every `load_settings()` so unaffected.
  - EE extraction continues: `onyx/server/gateway/api.py` → `ee/...`, siblings
    (`models.py`, `configs.py`, `model_catalog.py`) stay CE. Watch for silently
    relocated sibling symbols in future batches.
  - alembic `merge heads` emits unused `op`/`sa` imports and the `black`
    post-write hook is broken in the venv (`Could not find entrypoint
    console_scripts.black`) — hand-clean each merge migration (ruff --fix +
    ruff format on the file). The 2026-08-03 migration `ebf99a6ad57e` carried 2
    F401s on main until this batch; fixed on main.
- Alembic merge migration `d03b8fbe9465` (parents a44c4ebac3d6 + ebf99a6ad57e).
- DEPLOY FLAGS: `a44c4ebac3d6` adds `file_record.file_size` with an
  `UPDATE … FROM file_content` backfill (full-table write, no crypto);
  aiohttp 3.14.3 + requirements bumps ⇒ venv rebuild; next 16.3.0, tailwind
  4.3.3, lucide 1.25; new optional env vars `CELERY_EXTERNAL_GROUP_SYNC_LOCK_TIMEOUT`,
  `IMAGE_SUMMARIZATION_TIMEOUT`, `CONTEXTUAL_RAG_LLM_TIMEOUT`,
  `ANTHROPIC_GATEWAY_PASSTHROUGH_ENABLED`/`OPENAI_GATEWAY_PASSTHROUGH_ENABLED`
  (default on); `ONYX_DB_SHARDS*` dropped from env.template (unused by fork).
- Verification: worktree pytest 972/973 (1 known Windows csv/TABULAR), ruff 0 new,
  web+backend import audit of fork-only files clean; main sync-verify --batch:
  7/7 PASS (tsc 0 after bun install + lib/shared rebuild + .next clear).
- Codex sanity check: skipped (mechanical batch; 1 blend already test-covered).

## Batch 2 — 97b67aab32 (2026-09-08, 225 commits, 397→172 behind)

- Conflicts: 17 (exactly as probed). 11 blends/keeps, 5 cosmetic take-theirs
  (`OptionItem`, `MCPLineItem`, `OpenApiActionCard`, `KickoffCSVExport`,
  `CreateStdOAuthCredential` — all b4a033ab62/a6d8239133-only, prediction held),
  1 inherited (`CreateStdOAuthCredential`).
- NEW RECURRING: `backend/onyx/auth/users.py` — KEEP OURS. Upstream deleted
  `current_admin_user` / `current_curator_or_admin_user` /
  `is_user_curator_or_admin` in favour of `require_permission(Permission.X)`;
  20+ fork-only call sites (crm/api.py, email_queue_api.py,
  manage/custom_jobs/api.py, auth_check.py, Calendar endpoints in
  documents/connector.py) still use the role shim. `UserRole` import re-added.
  STANDING DIVERGENCE — follow-up: migrate fork routes to `require_permission`
  to retire the shim (removes this recurring conflict).
- NEW RECURRING: `backend/onyx/server/documents/connector.py` — take upstream's
  import block, re-add `current_curator_or_admin_user` + `current_user` for the
  fork's Google Calendar SA-credential + callback endpoints.
- Deviations from playbook defaults: `web/src/lib/constants.ts` accepted upstream's
  removal of `TENANT_ID_COOKIE_NAME` (unsigned `onyx_tid` cookie dropped,
  ee51fcc2d6; zero consumers) while keeping the `*_AUTH_IS_ADMIN_COOKIE_NAME`s.
- `multi_llm.py` shrank: upstream upstreamed the `_anthropic_*` version helpers
  into `model_capabilities.py`; fork's local copies dropped. Fork delta is now
  just `_default_claude_max_tokens`/`auto_max_tokens` + degrade retry + backoff
  ladder; upstream's `request_params` recording parameterized on `max_tokens_arg`.
- OUT-OF-MARKER (new failure classes):
  1. Silent design-system rescale: f624117dce changed `<Section>` `gap`/`padding`
     from rem to numeric steps (N/4 rem) and ×4'd upstream call sites; fork-only
     call sites (gcalendar/Credential.tsx, CrmContactsPage/HomePage/
     InteractionsPage/OrganizationsPage, ChatPreferencesPage CRM block) had no
     conflict, no tsc error, no lint error — pure visual regression. 10 sites
     rescaled. RULE: after any `refactor(opal): …scale…` commit, diff every
     `gap=`/`padding=`/size-prop line in fork files against upstream's copy.
  2. Upstream widened `ruff select` (+B, +PERF): 8 violations, all in fork-only
     code (PERF401 in custom_jobs/registry.py, steps/*, db/crm.py ×2,
     db/reencrypt_secret_values.py; B905 `zip(strict=False)` in chat_files.py).
     RULE: run `ruff check backend/` right after the merge, before tests.
- Alembic merge migration `466166715a66` (parents d03b8fbe9465 + e7c00417d1e5);
  alembic_tenants head a754e4f72e60. No migration in this range runs crypto.
- DEPLOY FLAGS: `/health` is now pure liveness, readiness moved to
  `/health/ready` (226ec979bd) — prod compose healthchecks still resolve but
  gate earlier; consider `/health/ready` for api_server. New optional env:
  `MCP_SERVER_API_REQUEST_TIMEOUT_SECONDS`, `JWT_EXPECTED_AUDIENCE`,
  `JWT_EXPECTED_ISSUER`, `SALESFORCE_CLIENT_ID/SECRET`; JWT settings moved
  env→DB (cf085d9e2b) — verify `JWT_PUBLIC_KEY_URL` in env.config still honored.
  Deps: langfuse 3→4.14 (major), reportlab 5.0 new, ruff 0.16.1, onyx-devtools
  0.12.2 ⇒ venv rebuild; web: `@oxlint/plugins` new ⇒ bun install. Data
  migrations (bounded): 28bb08137807 SCIM username backfill + unique index,
  c8e316473aaa `user_role` nullable, c71a18ea7d07 is_manager flags,
  4d93b0fd5ca8 seed pinned assistants, f54501f1435a cost-budget normalize.
  `loadtest/`, `profiling/` moved to `tools/`.
- Verification: worktree ruff clean; pytest 4080 pass / 29 Windows-env fails
  (test_save_chat csv + 28 craft sandbox path/symlink tests — new known-noise
  set); targeted fork suites 263/263; main sync-verify --batch: 6/7 → 7/7 after 2 type-drift fixes (ae39d61758: Divider `paddingParallel="fit"` → `{0}`; `isCurator` → `hasAdminAccess` in CrmNav.tsx)
- Codex sanity check (astra low, focus on auth/users.py KEEP OURS + unified
  delete path + spacing rescale): ran during batch 3 — see addendum below.

### Batch 2 addendum — Codex sanity check (astra low): ISSUES → fixed on main

Codex verdict on 7261e1155a: 3 blockers + 1 should-fix. All three blockers verified
by reading code and fixed on main (commit after batch 3, see below):
1. (BLOCKER, startup) `auth_check.check_router_auth` accepts `current_admin_user`,
   `current_user`, and `require_permission` closures — but NOT
   `current_curator_or_admin_user`, which the fork's Calendar SA-credential route
   used → `RuntimeError` at api_server boot. Fix: route now uses
   `require_permission(Permission.MANAGE_CONNECTORS)` (parity with gmail/gdrive).
2. (BLOCKER, semantics) The kept role shim read `user.role`, which upstream turned
   into a nullable legacy tombstone (c8e316473aaa); admin grants now live in group
   membership → newly promoted admins would be locked out of CRM/custom-jobs
   routes, demoted legacy admins would keep access, and PAT token scopes were not
   enforced. Fix: `current_admin_user = require_permission(FULL_ADMIN_PANEL_ACCESS)`,
   `current_curator_or_admin_user = require_permission(MANAGE_CONNECTORS)` in
   `auth/users.py` (names kept so ~40 fork call sites + test dependency_overrides
   are untouched; `UserRole` import dropped). DECISION: "curator" mapped to
   MANAGE_CONNECTORS (used by CRM email-queue routes + Calendar). Full call-site
   migration to `require_permission` remains an optional follow-up; the shim is
   now semantically correct so the recurring conflict is the only remaining cost.
3. (BLOCKER, privacy) Fork `beginChatUpload` (raw `/api/chat/files/upload`) does
   not carry the incognito session id, so drag-drop uploads in an incognito chat
   escaped incognito cleanup. Fix: `useChatController` drop handler routes through
   upstream's session-aware `uploadFiles` when `incognitoEnabledRef.current`;
   `process_message.py` now rejects `index_for_later_file_ids` when the session's
   record mode does not persist content.
4. (SHOULD-FIX, inherited) `ProjectsContext`/`useChatController` list
   `incognitoUploadsEnabled` twice and omit `incognitoSessionId` from dep arrays —
   present verbatim in upstream 97b67aab32; left as-is to avoid conflict noise.
Codex verified correct: multi_llm request_params reflect the actual max_tokens
(incl. degrade retry), chat_utils fallback reachable, unified delete keeps
UserFile protection, 4 SearchDoc image sites, AppSidebar/WelcomeMessage/
ChatDocumentDisplay JSX, spacing rescale factor and coverage, 8 ruff changes
behavior-preserving, alembic parents, no markers, fork imports resolve.

## Batch 3 — 8ffe7b4093 (2026-09-08, 50 commits, 172→122 behind)

- Conflicts: 13, all frontend. 8 take-theirs (b4a033ab62-only), 2 take-theirs that
  were fork cherry-picks of upstream PRs (`MessageToolbar.tsx` 9947837f9f = #8582,
  `ParallelStreamingHeader.tsx` bc324a8070 = #8425 — always take theirs), 1
  modify/delete accepted (`web/src/lib/tools/openApiService.ts`, upstream
  reorganized lib/tools; won't recur), `toolDisplayHelpers.tsx` blend (CRM +
  Calendar `case` arms kept as literal strings next to upstream's `t("toolNames.*")`),
  `ChatPreferencesPage.tsx` in-marker take-theirs (CRM Settings block intact).
- Deviations from playbook defaults: none.
- OUT-OF-MARKER (large): upstream deleted `refresh-components/buttons/Button.tsx`
  (9597046bee). 14 fork files / 39 call sites migrated to `@opal/components`
  `Button` following upstream's own mapping: `main`→default, `action`/`danger`→
  `variant`, `secondary`/`tertiary`/`internal`→`prominence`, `leftIcon`→`icon`,
  layout `className`→wrapper div (Opal Button is WithoutStyles), icon-only
  children→`icon={({className,style}) => ...}` (must forward `style`),
  `!w-full justify-start`→`width="full"` + `[&_button]:justify-start` on parent.
  `IconButton`/`LineItem` survive. Rounding rescale (6bd66b856a): zero fork
  `rounding=` usages — no action. UserRole removal: frontend no-op.
- i18n: `NextIntlClientProvider` wraps root layout — fork routes need no wrapper.
  New oxlint `i18n/no-raw-jsx-text` is "error" on admin/sidebar/message globs that
  carry fork code. DECISION: rule exemption over translation keys — fork-local
  final override in `web/.oxlintrc.json` (gcalendar, CrmToolRenderer, AppSidebar
  CRM tab, ChatPreferences CRM block), because `src/i18n/messages/keyParity.ts`
  enforces exact key parity across en/de/es/fr/pt → every fork string would need
  5 catalogs. NEW STANDING DIVERGENCE; batch 4's i18n completion widens the globs
  → re-audit + extend the override.
- ruff C901 enabled (8e04d65c8c): 6 fork findings handled via upstream's own
  convention — `per-file-ignores` entries in `pyproject.toml` (google_calendar
  connector, db/crm.py, crm/api.py, crm_log_interaction_tool, crm_update_tool).
  NEW STANDING DIVERGENCE (alphabetically interleaved; small conflicts expected).
- Whitelabel (b0688f33a1): NO CHANGE. Upstream brands auth pages from EE
  enterprise-settings (`application_name`, custom logo); fork `whitelabel_name`
  rides the core settings endpoint which `/auth/*` skips. Login page still shows
  "Onyx" unless EE settings are configured — closing that is a new capability
  (expose whitelabel_name pre-auth), not a merge item. FOLLOW-UP CANDIDATE.
- Verification rig (reusable): worktree tsc works with tsconfig `paths`
  `@opal/*`→`./lib/opal/src/*` (source, no dist build) + `web/node_modules` as a
  real dir of per-entry junctions to main's node_modules, COPYING (not
  junctioning) packages the batch newly adds (junctions resolve React from the
  realpath → duplicate-React crashes). Never `bun install` against the junction.
  Do not run pytest and full jest concurrently (5s timeouts cascade).
- Alembic merge migration `cb4eb0dc83fd` (parents 466166715a66 + 66a70ddc0652).
- DEPLOY FLAGS: `next-intl` new runtime dep ⇒ `bun install` mandatory; locale via
  `NEXT_LOCALE` cookie, defaults en. Migration 66a70ddc0652 adds nullable
  `user.temperature_default`/`reasoning_effort_default` (no crypto/backfill).
  Backend deps: google-genai 1.52→2.18 (major), google-auth 2.57,
  google-cloud-aiplatform 1.165 ⇒ venv rebuild + Vertex/Gemini smoke test.
  Web: react-dropzone 14→20 (major).
- Verification: worktree tsc 0 (real run), jest 137 suites/1248 pass, ruff clean,
  pytest 3933 pass / 29 known Windows-env; main sync-verify --batch 7/7 PASS (with Codex batch-2 fixes applied; targeted pytest 2133 pass, tsc 0).
- Codex sanity check: skipped for batch 3 itself (mechanical UI migration,
  tsc-verified); Codex batch-2 fixes above landed on main in the same commit as
  these notes.

## Batch 4 — 94271d7e11 = upstream tip (2026-09-08, 134 commits, 122→0 behind. SYNC MERGE COMPLETE)

- Upstream moved 12 commits during the batch (planned target 5bf03a2c0f); merged
  live `upstream/main` instead — correct, since the goal is 0-behind. Re-probe
  against the live ref, not the planned hash.
- Conflicts: 15 (17 predicted). Key items:
  - `web/src/hooks/useAppFocus.ts` DELETED upstream (e71fc7f847) → fork `"crm"`
    position PORTED into `web/src/lib/position/hooks.ts`: `"crm"` in the
    parameterless `AppPositionType` arm, `hrefFor` case → `/app/crm`, `isCrm()`,
    `pathname.startsWith("/app/crm")` in `useAppPosition()`. AppSidebar's CRM tab
    (`activeSidebarTab.isCrm()`) auto-merged onto `useAppPosition()`. The playbook's
    `useAppFocus.ts` recurring row is retired; `lib/position/hooks.ts` replaces it.
  - `celery/apps/{heavy,primary}.py`: fork `tasks.custom_jobs` + upstream
    `tasks.capability_checks` (recurring blend for custom-jobs registration).
  - `useChatController.ts`: fork `beginChatUpload`/`uploadFiles` + incognito
    routing kept; upstream removed `useAgentPreferences`/`useForcedTools`
    (forced tool now lives in `toolConfiguration`, cbfd6b327b/e814627847).
  - `icons.tsx`: fork's icon superset (GoogleCalendarIcon, GmailIcon, …) kept +
    upstream `useTranslations` import; no phosphor on either side.
  - `auth/components.tsx`: fork `type="email"` + upstream i18n placeholder.
  - `InputComboBox.tsx`: `onClear`/`showAddPrefix` kept; upstream's un-defaulted
    `separatorLabel` taken (falls back to `t("separator.label")` at call sites).
  - `FinalStep`/`NameStep`/`ModifyCredential`: import-block blends (keep `memo`/
    `useMemo` still in use + upstream's `useTranslations`/`React`).
  - `AppPage.tsx` theirs (deleted `processSearchParamsAndSubmitMessage`);
    3 b4a033ab62-only cosmetic take-theirs.
- Deviations from playbook defaults: none.
- OUT-OF-MARKER: i18n ratchet widened to `src/**` (b65d5cc583) → 298 fork-only
  `no-raw-jsx-text` errors → `web/.oxlintrc.json` fork override extended to
  `src/app/app/crm/**`, `src/views/Crm*.tsx`, `src/views/crm/**`,
  `InputMultiSelect.tsx`, plus fork blocks in `OptionsList.tsx` ("Clear filter")
  and `sections/cards/FileCard.tsx` ("Index for later") → 0. New `ods check-getattr`
  pre-commit hook (8ddc6df49c): 8 fork-only `getattr` sites annotated
  `# ods: ignore[getattr]` (primary.py, google_utils/resources.py
  `RefreshableDriveObject`, db/crm.py ×5, exa_client.py, tests/utils/aws_secrets.py).
  NEW STANDING CONVENTION: every new fork `getattr` needs the marker; `ods` is a
  Linux-only binary so the hook can't run locally — CI verifies.
- Feature retirements: NONE. c9ca204db8 dropped only the local `unstructured`
  package; `unstructured-client` + API path stay, so the fork's encrypted-KV
  Unstructured API key handling + read-repair survive (tests pass). Lesson:
  check the *client* package before concluding a feature is gone.
- Checked clean: no rescale commits in range; appearance caps (50f46ffe96) hit EE
  `enterprise_settings` only, `whitelabel_name` unaffected; `multi_llm.py` fork
  block intact (upstream only extended the isolated-client set with Bedrock);
  `session_loading.py`/`tool_constructor.py`/`prompt_utils.py`/`llm_loop.py`/
  `process_message.py` and all CRM frontend files untouched by the merge.
- Alembic merge migration `1794c56fdb7c` (parents 287021f3b46c + cb4eb0dc83fd);
  schema_private head a754e4f72e60 unchanged.
- DEPLOY FLAGS: 4 new upstream migrations, NO crypto at migration time, no
  backfills; `287021f3b46c` adds nullable `voice_provider.api_secret` LargeBinary
  (encrypted at runtime via KMS envelope — KMS/SSM needed only when a voice
  provider is configured); `947b94d2ebf1` FK → ON DELETE CASCADE. Backend deps:
  `unstructured` REMOVED (+~23 transitive: langdetect, python-magic, gitpython,
  html5lib, emoji, filetype, …); extraction is Unstructured-API-only now → API key
  must be present in encrypted_kv_store for deployments that relied on local
  partitioning. Bumps: braintrust 0.3.9→0.37 (major), nltk 3.10.3, pypdf 6.16.1.
  Web: `@radix-ui/react-direction` new; react 19.2.8, next 16.3.3,
  react-icons 4→5 (major — fork icons.tsx uses FiCalendar/FaRobot/SiBookstack,
  type-clean, visual check advised). Env: `CODE_INTERPRETER_IMAGE_TAG` (optional),
  `OLD_INDEX_RECLAIM_ENABLED` (default true). RTL landed (7268c219a8): fork CRM
  CSS still uses physical ml-/mr- — cosmetic in RTL locales only.
- Verification (worktree): tsc 0 (real run; upstream tsconfig already maps
  `@opal/*` to source — no dist build needed), oxlint 0 i18n errors (4 pre-existing
  jsx-a11y on main), jest 142 suites/1300 tests at `--maxWorkers=3` (default
  workers → 7 spurious timeout failures; ALWAYS use `--maxWorkers=3`), ruff clean,
  pytest 9341 pass / 48 env (3 new diagnosed: gitbook fixture cp1252, HF
  tokenizer network, langfuse venv skew 3.10 vs 4.14.4 pinned). Main: see the
  post-sync section below.
- Codex sanity check: deferred to the whole-sync review (below).

## Post-sync (2026-09-08) — main at 0 behind upstream (94271d7e11)

- Dev venv rebuilt from pinned requirements (default+dev+ee; model_server.txt not
  installed → `model_server/test_embedding.py` ×2 fail on huggingface-hub 1.26 vs
  transformers' `<1.0` pin: env skew, fork does not touch model_server).
- `sync-verify.sh --full`: conflict markers PASS, commits behind 0, tsc 0,
  `next build` compiles, 5 fork feature suites PASS, ruff PASS, alembic single head
  (1794c56fdb7c), oxfmt SKIP (CRLF). Full unit tests: 9359 pass / 48 fail / 33 skip
  — all 48 environmental: the documented Windows set (simple_job_terminate ×2,
  save_chat csv, craft sandbox/session/nextjs_dev ×37, pptx docs, process_isolation
  ×2, sandbox_proxy ×2) + gitbook `test_parser_coverage_fixture` (upstream fixture
  opened without `encoding=` → cp1252) + model_server embedding ×2 (venv skew above).
  Secrets grep: hits are all upstream template defaults (`docker-compose.template`
  `${…:-minioadmin}`, `mint_api_key.sh` `ONYX_ADMIN_PASSWORD='...'`, ods regex test
  fixtures using `AKIAIOSFODNN7EXAMPLE`) — benign.
- Whole-sync Codex review (gpt-6-astra, MEDIUM): first attempt hit the usage limit
  after ~186k tokens (session 01a0838d-1da2-7a63-91b0-4885cbf65a50); resumed after
  the 10:18 PM reset — verdict recorded below when available.
- NOT PUSHED to origin yet.

### Whole-sync Codex review (gpt-6-astra, MEDIUM) — VERDICT: ISSUES → 3 fixed, 5 inherited/deferred

Ran against 6d1b09f3ce (resumed after the usage-limit reset; note: the wrapper's
`resume` branch needed `--all` because Codex filters sessions by cwd, and the cmd
wrapper still failed with "os error 2" — the resume was run directly from Git Bash).
Codex independently verified: 683/683 focused fork tests, tsc 0, 44 fork modules
import, `check_router_auth` accepts all 71 fork routes (CRM 31, email queue 2,
custom jobs 10, connector 27 incl. 3 Calendar, raw upload 1), alembic graph 475
revisions single head with all fork migrations connected, both encryption modules
byte-identical to e1c7a8d161, `useAppPosition()` returns crm on all CRM routes,
multi_llm request params reflect the real max_tokens incl. the degrade retry.

Fixed on main (this commit):
1. (sync-introduced, f0f9fbd9f2) incognito drag-drop went through `uploadFiles`,
   which tracks the upload but never attaches it to `currentMessageFiles` — the
   file silently never reached the message. Now mirrors upstream's own drop
   handler: `beginUpload(files, null)` + `setCurrentMessageFiles(prev => [...])`.
2. (sync-adjacent) `gcalendar/GoogleCalendarPage.tsx` still gated setup on
   `isAdmin` while the backend route moved to MANAGE_CONNECTORS — now
   `usePermissionAuthority(Permission.MANAGE_CONNECTORS).isGlobalHolder`, matching
   upstream's Gmail/Drive pages.
3. (sync-adjacent) `CrmNav.tsx` Email Queue tab gated on `hasAdminAccess` (any admin
   capability, incl. scoped) while both endpoints require global MANAGE_CONNECTORS
   — now the same `isGlobalHolder` gate.

Inherited (pre-date this sync at e1c7a8d161) — NOT fixed, follow-up candidates:
4. `CrmToolRenderer.tsx` is not registered in `renderMessageComponent.tsx`
   (`findRenderer()` returns null for all 5 CRM/Calendar start packets, falls to
   ReasoningRenderer); backend List/Get packets have no frontend packet types or
   history-replay branches. Fork bug predating the sync.
5. Upstream dep-array bug in `lib/projects/providers.tsx` (`incognitoSessionId`
   omitted, `incognitoUploadsEnabled` duplicated) — left verbatim (upstream's).
6. `file_processing/unstructured.py` read-repair never retires the legacy KV row,
   so deleting a migrated Unstructured key resurrects it on next read.
7. `.github/workflows/build-images.yml` builds the backend with no `target`, so
   published prod tags are the `dev` stage (has curl/vim/psql). Compose selects
   `runtime`. DECISION FOR MATT: setting `target: runtime` shrinks/hardens the
   image but removes curl — check prod healthchecks/runbooks that exec into the
   containers first (flagged in the 2026-07 batch 9 notes).
8. 4 pre-existing jsx-a11y oxlint errors (FileCard, TagManager, OptionsList).

### Post-review fixes (2026-09-08, on main)
- 52eede491e — `CrmToolRenderer` registered in `findRenderer` ahead of the reasoning
  fallback (inherited bug: it was never imported, so CRM/Calendar tool calls rendered
  as reasoning). Added CRM List/Get packet types end-to-end (streamingModels enum +
  interfaces, renderer label/delta maps, toolDisplayHelpers arms, packetUtils/
  packetProcessor/usePacedTurnGroups/useTimelineHeader CRM blocks, backend
  `session_loading.py` replay builders + elifs). Tests: renderMessageComponent.test.tsx
  (16), test_crm_tool_packets.py (+3). NOTE for future syncs: the CRM packet set is now
  enumerated in SIX frontend files + session_loading.py — all fork-only blocks.
- c5743d7f64 — Unstructured API key: legacy KV row retired after migration and on
  delete (shared `_delete_legacy_unstructured_api_key`, best-effort; encrypted-row
  `KvKeyNotFoundError` contract unchanged). Tests +4.
- Deliberately left: `build-images.yml` still publishes the `dev` stage (Matt: leave);
  upstream `providers.tsx` dep-array bug (leave, upstream's).
- Codex review (astra low) of e93bdd3e20 + 52eede491e + c5743d7f64: no blockers;
  123 backend + 35 jest tests pass, tsc clean. Verified: incognito drops attach
  exactly once with `incognito_session_id` sent; permission gates match backend;
  CRM packet wire shapes match backend field-for-field; findRenderer ordering
  correct; replay branches reachable; Unstructured migration commits the encrypted
  write before legacy delete, cache purged, only KvKeyNotFoundError swallowed.
  Minor, deliberately left: upstream dep-array omission in providers.tsx (Matt: leave);
  drop handler omits `getCurrentSessionId` from deps (same as upstream's own handler);
  List/Get replay sends the full stored response while live emits
  `compact_tool_payload_for_model` (display-only difference after reload);
  packetUtils/packetProcessor tests + `__tests__/testHelpers.ts` lack List/Get cases.

# Sync Notes — 2026-09-23 upstream sync (215 commits behind at start)

Merge-base `94271d7e11` → `upstream/main` tip `5094e0f37f`. Backup branch
`pre-sync-backup-2026-09-23` (622a5eb889). Probe from start: N25=4, N50=7, N55=7,
N60=13, N65=21, N75=24, N100=28, N148=34, N215=43. ~70% of conflicted files are
b4a033ab62-only (cosmetic → take theirs). #14849 (search receipts, #149) is reverted by
#178 — don't end a batch between them (llm_loop.py/process_message.py conflict only there).
Per-batch verification is fork suites + ruff + tsc + alembic heads; the full unit suite
(~22 min on Windows) runs once at the end.

## Batch 1 — cb3aef2e0e (2026-09-23, 55 commits, 215→160 behind)

- Conflicts: 7 (as probed). Blends: `prompt_utils.py` (import block only; upstream's
  interface-language section #14564 alongside fork timezone/CRM_GUIDANCE),
  `multi_llm.py` (upstream #14603 reasoning-none learning nested inside the fork's
  `_run_attempts(max_tokens_arg)`; needed `nonlocal reasoning_effort`),
  `pyproject.toml` (keep ours + upstream bumps/PIE), `uv.lock` (theirs + fork 2 lines;
  `uv lock --check --offline` OK), `InputComboBoxField.tsx` (upstream @opal import + fork
  onBlur/id/isError). Take theirs: `ModifyCredential.tsx`. Accepted delete:
  `refresh-components/Calendar.tsx`.
- Out-of-marker fixes: (1) ruff PIE794 exposed a real latent bug — the fork's trailing
  `ChatMessage.__table_args__` silently REPLACED upstream's (`ix_chat_message_chat_session_id`
  missing from metadata since the 2026-07 sync); merged into one declaration (9524f74291,
  no DB change). (2) upstream retired refresh inputs (#14616/#14617/#14618) and IconButton
  (#14625): 10 fork files migrated to Opal (CRM pages, CrmDateRangeFilter → Opal
  InputDatePicker + `useLocale()` for `getFormattedDateRangeString`, gcalendar
  Credential.tsx, fork InputMultiSelect; 10c6a765fe). (3) alembic merge `3f146f01df77`
  (ad99acb9be41 + fork b3e1f7a2c9d4). (4) +3 degrade-retry tests in test_multi_llm.py.
- Deviations from playbook defaults: none. InputComboBox recurring row moved: component
  now at `web/lib/opal/src/components/inputs/input-combo-box/` (git carried the fork
  `onClear`/`showAddPrefix`/isOpen-skip deltas across the move).
- New upstream patterns: ruff PIE enabled; `ods type-coverage` pre-commit gate
  (`web/.type-coverage-baseline.yaml`, can't run locally — avoid `any` in fork code);
  Opal `InputMultiSelect` + Formik field exists (#14641) — fork `InputMultiSelect` is a
  migration candidate; `getFormattedDateRangeString` needs a locale; main needs
  `bun install` + `web/lib/shared` rebuild (`bun run build`) after merges touching them
  or tsc reports false TextColor errors.
- Verification: ruff clean; tsc 0 (on main after bun install + lib/shared rebuild);
  oxlint 0 i18n (4 known jsx-a11y); jest 81/81; fork suites 706/707 (1 = litellm LIVE
  price list dropped claude-3-haiku-20240307 → pass with `LITELLM_LOCAL_MODEL_COST_MAP=True`);
  full unit suite in worktree 9655 pass / 73 fail — all environmental: 46 known Windows,
  21 new Zoom connector tests (`OSError [Errno 22]` in
  `cross_connector_utils/miscellaneous_utils.py:63`, Windows), 6 live-price-list.
  alembic single head `3f146f01df77`.
- DEPLOY FLAGS: migration `ad99acb9be41` alters `user_usage` (actor_kind default 'USER',
  system_attribution, check constraint, recreates `uq_user_usage_dims`) — bounded, no
  backfill; markitdown 0.1.2→0.1.7 (runtime) + croniter 6.2.4 ⇒ venv rebuild;
  code-interpreter 0.4.7; new optional env `ZOOM_TRANSCRIPT_LAG_BUFFER_HOURS`.
- Follow-ups noted: `cryptography==46.0.5` fork pin is dead (uv override
  `>=42,<50` resolves 48.0.1 — already true before this sync); fork test
  `test_legacy_model_clamps_to_registry_limit` depends on litellm's live price list.
- Codex sanity check (astra medium): PASS. Verified reasoning-none learning via both
  invoke/stream, caller-set max_tokens preserved, exactly one generation span incl.
  stream backoff → token degrade (5 in-memory probes); Opal migration keeps callback
  contracts/controlled values/clear behavior (`Date | null`); both ChatMessage indexes
  match migrations and an AST scan found no other duplicate class attrs in models.py;
  CRM/Calendar tools survive disabled-tool filtering; custom-jobs registration intact;
  271 targeted tests + tsc pass. One PRE-EXISTING NIT: `_run_attempts(None)` restarts the
  option ladder, so a Claude call that learned reasoning must be dropped resends it once
  (one avoidable request, no lost result) — follow-up, not fixed.

## Batch 2 — fa84cc91b1 (2026-09-23, 60 commits, 160→100 behind)

- Conflicts: 22 (as probed). 11 cosmetic take-theirs (b4a033ab62/9947837f9f-only),
  4 accepted deletes (#14717: `timing.ts`, `useKeyPress.ts`, `browserUtilities.tsx`,
  `contains.ts` — no importers), `NRFPage.tsx` take theirs (upstream #14700 = same
  `noPaste` fix as fork 622a5eb889), blends: `AppPage.tsx` (upstream paste fix + full
  chat-fork feature), `position/hooks.ts` (recurring CRM), `providers.tsx` (keep
  `mergeUploadedFile` → attachment_source/index_for_later), `imap/connector.py`,
  `multi_llm.py`, and `lib/connectors/credentials.ts`.
- Deviations from playbook defaults:
  - `credentials.ts` looked cosmetic in the `--no-merges` log but carries fork Google
    Calendar types/template (arrived via merge commits) → blended into upstream's new
    `CredentialTemplateMap` + `satisfies`. RULE: always also check
    `git diff <merge-base> main -- <file>`, not just `--no-merges` history.
  - IMAP: upstream #14670 TLS verification (`ssl.create_default_context()`) combined with
    the fork's socket timeout inside the fork retry wrapper; cert-verification failures
    now fail fast instead of being retried 5× (`_ImapCertificateError`), +3 tests.
  - `multi_llm.py` vs upstream #14605: chat now passes its own context-aware output
    allowance (`chat/token_budget.py`, registry max output clamped to remaining context),
    so the fork's `_default_claude_max_tokens` only applies when callers pass None
    (custom jobs / email→CRM, title gen, other non-chat calls — still needed to avoid the
    4096 default). NEW: caller-set Claude `max_tokens` is capped with
    `min(..., ANTHROPIC_MAX_OUTPUT_TOKENS)` so the operator knob still governs chat
    (otherwise chat sends 128K for Opus/Sonnet 5 vs the fork's 100K default). Upstream now
    shrinks thinking budget to fit in max_tokens; one upstream test assertion adjusted for
    the fork's None→64000 default. Degrade retry still only applies to the fork's auto value.
- Out-of-marker fixes: tsc — Opal `Checkbox`→`InputCheckbox` (#14681) in fork FileCard
  "Index for later"; `DocumentsSidebar` needs fork-required `OnyxDocument.image: null` once
  upstream dropped an `as any`. oxlint — `.oxlintrc.json` fork override repointed to
  `inputs/selections/input-combo-box/`; upstream #14720 made `no-unknown-parameters` an
  error → 3 fork fixes (`crmService.postJson` named `CrmRequestBody` union, SWR matcher
  inference, CRM/Calendar packet payloads typed `JsonObject` + `isJsonObject` guards).
- New upstream patterns: `@/lib/json` `JsonValue`/`JsonObject` readers (#14648); lint
  errors `no-unknown-parameters`, `no-conditional-empty-object-spread`; `as any` removal
  exposes fork-required fields; Opal inputs now under `inputs/{booleans,chrono,selections}/`.
  InputComboBox recurring row → `web/lib/opal/src/components/inputs/selections/input-combo-box/`.
- Verification: ruff clean; tsc 0; oxlint 4 known a11y; jest 316/316 (15 suites); fork
  suites 721/721; llm + token_budget + llm_loop 706/706; IMAP + chat-file serving 57/57;
  alembic single head `3f146f01df77` (no migrations in range). A broad directory sweep was
  killed at ~63% (≈30 unnamed failures in the craft-sandbox range — expected Windows set;
  settled by the end-of-sync full run).
- DEPLOY FLAGS: IMAP now VERIFIES TLS certs (self-signed IMAP servers fail immediately;
  WorkMail's public cert is fine); new optional env `REDIS_SOCKET_CONNECT_TIMEOUT` (10),
  `REDIS_SOCKET_TIMEOUT` (30, also caps BLPOP), `OUTLOOK_CONNECTOR_ATTACHMENT_SIZE_THRESHOLD`;
  chat files outside the inline MIME allowlist now served as attachments; 10 web deps
  removed (bun install); no migrations.
- Worktree gotcha: the Agent tool's worktree was created at origin/main (622a5eb889), not
  local main, in BOTH batches — step 0 (`merge-base --is-ancestor main HEAD` → reset) caught it.
- Codex sanity check (astra medium): 2 SHOULD-FIX, no blockers.
  1. (sync-introduced) REVERT the new caller-set `min(max_tokens, ANTHROPIC_MAX_OUTPUT_TOKENS)`
     Claude cap — the setting's documented contract (`model_configs.py`) is "when callers omit
     max_tokens"; the cap silently lowers valid explicit allowances (128K → 100K). Keep
     `_default_claude_max_tokens` for None callers. → reverted on main in 63ec2361f2.
  2. (PRE-EXISTING) the degrade retry doesn't reliably recover on context overflow: it only
     fires on error text containing `max_tokens` (LiteLLM maps "Input is too long" to
     `ContextWindowExceededError`), and `None` ≠ 4096 — LiteLLM 1.93 resolves Sonnet 4.5 to
     64000 for Anthropic/Vertex/Bedrock, so `[64000, None]` can fail twice. Upstream's
     near-full-context `None` path inherits the same gap. Follow-up: compute a smaller explicit
     allowance on overflow, refit thinking, test real provider error mappings. NOT fixed.
  Verified OK: 64000 thinking assertion correct for Sonnet 4.5; #14743/#14744 lookups intact;
  IMAP TLS + timeout on every attempt, login after verification, no STARTTLS path; Calendar
  credential template matches backend keys; chat-fork callbacks/prefill/single paste intact;
  CRM `isJsonObject` guards accept backend payloads; 354 targeted tests + tsc pass.

## Batch 3 — 017c4ef89f (2026-09-23, 65 commits, 100→35 behind; ~16 min)

- Conflicts: 9 (as probed; #14849 search receipts + its revert #14938 net-zero).
  KEEP OURS: `auth/users.py` (import line only; fork aliases intact). Take theirs:
  `google_site.ts`, `oauth/api.ts` (b4a033ab62-only, confirmed via full diff). Blends:
  `file_store/utils.py` (fork per-chat scoping + upstream #14824 file-reference validation:
  unparseable `user_file_id` now rejected; existing user file must be owned AND match the
  descriptor id; missing-row valid UUID still falls through to raw-upload/project check),
  `multi_llm.py` (import block only), `google_pse_client.py` (upstream FURB162
  `fromisoformat` + fork image extraction), `next.config.js` (upstream
  `experimental.useTypeScriptCli` + fork `allowedDevOrigins`/`mime`), `useChatController.ts`
  (upstream chat-scoped `selectedSearchSources`, `useSharedSearchFilters` provider deleted
  upstream; all fork chat-fork/raw-upload/incognito behavior kept), `types.ts`
  (`validAutoSyncSources` has fork GoogleCalendar + upstream Outlook).
- Out-of-marker fixes: (1) upstream #14943 removed `bypass_acl`; fork
  `custom_jobs/steps/process_email_crm.py` still passed it → TypeError on EVERY email→CRM
  run, hidden by a mocked unit test (379f4c5936; test now asserts the kwarg is absent).
  (2) upstream #14779 enabled ruff C4/FURB → 24 violations, all fork files, autofixed
  (4e991be91c). (3) upstream test fixture needed fork-required `OnyxDocument.image`.
- NEW PATTERN — removed kwargs: upstream deletes "dead" parameters that only fork callers
  still pass; mocked fork tests hide it. After each batch, grep fork code for kwargs removed
  in the range.
- DEPLOY RISK (not fixed): upstream #14671 now enforces persona access for the ANONYMOUS
  user (`_add_user_filters`: `is_public AND is_listed`). Email→CRM runs as
  `get_anonymous_user()`, so the CRM persona in the step's `persona_id` must be public +
  listed on FLI/FLF/Wrenly or every run fails with "User does not have access to persona";
  with `bypass_acl` gone, its internal search only sees anonymous-accessible docs.
- Chat fork: upstream #14846 stores search filters per chat (localStorage, with tool
  states); a branched chat opens with neutral tools/filters. One-line option:
  `toolConfiguration.handOffTo(newSessionId)` before `router.push` in `onBranchFromMessage`.
- Verification: ruff clean; tsc 0 (TS 7.0.2 compiler from main's node_modules — web now
  pins `typescript@7.1.0-dev.20260916.1`); pytest 1450/1450 targeted; jest 55/55;
  alembic single head `3f146f01df77`.
- DEPLOY FLAGS: bun install (TS 7 nightly, opal builds with tsdown); venv rebuild (anyio
  4.14.2); new optional env `AIRTABLE_ATTACHMENT_SIZE_THRESHOLD`,
  `DROPBOX_CONNECTOR_SIZE_THRESHOLD`; `StreamingError.stack_trace` only sent in DEV_MODE.
- Post-batch on main: 63ec2361f2 reverts the batch-2 caller-set Claude max_tokens cap
  (Codex batch-2 SHOULD-FIX 1); tests lock "default only when None".
- Codex sanity check (astra medium): 3 SHOULD-FIX, no blockers.
  1. (sync-introduced) email→CRM anonymous execution: private/unlisted personas now fail
     (`chat_utils.py` enforces persona access; `persona.py` needs public AND listed for
     anonymous), and search is limited to anonymous-accessible docs. Making the persona
     public+listed does NOT restore private-document search. Suggested: run as a configured
     service user (separate attribution, explicit grants) or the persona owner (less config,
     attributes CRM changes to that person). No other fork background caller runs as
     anonymous or passes removed params. → DECISION (Matt, 2026-09-23): no code change —
     make the CRM persona public + listed on each deployment (it needs no document search).
     DEPLOY CHECKLIST ITEM for FLI/FLF/Wrenly.
  2. (sync-introduced) branching loses parent search filters/tool states — a restricted
     parent can yield an UNRESTRICTED branch search. Fix: `handOffTo(newSessionId)` before
     navigation, read through a ref at click time (callback identity must stay stable).
  3. (PRE-EXISTING) CRM/Calendar tools keep `sessionmaker(bind=db_session.get_bind())`; for
     multi-tenant / non-default-schema sessions the bind is a Connection that
     `construct_tools()` closes before execution → `ResourceClosedError` (reproduced).
     Engine-bound default-schema sessions (our single-tenant deploys) are unaffected.
     Follow-up: open tenant-scoped sessions at execution time.
  Verified OK: 12 authz cases — foreign raw uploads / USER_FILE records rejected with
  absent/None/nonexistent `user_file_id`, id mismatches rejected, upload ownership from
  server-written metadata, branch copies server-stored descriptors after source-ownership
  check; empty-answer persistence fallback intact (fresh session); PSE image path uses the
  bounded/encoded request; next.config.js keeps upstream headers.

## Batch 4 — 5094e0f37f = upstream tip (2026-09-23, 35 commits, 35→0 behind; ~22 min) + b62b665e5a

- Conflicts: 10 (as probed). TAKE THEIRS: `litellm_singleton/config.py` — fork Ollama
  fail-fast fix (167df04c38) RETIRED: upstream #14964 seeds `model_cost` keys before
  `register_model` (no live `/api/show` probe) and tests it
  (`test_register_ollama_models_needs_one_pass_and_no_server`); measured 0.00s seeded vs
  ~2s per refused connect unseeded. Opal input-select unification (#14646/#14970) deleted
  InputComboBox → accepted deletes of `input-combo-box/{InputComboBox,OptionsList,types}`,
  take theirs on `SelectDropdown.tsx`, `input-single-select/validation.ts`,
  `InputComboBoxField.tsx` — fork opal deltas (`onClear`, `showAddPrefix`, isOpen
  validation skip) dropped; the only fork diff left in `web/lib/opal/` is a cosmetic
  `useClickOutside` default. Blends: `multi_llm.py` (fork kept; upstream `"stream"` in
  request_params; #14954 non-streaming `invoke()` still goes through `_completion`, so the
  Claude default + degrade retry apply), `packetProcessor.ts`/`streamingModels.ts`
  (import rename only).
- Out-of-marker fixes: fork CRM pickers migrated to `InputSingleSelect` (f9d2b0b56d:
  CrmContactsPage org filter uses id + upstream toggle-off to clear; OrganizationPicker
  keeps typed text local for server search, closed-set select; category fields
  `strict={false}` → `mode="open"`; fork InputMultiSelect `value=""`, `allowCustom` →
  `mode="open"`); connector catalog (#14993) `SOURCE_DESCRIPTION_KEYS` must cover every
  `ValidSources` → `googleCalendar` description in all 9 catalogs (460dd7fcbb).
- UX changes to eyeball: no explicit "Clear filter" row on the CRM org filter (toggle-off
  / empty text instead); OrganizationPicker reverts to the previous org if you type and
  leave without picking; upstream quirk — in open-mode category fields, typing an exact
  existing category and pressing Enter toggles it off to "".
- Then merged b62b665e5a (#15023, chrome extension only, 0 conflicts) on main → 0 behind.
- Verification: ruff clean; tsc 0 (TS 7.0.2); pytest 1265/1265 (fork suites + all
  llm); jest 277/279 (2 upstream opal tests timed out under load, 7/7 in isolation);
  `get_application()` + `check_router_auth` 566 routes; alembic single head `3f146f01df77`.
- DEPLOY FLAGS: image captioning no longer falls back to any vision model (#14965) — set a
  default vision model under Index Settings if prod relied on it; route
  `/admin/indexing/status` → `/admin/indexing-status` (redirect); optional env
  `PORT_SWAP_VERIFY_DOCS_PER_UNIT`, `PORT_SWAP_VERIFY_RETRY_DELAY_S`; Vercel AI Gateway
  provider; no migrations, no dependency changes.
- Post-batch on main: 42f18acdf3 carries per-chat search filters/tool states into a
  branched chat (Codex batch-3 SHOULD-FIX 2).
- Codex sanity check (astra medium): 1 sync-introduced + 2 pre-existing SHOULD-FIX.
  1. (sync-introduced) CRM category fields: `InputComboBoxField` commits every keystroke to
     Formik, so `InputSingleSelect` sees the typed text as the selection and Enter on a
     matching option toggles it OFF to "" (reproduced: "Journalist"→Enter→"", "Custom
     Category"→Enter→""). Create drops the category; edit silently keeps the old one.
     Upstream's own VoicePage has the same quirk. → fixed after the sync (see Post-sync).
  2. (PRE-EXISTING, upstream code) admin provider list/get/update serialization can reach
     `litellm.supports_reasoning` for unknown Ollama names → one live `/api/show` POST
     (~2s each) against `OLLAMA_API_BASE`, and the False result is cached without expiry.
     Retirement of fork 167df04c38 itself verified: fresh init 0.258s, zero POSTs, zero on
     re-registration and token-limit/image lookups. Follow-up only.
  3. (PRE-EXISTING) clearing an existing contact's category doesn't persist:
     `optionalText("")` → undefined → omitted → backend `exclude_unset=True` keeps the old
     value. → fixed after the sync (see Post-sync).
  Verified OK: 259 backend + 60 web targeted tests (catalog key parity), org clearing,
  remote org search selection + id mapping, non-streaming Claude invoke retries exactly
  once (100000 → None, stream=False, request metadata correct), Calendar routing.

## Post-sync (2026-09-23) — main at 0 behind upstream (b62b665e5a)

- Fixes on main after batch 4:
  - 42f18acdf3 — branched chats inherit the parent's per-chat search filters + tool
    states (`toolConfigurationRef.current.handOffTo(newSessionId)`; Codex b3 #2).
  - 539aa59e69 — fork `CrmCategoryField` wrapper for both CRM category fields: keystrokes
    stay in a local draft; commit on select/create or on blur/leave (trimmed,
    case-insensitive snap to an option's spelling); Escape/chevron discard the draft;
    option clicks can't commit-then-toggle. Upstream `InputComboBoxField` and `lib/opal/`
    untouched (Codex b4 #1). 10 Formik-level tests (5 fail against upstream's field).
  - 371e75b358 — `crmEditPayloads.ts`: emptied optional text fields send `null` so edits
    can clear them (contact: email, phone, title, location, linkedin_url, category,
    party_affiliation, us_state, principal, notes; org: website, sector, location, size,
    notes). Left: contact `source` / org `type` (no empty choice), org `name` (required).
  - Codex review (astra medium) of 539aa59e69 + 371e75b358: payload fix PASS (every nulled
    field clears through API + DB); category wrapper SHOULD-FIX — a pending draft survived
    external value changes / form reinit and could overwrite them on blur → fixed in the
    follow-up commit (draft dropped + select remounted on any non-self change; +2 tests).
    Not fixed (upstream Opal): IME Enter commits an unfinished composition in
    `selects/shared.ts` keyboard handling.
- `scripts/sync-verify.sh`: `SYNC_VERIFY_SKIP_UNIT=1`, `-o faulthandler_timeout=300` +
  `LITELLM_LOCAL_MODEL_COST_MAP=True` on pytest, new LLM/chat-fork/IMAP fork suite.
- Full backend unit suite on main (before the CRM UI fixes, which are frontend-only):
  10954 pass / 67 fail / 33 skip in 25:45, no hangs. All 67 environmental: craft sandbox /
  session / nextjs_dev (39), zoom (18, Windows Errno 22), simple_job_terminate (3),
  process_isolation (2), connector_download_limits (2, POSIX 0o600), sandbox_proxy (2),
  pptx, gitbook, save_chat csv.
- `sync-verify.sh --full` (SYNC_VERIFY_SKIP_UNIT=1) on main: 12 PASS (conflict markers,
  0 behind, tsc, next build, 6 fork pytest groups, ruff, alembic single head
  `3f146f01df77`), oxfmt SKIP (CRLF), secrets FAIL = benign: 0 hits in the 20 fork-authored
  commits; all hits are upstream test fixtures (PGPASSWORD=s3cret, hashed_password="unused",
  minioadmin) and the sync notes' mention of `AKIAIOSFODNN7EXAMPLE`.
- DECISIONS: email→CRM keeps running as the anonymous user — make the CRM persona public +
  listed on each deployment (no document search needed). Batch-2 caller-set Claude
  max_tokens cap reverted (63ec2361f2).
- DEPLOY CHECKLIST (FLI / FLF / Wrenly):
  1. CRM persona used by the email→CRM job: public + listed.
  2. Rebuild images/venv (markitdown 0.1.7, croniter 6.2.4, anyio 4.14.2); web `bun install`
     (TS 7 nightly, tsdown, removed deps).
  3. Migration `ad99acb9be41` (`user_usage` actor_kind/system_attribution, constraint +
     index recreate — bounded, no backfill); merge revision `3f146f01df77` is the head.
  4. IMAP now verifies TLS certs (WorkMail fine; self-signed servers fail fast).
  5. Image captioning no longer falls back to any vision model — set a default vision
     model in Index Settings if prod relied on it.
  6. New optional env (all defaulted): `ZOOM_TRANSCRIPT_LAG_BUFFER_HOURS`,
     `REDIS_SOCKET_CONNECT_TIMEOUT`, `REDIS_SOCKET_TIMEOUT`,
     `OUTLOOK_CONNECTOR_ATTACHMENT_SIZE_THRESHOLD`, `AIRTABLE_ATTACHMENT_SIZE_THRESHOLD`,
     `DROPBOX_CONNECTOR_SIZE_THRESHOLD`, `PORT_SWAP_VERIFY_DOCS_PER_UNIT`,
     `PORT_SWAP_VERIFY_RETRY_DELAY_S`.
  7. `/admin/indexing/status` → `/admin/indexing-status` (redirect in place).
  8. MinIO image in `docker-compose.prod-tunnel.yml` moved to digest-pinned
     `quay.io/minio/minio:RELEASE.2025-09-07T16-13-09Z-cpuv1` (Docker Hub withdrew
     minio/minio → 401). `onyx.service` only pre-pulls app images, so `up -d` pulls MinIO
     on first start after deploy — the host needs quay.io egress; MinIO minor release bump,
     data volume unchanged.
- FOLLOW-UPS (not done): Claude degrade-retry doesn't recover on context overflow
  (Codex b2 #2, pre-existing); `_run_attempts(None)` restarts the option ladder (Codex b1
  NIT); CRM/Calendar tool sessionmaker keeps a Connection bind (multi-tenant only, Codex b3
  #3); unknown Ollama names probe `/api/show` during admin provider serialization (Codex b4
  #2, upstream code); fork `cryptography==46.0.5` pin is dead (uv override → 48.0.1);
  `test_legacy_model_clamps_to_registry_limit` depends on the live litellm price list; fork
  `InputMultiSelect` → upstream Opal `InputMultiSelect`; revert b4a033ab62 cosmetics
  (~70% of this sync's conflicts).

### Whole-sync Codex review (gpt-6-astra, HIGH) — 3 SHOULD-FIX + 1 NIT, no blockers

Ran read-only on main at 1473437536 over `pre-sync-backup-2026-09-23..main`. Verified OK: 701
targeted backend + 259 web tests; all 113 fork Python modules import; ruff; `check_router_auth`
on 566 routes; CRM category commits + optional-field clearing; all CRM packet dispatch sites
and the 7 CRM/Calendar replay paths; Calendar registration/credentials/scopes/callback/catalog;
9 fork i18n keys in all 9 catalogs; custom jobs, email triggers, IMAP TLS/timeout/parsing/
retention, encryption, web-search images; file-reference hardening; empty-answer fallback
(fresh session); Claude non-streaming fallback + backoff→token-fallback probes; explicit
token allowances preserved; alembic single head, all 34 fork migrations connected; navigation
headers, OAuth owner checks, whitelabel, full_name, timezone, hashless Dockerfile installs,
Windows scripts; oxlint fork globs match existing files.
1. (PRE-EXISTING, deploy) tunnel compose still used Docker Hub `minio/minio` (401; upstream
   #14689 fixed only upstream's compose files) → FIXED e0cf61ba9f; deploy checklist item 8.
2. (SYNC-INTRODUCED by 42f18acdf3) branch hand-off read the config/project refs AFTER awaiting
   the fork request → navigating mid-request gave the branch another chat's filters
   (reproduced) → FIXED e0cf61ba9f (snapshot before the first await).
3. (PRE-EXISTING, also upstream) stream retry tuple has LiteLLM `Timeout` but `_completion()`
   converts it to `LLMTimeoutError`, so connection-setup timeouts never retry (reproduced:
   1 provider call, 2 configured retries). NOT fixed: enabling it would triple wall-clock on
   a genuinely hung provider (timeout × 3); decide deliberately. Follow-up.
4. (NIT, PRE-EXISTING) CRM models omit 6 migration-created indexes (lower(name)/lower(email),
   attendee interaction_id, 3 `search_tsv` GIN) — metadata-created DBs differ; migrated DBs
   fine. Follow-up.

# 2026-11-30 sync (2,065 commits behind at start; safety branch `pre-sync-backup-2026-11-30`)

Process this time: no human decision point. One Fable agent per batch does analysis +
implementation in a worktree; Codex (gpt-6.2-astra, high) reviews each batch BEFORE the next
one starts (blocking, not concurrent); MUST-FIX findings are fixed and re-checked first.
Batches are sized by conflict budget (~20-25 conflicted files), not commit count — total
conflict density is low (144 conflicted files over the whole range).

## Batch 1 — f1fc2cdde2 (2026-11-30, 150 commits, 2065→1915 behind; ~45 min merge + review/fix loop)

- Merge commit 290436ca5d; follow-ups a78f20f4b0, e0f5acf34d, d87abb1724, 51a13b82d5.
- Conflicts: 21. New (not in the recurring table): `backend/onyx/access/access.py`
  (upstream session-scoped CHAT_IMAGE_GEN check + fork chat-upload owner check + CRM
  profile-picture branch), `web/src/lib/app/components.tsx` + `WelcomeMessage.tsx`
  (whitelabel re-applied to upstream's `Logo`/`FoldableLogo` split), `web/src/lib/constants.ts`
  (fork cookie names), `CreateCredential.tsx` (`GoogleCalendarMain` import),
  `test_multi_llm_stream_retry.py` (both test sets), `imap/connector.py` (upstream port
  constant + fork socket timeout). Accepted deletes: `[ccPairId]/lib.ts`, `FormContext.tsx`,
  `pages/utils/hooks.ts` (Calendar helpers moved to fork-owned `web/src/lib/googleCalendar.ts`).
- Deviations from playbook defaults: KEPT `web/src/refresh-components/inputs/InputSelect.tsx`
  (+ restored `InputSelectField.tsx`) although upstream deleted it — ten CRM files use it;
  breaks if upstream deletes `LineItem` or `inputs/styles`. Follow-up: migrate CRM off it.
  RETIRED the fork Opus 5/5.5 token-limit override in `model_capabilities.py` — the vendored
  catalog (`backend/onyx/llm/price_table/`) has all 14 names with the same limits (Codex
  verified 1,000,000 in / 128,000 out; the Opus 5.5 always-thinking rule is still there).
- Out-of-marker fixes: typed connector configs (`google_calendar/config.py` new, registry,
  `ImapConnectorConfig.lookback_days`); `custom_jobs/steps/summarize_weekly_content.py` moved
  from removed `llm.invoke(messages)`/`response.choice` to `GenerationRequest`; alembic merge
  `ce05f5c5ee6a` (890a8be0ea88 + f2f750c267ba); CRM UI `InputSingleSelect` →
  `InputSingleComboBox`, option `label` → `title`, `SettingsLayouts.Header` `rightChildren` →
  `actions`, new `comboBoxTabLeave.ts`; `.oxlintrc.json` fork glob → `**/form/gcalendar/**`.
- New upstream patterns:
  - Admin connector pages moved to `web/src/views/admin/connectors/` (single-form creation);
    connector types to `web/src/lib/connectors/types/{form,connectorConfig,credentialJson}.ts`;
    fork `pages/gcalendar/` now `views/admin/connectors/AddConnectorPage/form/gcalendar/`.
  - Every connector needs a typed `config_class` (`<connector>/config.py`); every fork
    connector kwarg must be mirrored there (`test_connector_config_models.py` enforces it).
  - LLM API: `invoke`/`stream` take `GenerationRequest`; old chunk APIs are
    `invoke_raw`/`stream_raw`; `LitellmLLM(timeout=)` and the request-params context variable
    are gone; terminal errors go through `_as_onyx_llm_error`. Any-typed fork callers hide this.
  - Generated chat files (`FileOrigin.CHAT_IMAGE_GEN`) are session-scoped: stamped with
    `chat_session_id`, readable only by readers of that chat. ANY fork feature that copies or
    re-references chat content across sessions (chat fork) must copy + re-stamp — see Codex below.
  - Splitting a merge commit from follow-ups: `git merge-tree --write-tree` gives the
    machine-merged tree to reset follow-up paths in the index.
- Verification (agent): ruff clean; ty gate PASS (69 production / 121 tests, no baseline
  update, ty 0.0.63); fork + blended suites 1563 passed; wider sweep 1040 passed / 2 failed
  (`test_save_chat.py::test_csv_file_type` known Windows; NEW
  `open_url/test_onyx_web_crawler_body_bounds.py::test_stalled_body_hits_configured_deadline_before_read_timeout`
  — upstream-only code, 8.0s vs <4s, not confirmed on Linux); `get_application()` +
  `check_router_auth` 575 routes; alembic single head `ce05f5c5ee6a`; tsc 0 (TS 7); jest 46
  suites 500/500. NOT RUN: `tests/external_dependency_unit`, next build, oxfmt, full unit suite.
- DEPLOY FLAGS: migrations df879de08494, ac05f4a21dbd, 25053020dd5a (strips credential keys
  from ClickUp/HubSpot/Document360/Guru connector configs), 890a8be0ea88 (drops
  `search_settings.embedding_precision`; Vespa schema hard-codes `tensor<float>` — check no
  prod row uses BFLOAT16 first), merge ce05f5c5ee6a. Python: msal 1.37.0, urllib3 2.8.0,
  cryptography 50.0.0, nltk removed ⇒ venv rebuild. Web: dompurify 3.4.15, sharp 0.35.4 ⇒
  bun install. Env: `NEXT_PUBLIC_DO_NOT_USE_TOGGLE_OFF_DANSWER_POWERED` removed (replaced by
  EE-only `HIDE_ONYX_BRANDING`); new optional `OPEN_URL_MAX_HTML_SIZE_BYTES`,
  `OPEN_URL_MAX_PDF_SIZE_BYTES`, `OPEN_URL_BODY_DEADLINE_SECONDS`,
  `OPEN_URLS_MAX_URLS_PER_REQUEST`. Images: code-interpreter 0.4.8 (tunnel compose uses
  `:latest`). User-visible: connector creation is one form; connector configs strictly
  validated; generated images readable only by chat readers; `Logo` shows the whitelabel
  initial in every icon slot (incl. Craft).
- Codex review (astra high), round 1 on the merge — ISSUES, 2 MUST-FIX sync-introduced, both
  from upstream's session-scoped generated files meeting the fork's chat fork:
  1. a branch copied a generated file's metadata unchanged → legacy unstamped copy readable
     by any authenticated user with the id; stamped copy still tied to the source chat.
  2. a branch kept the source's generated-image id/URL → readers of a shared branch got 404,
     and deleting the source broke the branch.
  Plus NIT (sync-introduced): add-connector header icon used the whitelabel name, the
  description said "Onyx" → fixed 981f070399.
  Round 2 on fix 93b085ba19 — 1 and 7 closed; still open: a tool response merely NAMING a
  generated file from another private chat got copied into the branch (branch readers gained
  access); source URLs survived in `prefill_message` and reasoning; reference-only /
  response-only image ids unmapped; hard delete left tool-only copies; blanket id string
  replacement. → fixed e3d4ca7f3f + 78bdf06646: only typed fields of the producing tool are
  read; an output is copied only if stamped with the source (or caller-owned fork lineage, or
  legacy unstamped), an input only if stamped with the source; two-pass copy-then-write with
  the id map applied to typed fields, tool responses, message text, reasoning, summary and
  `prefill_message`; ids rewritten only as typed values and in `/api/chat/file/<id>` paths;
  hard delete removes the session's own stamped tool-written files (keeps other-stamped,
  legacy, promoted-to-UserFile and incognito-stamped). 16 tests in `test_chat_fork_files.py`
  (real predicates via SQLAlchemy's criteria evaluator).
  Accepted gaps: bare ids in prose not rewritten; custom-tool CHAT_UPLOAD `file_ids` still
  shared by reference; branches created before the fix are not migrated; each branch now
  duplicates generated blobs. Integration `test_chat_fork.py` + external-dependency access
  tests NOT RUN (Docker down) — run them before deploying.
  PRE-EXISTING follow-ups from the same review (not fixed in the sync):
  - Calendar offers Auto Sync on Business tier but `connector_credential_pair.py:777` rejects
    it with 400 → drop Calendar from `validAutoSyncSources` (`web/src/lib/types.ts`).
  - Calendar admin OAuth success redirects to `/user/connectors` (no such page); the
    admin-flow cookie is never set by the OAuth starter.
  - Claude degrade retry keys on the literal text `max_tokens`; Bedrock's
    `ContextWindowExceededError("Input is too long")` returns CONTEXT_TOO_LONG after one call
    with the automatic 100,000 allowance.
  - A timeout during stream SETUP bypasses the first-chunk retry budget (`_completion` maps
    it to `LLMTimeoutError`; the retry tuple only accepts the raw litellm timeout).
  - S3 can retain an object when the file-record commit fails after upload
    (`file_store.py:394/508`); now also applies to branch copies.
  Round 3 on e3d4ca7f3f + 78bdf06646 — cross-chat leak closed; still MUST-FIX: the new
  hard-delete cleanup destroyed image bytes a pre-fix branch still referenced and widened
  the partial-erase window on a storage error; File Reader replay kept the source `file_id`;
  discovery missed chat-file links in retained text/prefill (sibling-response images) and
  whitespace-padded `reference_image_file_ids`. → 5167b2895c takes the hard-delete cleanup
  back OUT (delete functions byte-identical to 981f070399; orphaned branch copies cost
  storage only, like upstream's originals — follow-up), 744fbcb1e6 remaps File Reader
  `file_id` (arguments + saved JSON), eb49862d05 treats `/api/chat/file/<id>` links in path
  texts and prefill as input candidates (copied only when CHAT_IMAGE_GEN stamped with the
  source) and strips reference ids.
  Round 4 (bounded gate) on eb49862d05 — A/B/C verified closed, 34/34 tests; 1 MUST-FIX:
  a link spelling `%00` reached the DB lookup (psycopg2 raises → fork aborts); 1 SHOULD-FIX:
  a percent-encoded id digit earned a copy but the link was not rewritten. → fixed by the
  orchestrator (decoded ids must be plain tokens; rewriting decodes like discovery; 2 tests
  that fail on eb49862d05). Not re-reviewed on its own — included in batch 2's Codex scope.
  More follow-ups logged by rounds 3-4 (not fixed): upstream's image-edit tool loads a
  reference image from storage without checking the caller's read access
  (`image_generation_tool.py:272`, pre-existing upstream — worth reporting upstream); a
  cited legacy CSV is deleted via its raw message descriptor regardless of stamp
  (pre-existing); URL matcher can touch a path-shaped query value / JSON key (nit).
- LESSON: one upstream access-model change (session-scoped generated files) cost four
  review rounds in a fork feature that had NO conflict in the file where the damage was
  (`db/chat.py` conflicted on imports only). When upstream changes an access rule, list
  every fork feature that copies/shares the governed objects and review those first.

## Batch 2 — 23faf7ccb5 (2026-11-30, 120 commits, 1915→1795 behind; ~32 min merge)

- Merge commit 3c051d7b2b; follow-ups f262d205f0, 5b0ba2323f, b5e072ba3f.
- **DEPLOY BLOCKER — upstream REMOVED VESPA (#15336).** The API server now needs OpenSearch
  (`opensearchproject/opensearch:3.6.0`, 2 GB heap) or `DISABLE_VECTOR_DB=true`. The fork's
  `docker-compose.prod-tunnel.yml` still runs `vespaengine/vespa` with
  `ONYX_DISABLE_VESPA=false`, and `scripts/run_infra.ps1` starts a compose service `index`
  that no longer exists. The Vespa→OpenSearch migration task is removed in the same range,
  so prod boxes must EITHER run the migration on a build that still has it (batch 1 tip
  `6742ff8272` or earlier) BEFORE upgrading, OR re-index from scratch after. Neither file
  was changed during the sync — decide the migration path first.
- Conflicts: 25 (as probed). New (not in the recurring table): `llm/utils.py` (TAKE THEIRS —
  upstream #15498 moved error classification to `llm/exceptions.py`; the whole fork delta —
  access-denial detection, 503/timeout texts — was ported there), `web/src/lib/types.ts`
  (TAKE THEIRS — `ValidSources` moved to `lib/connectors/types/source.ts`, `GoogleCalendar`
  re-added there), `lib/connectors/credentials.ts` + `types/credentialJson.ts` +
  `components/admin/connectors/CredentialForm.tsx` (ACCEPT DELETE — Calendar spec and types
  ported to `web/src/lib/credentials/{constants.ts,types/credentialJson.ts}`),
  `ChatPreferencesPage.tsx` (fork CRM settings onto Opal `Collapsible`), `google_kv.py`
  (upstream credential families + fork `get_calendar_service`), `googleConnector.ts`,
  `app_base.py`, `beat_schedule.py` (custom-jobs block kept; Vespa migration task dropped),
  `app_configs.py` (WHITELABEL_NAME kept; VESPA_* gone), `settings/store.py`,
  `chat_backend.py` (`CurrentStreamInfo` + fork chat-fork models), `process_message.py`
  (fork try/except + upstream `llm.redact_error`), `useChatSessionController.ts` (fork
  `!ownedByLocalSend` guard on upstream `current_stream`), `FileCard.tsx` (fork "Index for
  later" + upstream `IconLoader`/`isFilePending`), `AddConnector.tsx`, `CreateCredential.tsx`.
- Out-of-marker fixes: `session_loading.py` — upstream #15099 removed `turn_tool_packets`;
  7 fork CRM/Calendar replay branches still used it (NameError → every saved CRM/Calendar
  tool call would vanish from reloaded chats; found by ruff F821, no conflict). Fork
  chat-fork route `get_processing_run_id` → `get_processing_stream_id`. `GOOGLE_FAMILY_SCOPES`
  names Gmail + Drive only (otherwise shared family credentials would request the fork's
  Calendar scope) + 1 test. Integration `test_chat_fork.py` moved from removed
  `mock_llm_response` to the mock LLM server. Alembic merge `8430ebb88b2d`
  (b3e7c1d9a4f2 + ce05f5c5ee6a). ruff I001 ignore for two upstream tests (fork root
  `scripts/` flips `from scripts import x` to first-party).
- New upstream patterns:
  - Upstream MOVES fork-modified code to new files; the conflict shows as "ours vs empty".
    Port the delta, then compare `git diff --numstat` of the fork delta before/after.
  - Run `ruff check backend/` BEFORE reading auto-merges: F821 finds removed-name breaks in
    fork branches of upstream files.
  - Every fork `ValidSources` member needs a `CREDENTIAL_SPECS` entry
    (`web/src/lib/credentials/constants.ts`) or the create form skips the credential step.
  - Chat processing is tracked per STREAM (`current_stream`, `get_processing_stream_id`),
    not per run; stop is scoped per stream (#15497).
  - Credential families (#15204-#15208): Gmail/Drive share credentials; Calendar is outside
    every family by design.
  - cc-pair access filter / data-access table / connector manage roles / SYNC_RESTRICTED
    (#15280, #15292-#15295) — flag `ENABLE_CC_PAIR_ACCESS_FILTER` off by default; Calendar
    search still scopes by cc-pair creator.
  - Knowledge-graph code and `MOCK_LLM_RESPONSE` removed; chat send waits for file processing.
- Verification (agent): ruff clean; ty gate PASS (69/121, none new, no baseline update);
  fork suites 553 passed; blended areas 1888 passed / 1 failed (`test_save_chat.py::test_csv_file_type`,
  known Windows); connector framework/credentials/celery 466 passed; `test_chat_fork_files.py`
  21/21; `get_application()` + `check_router_auth` 569 routes (579 with custom jobs on);
  alembic single head `8430ebb88b2d`; tsc 0 (TS 7.1.0-dev.20260916.1); jest 50 suites 534
  passed; oxlint 2 errors (existing fork a11y). NOT RUN: `tests/external_dependency_unit` +
  integration (Docker down — the migrated `test_chat_fork.py` is unexecuted), next build,
  oxfmt, full unit suite, browser check of the Calendar credential page.
- DEPLOY FLAGS (besides Vespa): migrations b7c2e4f1a9d3, 3067343245d1 (drops OpenSearch
  migration tables), 38720c9e7f8f, 2adc6821bab2, b3e7c1d9a4f2, merge 8430ebb88b2d. Python:
  litellm 1.93.2, pypdf 6.19.0, authlib 1.8.0 (+joserfc 1.7.5), sentence-transformers 5.6.0.
  Web: next 16.3.8, sharp 0.35.5. Env removed: all `VESPA_*`, `ONYX_DISABLE_VESPA`,
  `ENABLE_OPENSEARCH_*`, `KG_*`, `MOCK_LLM_RESPONSE`; new optional `S3_LEGACY_ENDPOINT_URL`,
  `CONNECTOR_CHECKS_ENABLED`, `ENABLE_CC_PAIR_ACCESS_FILTER`. Images: code-interpreter 0.4.9;
  new optional SeaweedFS `object-store` (MinIO stays the default).
- Codex review (astra high): verdict ISSUES, but after triage NOTHING was fixed in the sync
  (Matt, 2026-11-30: Astra findings are advisory — skip edge cases, intended behaviour and
  "technically true but who cares"; no re-review loops). Verified OK by Codex: 271 targeted
  tests incl. 21 chat-fork file tests; batch-1 link fix 2c98055269 closes both problems; all
  7 CRM/Calendar replay branches build the same packets as before; LLM port keeps
  access-denial, quota vs throttling, 503 backoff, timeout and Claude max_tokens handling;
  Calendar credential spec/forms/types intact and Gmail/Drive family consent excludes the
  Calendar scope; fork route conflict-during-generation guard; alembic single head, 493
  revisions reachable; 579 routes pass auth check; 9 locales × 5,786 keys; no markers.
  Findings logged as follow-ups (all only bite with features the fork does not use today):
  1. Calendar search (`db/calendar.py:198`) scopes by `creator_id` only and ignores the new
     cc-pair data-access rule — matters only with `ENABLE_CC_PAIR_ACCESS_FILTER=true`.
  2. A `SYNC_RESTRICTED` Gmail pair feeding the email→CRM job would expose subjects/addresses
     in the CRM email queue to curators outside its groups — don't point email→CRM at a
     restricted pair until the queue carries access rules.
  3. Google Docs custom-job step + job validation require credential source GOOGLE_DRIVE and
     reject a Gmail-origin shared "family" credential (`google_doc_output.py:43`,
     `custom_jobs/api.py:287`) → use `is_credential_usable_for_source` +
     `to_source_credential_json`. Drive-origin credentials still work.
  4. An attached INDEXING file deleted in another tab blocks Send (upstream guard).
  5. Onyx's own total-deadline `LLMTimeoutError` shows the fork's "provider did not respond"
     text (`llm/exceptions.py:410`) — wording only.
  6. `scripts/run_api_server.ps1` / `run_bg_jobs.ps1` still set the dead
     `ENABLE_OPENSEARCH_INDEXING_FOR_ONYX` — clean up with the Vespa→OpenSearch dev-infra work.
  7. (pre-existing) overlapping streams in one chat: A's cleanup deletes B's processing
     marker, so the chat-fork guard can miss an active stream.
  8. (pre-existing) two raw files with the same basename dropped together: one stays
     UPLOADING (client matches temp ids by filename, `providers.tsx:344`).

## Batch 3 — 2d167c6ce9 (2026-11-30, 250 commits, 1795→1545 behind; ~36 min merge)

- Merge commit 987afb2879; follow-ups 8f8d4015f5, 3934fd7133, 58774f0e02, 3a70a971dd,
  0716245bfc, 0617027b20.
- Conflicts: 22 (as probed). New (not in the recurring table): `google_utils/resources.py`
  (upstream file + `GoogleCalendarService`; fork-only `RefreshableDriveObject` retired,
  unreferenced), `imap/config.py` (upstream field policies + fork `lookback_days` with a
  SCOPE policy), `tools/built_in_tools.py` (TAKE THEIRS — `CITEABLE_TOOLS_NAMES` moved to
  `tools/constants.py`, CRM entry ported there), `chat/llm_loop.py` (`timezone` kept;
  `should_cite_documents` dropped per #15592), `db/chat.py` (all fork chat-fork code +
  upstream chat-history block; fork delta numstat identical 1017/8), `lib/utils.ts` (fork
  `cn`, 8 CRM files), `form/FieldRendering.tsx` (upstream `InputNumber` + fork
  `min={field.min ?? -1}`), `lib/settings/svcSS.ts` (TAKE THEIRS — upstream tolerates 404
  itself now; fork delta retired). Accepted deletes: `Dropdown.tsx`, `TimeRangeSelector.tsx`,
  `form/inputs/NumberInput.tsx`, `AddConnector.tsx` (whitelabel `brandName` ported to
  `components/AddConnectorWrapper.tsx`).
- Deviations from playbook defaults:
  - **`LICENSE_ENFORCEMENT_ENABLED=false` kept as a FORK opt-out** (3a70a971dd). Upstream
    #15640 removed the variable and loads EE code whenever present; fork prod sets it to
    `false` for MIT-only (EC2 guide, env template). With it, `is_ee_available()` returns
    False (3 tests). Retire by deleting one block to adopt upstream's model.
  - **Upstream's new agent hooks HELD BACK**: `.claude/settings.json` and `.codex/hooks.json`
    (Stop/UserPromptSubmit hooks that run pre-commit on every file a turn changed and block
    the stop on findings). The hook script and AGENTS.md text are merged; the two config
    files stay at the fork's version. Owner decision; apply with
    `git checkout upstream/main -- .claude/settings.json .codex/hooks.json`. These files will
    show up as fork deltas in later batches.
- Out-of-marker fixes (none had a conflict marker):
  - 8f8d4015f5 — upstream #15512: `tool_definition()` returns `ToolDefinition`; six CRM tools
    + `search_calendar` still returned dicts (any chat with them attached would break).
    Found by ty.
  - 3934fd7133 — upstream #15496: chat summaries are SUMMARY rows with cutoff `chat:<id>`;
    the chat fork's integer comparison never matched, so a branch of a summarized chat lost
    its summary. NO conflict/test/ty signal. Now copied as a SUMMARY row with a remapped
    cutoff; unit + integration tests updated.
  - 58774f0e02 — field policies for the Calendar connector config (#15556 test).
  - 0716245bfc — upstream #15525: an open Opal dropdown swallows Escape at the window, so
    `CrmCategoryField`/`PrincipalPicker` saved a discarded draft; new `useEscapeInside`.
  - 0617027b20 — alembic merge `9bef83eb2bfa`; ruff I001 ignore for one upstream test.
- New upstream patterns:
  - Every fork connector config field needs a `FieldPolicy` (upstream edit planner:
    narrowing `lookback_days` requests a prune, widening a backfill); every fork Tool returns
    `ToolDefinition`.
  - Upstream now ships agent hooks and edition gating in the repo — check `.claude/`,
    `.codex/` and env-var removals each batch.
  - A wrapper's React key handler cannot see Escape while an Opal dropdown is open.
  - Main needs `web/lib/shared` rebuilt (new `contracts` export) or tsc reports ~650 false
    errors.
  - Fleet-telemetry tests (46, `os.uname`) join the Windows-only failure set.
- Verification (agent): ruff clean; ty gate PASS (69/121, none new); fork suites + blended
  areas 3728 passed, 50 failed + 7 errors ALL Windows-only (46 fleet-telemetry `os.uname`, 8
  process_isolation, save_chat csv, crawler body-bounds); re-run after final edits 414 passed
  (chat-fork files 21/21); `get_application()` + `check_router_auth` 593 routes (603 with
  `LICENSE_ENFORCEMENT_ENABLED=false` + custom jobs); alembic single head `9bef83eb2bfa`; tsc
  0 (TS 7.0.2); jest 71 suites 718/720 → the 2 failures fixed, CRM re-run 68/68; oxlint 2
  existing fork a11y errors. Installed into main's venv: `pexpect==4.9.0`,
  `ptyprocess==0.7.0`. NOT RUN: external_dependency_unit + integration, next build, oxfmt,
  full unit suite, browser checks.
- DEPLOY FLAGS: migrations 84c15650b1ad, e22aca06966a (**rewrites `chat_message`: column
  type change under an exclusive lock** — plan downtime), 47af2651bf8b, 1b26b1dfdc54,
  7c3e9a2d41f6, 90dceb6cd426, 50bbc151ad39, c842ec4b17f4, b88ad1941716, 078171a436f9,
  14846d586881, c4d8e2f1a9b3, bcf79eb7d0a8, b6d920407aa6 (Basic users can create API keys),
  0140c82e8a7f, merge 9bef83eb2bfa; tenants af8d808d89dd. **New telemetry (#15434): unless
  `DISABLE_TELEMETRY=true`, each process and a beat task send instance and connector-setting
  counts to telemetry.onyx.app — fork env files do not set it.** Env removed:
  `ENABLE_PAID_ENTERPRISE_EDITION_FEATURES`, `MAX_DRIVE_WORKERS`,
  `HYBRID_SEARCH_SUBQUERY_CONFIGURATION`; new optional `ONYX_AIRGAPPED`,
  `ONYX_TELEMETRY_ENDPOINT`. OpenSearch: `title_vector` dropped, quantization-only reindex
  copies vectors, custom CA trust. Deps: `onyx-devtools` 0.13.10 (dev); web `tinypool` 2.1.2
  override. User-visible: connector creation runs credential checks first; "Auto" model
  mode; Firecrawl search provider.
- Codex review (astra high, strict brief: fork's normal configuration only): 1 MUST-FIX,
  nothing else. Add Connector's new typed-account form sent Google Calendar to a generic
  `google_tokens` field instead of the OAuth-app-JSON / service-account upload →
  `ValidSources.GoogleCalendar` added to `OWN_ACCOUNT_SETUP`
  (`AddConnectorPage/newAccount.ts`) + selector test (fixed by the orchestrator, jest 2/2).
  **Every fork Google-style source must be in `OWN_ACCOUNT_SETUP`.** Verified OK by Codex:
  874 targeted tests; all 7 fork tools' provider schemas identical to pre-batch; chat-fork
  summary remap across two successive forks; empty-answer persistence, timezone, capacity
  and permission errors; app factory 606 routes with the license opt-out / 736 without; KMS
  envelope round trips; 9 edit-planner cases; all 5 custom-job tasks registered in both
  worker apps; no removed imports/arguments across 48 fork backend files; alembic single
  head, 509 revisions.

## Batch 4 — fac3c16ac5 (2026-11-30, 300 commits, 1545→1245 behind; ~33 min merge)

- Merge commit 52b0472ff3; follow-ups 58c4a058e9, ce1b633461, 8a170e78af, cdfe5e33bd,
  827e92a418, 3583b1d09f.
- Conflicts: 31 (as probed).
  - KEEP OURS on purpose: `.claude/settings.json`, `.codex/hooks.json` (stays deleted) —
    upstream agent hooks still held back. Upstream added in this range: SessionStart +
    UserPromptSubmit hook `ensure_latest_main.py`, PostToolUse hook `opal_migrate_on_edit.py`,
    `statusMessage` fields. Scripts are merged but inactive.
  - Blends: `google_utils/resources.py` (upstream `get_google_service(GoogleService.X)`; fork
    adds `GoogleService.CALENDAR` + overload + `GoogleCalendarService`; fork per-service
    getters RETIRED), `google_kv.py`, `multi_llm.py` (fork `_run_attempts`, auto max_tokens,
    capacity ladder, `find_access_denial` + upstream `check_cancelled()` everywhere upstream
    had it; new `_sleep_unless_cancelled` replaces the backoff `time.sleep` so Stop wakes it),
    `web/.oxlintrc.json` (ours + upstream blocks + a fork baseline downgrading three new
    design rules to warn for 49 CRM files), `[connector]/auth/callback/route.ts` (upstream
    route-param routing with `google-calendar` accepted; fork cookie tail retired — closes the
    batch-1 follow-up about the redirect to non-existent `/user/connectors`),
    `toolDisplayHelpers.tsx` (`getToolIcon` returns components; CRM → `SvgUser`, Calendar →
    `SvgCalendar`), `credentials/constants.ts` (`google_calendar: GOOGLE_ACCOUNT_SPEC`),
    `position/hooks.ts` + `AppSidebar.tsx` (`"crm"` beside upstream's `"plugins"`),
    `ChatPreferencesPage.tsx`, `AddConnectorWrapper.tsx`.
  - TAKE THEIRS: `model_capabilities.py` + `test_reasoning_capabilities.py` — upstream #16063
    carries the Opus 5.5 always-thinking rule itself now (fork delta 260d37ad50 fully
    RETIRED); `newAccount.ts` (`OWN_ACCOUNT_SETUP` is gone upstream; batch-3 fix superseded);
    cosmetic: `ImageToolRenderer.tsx`, `InfoBlock.tsx`, `AddOpenAPIActionModal.tsx`,
    `EditCredential.tsx`, `credentials/svc.ts`, `CreateCredential.tsx`, `icons.tsx`.
  - Accepted deletes: `MCPApiKeyModal.tsx`, `useContentSize.ts`, `MCPActionCard.tsx`,
    `ToolItem.tsx`; `lib/sources.ts`, `lib/googleConnector.ts`,
    `credentials/types/credentialJson.ts` (Calendar parts ported).
- Out-of-marker fixes (none had a conflict marker):
  - 58c4a058e9 — Calendar connector + Google Docs custom-job step imported the removed
    Google getters (import failure; found by grep).
  - ce1b633461 — upstream #16000 gives chat-file loader workers no Session; the fork
    raw-upload fallback in `chat_utils.py` still used `db_session` (ruff F821);
    `chat_file_utils.py` imported `fetch_default_llm_model`, removed by #16155 (API server
    would not start; ty). Stored count now read on the request thread; estimate uses a
    tokenizer built once there.
  - 8a170e78af — Calendar onto upstream's Google account model:
    `form/gcalendar/GoogleCalendarOAuthSetup.tsx` via `OwnAccountSetup`; old
    `GoogleCalendarPage`/`Credential` removed; metadata entry in `lib/connectors/constants.ts`;
    backend key validation names Calendar.
  - cdfe5e33bd — every connector-form label is a message key now; fork IMAP `lookback_days`
    and Calendar description added to all 9 catalogs (only signal: `connectorCopy.test.ts`).
  - 827e92a418 — CRM renderer import rename, `TagManager` popover width, whitelabel
    `Truncated` → `OverflowText`.
  - 3583b1d09f — alembic merge `14c3734a3998` (9bef83eb2bfa + e38f8193dd32).
- New upstream patterns:
  - Every fork connector-form string must be a catalog key in all 9 locales.
  - Fork-only UI needs a baseline entry for upstream's new design lint rules.
  - Chat loader workers get no Session; `load_chat_file` takes scalars only.
  - LLM calls are cancellable: any fork sleep/retry must check the signal.
  - #16155 inlined ~45 forwarding helpers; ty and grep were the only signals.
  - Chat response items, checkpoints and execution metadata tables are schema-only so far.
    WHEN UPSTREAM STARTS WRITING THEM, THE CHAT FORK MUST COPY THEM.
- Verification (agent): ruff clean; ty gate PASS (69/121, none new); fork suites 602 passed;
  blended areas 2329 passed / 1 failed (save_chat csv, Windows); re-run after final edits 825
  passed / 2 failed (`test_simple_job_terminate.py`, Windows) + 22 new backoff/cancel tests;
  `get_application()` + `check_router_auth` 637 routes (647 with the license opt-out + custom
  jobs); alembic single head `14c3734a3998`; tsc 0 (TS 7.1.0-dev.20260916.1); jest 62 suites
  544/544; oxlint 2 existing fork a11y errors. NOT RUN: external_dependency_unit +
  integration, next build, oxfmt, full unit suite, browser check of the Calendar form.
- DEPLOY FLAGS: migrations 131ed5e307a4, 1c7b6cce66ac, 1de9382bb263, 4d8453213439,
  6b4e821c0a93, 6f888c8ff904, 7a03b6e90c12, 8f4f81f43494, 9d8f310ac672 (new columns + FKs on
  chat tables; `tool_call.tool_id` nullable), a27d64f7b810, aac91dfef2c7, b034d72b7abe,
  b71e3a9d2c04, c3d9a1f4b7e2, c7e1a2f4b9d3, c82f4a0e3d15, c92b67e56ec4, d29117d86fdd,
  e38f8193dd32, e7a3c1f5b2d4, ee7680aff413, merge 14c3734a3998. Python: pillow 13.0.0,
  certifi 2026.10.19, regex 2025.11.3. Web: pdfjs-dist 6.3.289, react-pdf 11.0.0, storybook
  10.6.2 ⇒ bun install. Compose: `mcp_server` runs by default (`MCP_SERVER_ENABLED` default
  true) and nginx depends on it — the tunnel compose is safe (`run-nginx.sh` treats unset as
  disabled); fresh installs default to SeaweedFS with `MINIO_REPLICAS=0`. Env: new optional
  `LOCAL_EMBEDDING_MODEL_STARTUP_TIMEOUT` (**API server now waits for a self-hosted embedding
  model and FAILS STARTUP on timeout**), `SKIP_SPREADSHEET_CONTENT`,
  `TABULAR_RECHUNK_ENABLED`, `PERMISSION_SYNC_TIMEOUT_SECONDS`. User-visible: Google service
  accounts are typed into the connector form; password reset signs out other sessions;
  MCP/OpenAPI are "Plugins" with per-user defaults; connector status pages rebuilt;
  workspace UI language.
- Codex review (astra high, strict brief): **PASS**, no findings. 544 targeted tests.
  Verified: Calendar end to end (both account types from Add Connector, authorize + callback
  routes, `calendar.readonly` consent, token reload, v3 service construction, listing /
  editing / deletion, indexing, `search_calendar`; Gmail/Drive consent excludes Calendar);
  raw uploads (owner/project validation before load, stored count or estimate, missing
  record → None); Claude max_tokens/degrade/quota/capacity/permission + Stop wakes the
  backoff; Docs output + weekly-summary steps; chat branch copies satisfy the new nullable
  FKs; 405 direct Onyx calls across 54 fork-only Python files; 531 revisions, single head;
  647 MIT-mode routes; 9 catalogs × 7,226 keys. Note (unchanged by this batch, both tips):
  the email trigger fires for an email whose index write FAILED as well as for successes.

## Batch 5 — 9d513227e1 (2026-11-30, 230 commits, 1245→1015 behind; ~29 min merge)

- Merge commit e17fca697b; follow-ups 85850cdb40, 775ff7b1c7, bba4f10b18, 74322d715e.
  Batch stops just before upstream's chat-session rework (#16770 and neighbours), which gets
  its own batch.
- Conflicts: 27 (as probed).
  - **8 × `.github/*.md` — git DIRECTORY-RENAME detection, not real conflicts.** Upstream
    #16873 deleted its whole `docs/` (77 files), moved `docs/assets/*.png` to
    `.github/assets/`, and #16859 added `documentation/` (Mintlify). Git guessed the fork's
    own docs should move to `.github/`. KEPT at `docs/`, byte-identical
    (`git rm --cached` + `git checkout main -- <path>`). Will recur while upstream has no
    `docs/`.
  - Blends: `backend/Dockerfile` (upstream `build_ca_bundle` secret mount + fork hashless
    install), `utils/encryption.py` (import line only — upstream added `MASK_CREDENTIAL_SHORT`
    + whole-placeholder mask detection; KMS code, key derivation, envelope format, mode
    selection untouched), `process_message.py` (imports), `prompt_utils.py` + `llm_loop.py`
    (`timezone` + upstream `include_user_info`; `CRM_GUIDANCE` intact), `db/chat.py` (fork
    chat-fork code + upstream child-session helpers), `db/models.py`, `multi_llm.py` (fork
    `_call_litellm(opts, max_tokens_arg)`; upstream moved the timeout read inside the env
    lock), `session_loading.py` (imports; 7 replay branches intact), `lib/auth/svcSS.ts`
    (`defaultLanguage` in fallback + success path), `lib/utils.ts` (fork `cn`),
    `useChatController.ts` (fork `t` kept, upstream's became `tApp`), `MessageToolbar.tsx`,
    `AppInputBar.tsx`, `ChatPreferencesPage.tsx`.
  - TAKE THEIRS + port: `chat/chat_utils.py` — #16711 moved the chat-file loader to new
    `backend/onyx/chat/files.py`; the fork raw-upload token-count delta was ported there
    (numstat 58/5 before and after). **`chat/files.py` replaces `chat_utils.py` in the
    recurring table.** `web/src/app/api/[...path]/route.ts` (cosmetic).
  - Accepted deletes: onboarding `FinalStep.tsx`, `NameStep.tsx` (memo-only delta).
  - `.claude/settings.json` / `.codex/hooks.json`: untouched by upstream in this range.
- Out-of-marker fixes: 85850cdb40 (`tool_call.tool_id` nullable → chat fork skips None; fork
  test DB fake taught upstream's `session_descendants` CTE + `yield_per` in hard delete);
  775ff7b1c7 (litellm 1.100.4 maps a Bedrock 403 to `PermissionDeniedError` itself — test
  premise only; new required `restoreInputBar` prop in two fork controller tests);
  bba4f10b18 (alembic merge `52ac978ef538` = 14c3734a3998 + 3951a74ef078); 74322d715e
  (51 fork-only `eslint-disable` comments removed from 32 web files — upstream #16597 makes
  unused directives an error; shrinks the b4a033ab62 residue).
- **CARRY INTO BATCH 6:** chat fork does not copy `chat_response_item`,
  `chat_response_checkpoint`, `ToolCall.result/operation_status`, or child sessions
  (`spawned_by_message_id`). Upstream added the writers (`db/chat_response.py`,
  `db/chat_subagents.py`, `onyx/agents/`) but no live module imports them in this range;
  `save_chat_turn` still writes only the legacy rows.
- New upstream patterns: a litellm bump can invalidate "guard the premise" assertions in
  fork tests; upstream lint ratchets (`reportUnusedDisableDirectives`, no-em-dash,
  suppression reasons); any new SQL shape in hard delete needs the `test_chat_fork_files.py`
  fakes updated; fork `timezone` in the system prompt makes it differ per user timezone
  (defeats upstream's new cross-user prompt caching for those users only — accepted).
- Verification (agent): ruff clean; ty gate PASS (69/121, none new); fork suites 584 run →
  4 failed → fixed (22/22); blended areas 3536 passed / 3 failed (2 known Windows + the
  access-denial premise test, fixed 11/11); `get_application()` + `check_router_auth` 642
  routes (652 with the license opt-out + custom jobs); encryption round trip OK; alembic
  single head `52ac978ef538`; tsc 0; 9 catalogs × 7,269 keys; jest 103 suites 969 passed / 14
  failed in two upstream suites (first-test 5 s timeouts under load; 5/5 and 9/9 alone);
  oxlint 2 known fork a11y errors. Installed in main's venv: `litellm==1.100.4` (ty gate
  needs it). NOT RUN: external_dependency_unit + integration, next build, oxfmt, full unit
  suite, browser checks. KMS tests ran against boto3 1.39 (upstream pins 1.43.3).
- DEPLOY FLAGS: migrations b209881eaf72, d7f46adc4d49 (cost overrides re-keyed to model
  configuration; unmatched rows dropped), 9071f636d5f2, c5178de73522, ca7cc9a98a6b,
  3951a74ef078, merge 52ac978ef538. Python ⇒ venv rebuild: litellm 1.100.4, boto3 1.43.3 /
  botocore 1.43.46 (aioboto3 removed), mcp 1.30.0, fastmcp 3.4.10, authlib 1.9.1, oauthlib
  4.0.0, opentelemetry 1.45.1, pypdf 6.21.2, pyjwt 2.15.0, tornado 6.6. Web ⇒ bun install:
  next 16.4.1, @sentry/nextjs 10.75.2, dompurify 3.4.17, katex 0.18, docx-preview 0.4.0,
  `xlsx` 0.20.3 (SheetJS CDN tarball), Storybook removed. Env: `IMAGE_MODEL_NAME` default is
  now `gpt-image-2.5-flare`; new optional `LOG_EXPORT_KUBERNETES_*`,
  `SANDBOX_RESOURCE_GRACE_SECONDS`. Images: code-interpreter 0.4.10. User-visible: only a
  credential's OWNER can edit/share/rename/delete it (Calendar credentials too); password
  reset revokes personal access tokens; separate Manage Connectors / Manage Document Sets
  toggles; new onboarding; Claude thinking stays on through the tool loop; telemetry also
  reports user count and answer votes.
- Codex review (astra high, strict brief): **PASS**. 471 targeted tests. Verified: MIT mode
  selects the fork encryption implementation; HEAD decrypts pre-batch KMS envelopes from two
  key versions and legacy AES-CBC at all three key lengths; KV encryption/re-encryption
  unchanged; raw uploads; chat branches (normal chat still writes only legacy rows; hard
  delete follows `spawned_by_message_id`, the fork-origin FK is `SET NULL`, so deleting a
  chat does not delete its branches); credential-ownership change does not affect shared
  Calendar indexing/search, the Docs job, anonymous email→CRM or IMAP retention edits; 266
  LLM tests on litellm 1.100.4; prompt has timezone + Calendar instruction + CRM guidance;
  all 14 `AuthTypeMetadata` fields in both svcSS paths; 699 imports / 417 calls across 54
  fork-only Python files; 652 MIT-mode routes; 42 fork revisions reachable.
  Two SHOULD-FIX, both UPSTREAM behaviour in upstream code, not fixed (edge cases): Add
  Connector trims a new-account password with leading/trailing spaces (`newAccount.ts:137`);
  the credential editor rejects a new password that looks like a mask, e.g. `Mail...2026`
  (`server/documents/credential.py:470`).

## Batch 6 — e725afa830 (2026-11-30, 30 commits, 1015→985 behind; ~70 min merge)

- Merge commit d2bb39f2a8; follow-ups 6812d6e615, 36c806b623, c324ab8633, b5c3f275f7,
  cf4e43ba6c. **The merge commit alone does not build** — the fork tools move to the new
  tool interface in 36c806b623. Isolated batch for upstream's chat runtime rework (#16880
  shared runtime, #16768 checkpoints, #16769 stream delivery, #16770/#16773 session
  readiness).
- Conflicts: 24 (as probed).
  - ACCEPT DELETE: `chat/llm_loop.py` (`timezone` now flows `ChatTurnSetup.new_msg_req` →
    `ChatAgent` → `build_chat_prompt`), `test_chat_utils.py` (3 fork raw-upload tests moved
    to `test_raw_upload_token_counts.py`).
  - TAKE THEIRS + port: `chat/process_message.py` ("Index for later" promotion, `regenerate`
    flag check, raw-upload token counts; **fork error boundary and empty-answer fallback
    RETIRED** — upstream's `save_chat_response_to_db` saves an empty/failed answer over the
    placeholder and `ChatTurnExecution` always publishes an error or stop),
    `useChatSessionController.ts` (store-read chat state for the opened chat, load
    generation guard, body-read failure handling, queued pager write), `AppPage.tsx`
    (+ `onBranch`), `test_multi_model_streaming.py`, `useChatSessionStore.ts`,
    `packetProcessor.ts`, `usePacedTurnGroups.ts`, `providers.test.tsx`.
  - Blends: `chat/files.py` (upstream `load_chat_files(inputs)`; fork
    `add_raw_upload_token_counts` on the request thread), `prompt_utils.py` (`timezone` in
    `build_chat_prompt`; `CRM_GUIDANCE` + calendar instruction), `db/chat.py`,
    `multi_llm.py` (fork `_run_attempts` / `_call_litellm(opts, max_tokens_arg)` with
    upstream's typed signatures), `session_loading.py` (7 CRM/Calendar replay branches kept
    for pre-runtime chats, now on `turn_tool_packets`), `tool_constructor.py` (7 fork tools
    built without `emitter`), `useChatController.ts` (upstream ownership/settle model; fork
    branch, prefill, raw uploads, index-for-later, branch-selection queue, failed-retry
    continuation, `regenerate`, `modelDisplayName` kept; fork `stopRequestedSends`,
    `resolveStreamEnd`, `shouldKeepConsuming` RETIRED), `ChatUI.tsx` (upstream inline
    errors; fork branch action, branch-origin row, failed-retry pager beside the inline
    error), `useTypewriter.ts` + `MessageTextRenderer.tsx` (upstream `visiblePrefixLength`
    then fork `flush`), `WelcomeMessage.tsx`, `MultiModelResponseView.tsx`,
    `Attachment.tsx`, `Resubmit.tsx`.
- Out-of-marker fixes:
  - 36c806b623 — six CRM tools + `search_calendar` moved to
    `_run(invocation, context) -> ToolResult`; `chat/renderer.py` builds their start/delta
    packets from the result text, live and on reload, errors included. 9 test files
    migrated; new `tests/unit/tools/payload_tool_harness.py`.
  - c324ab8633 — `timezone` in `ChatAgent`, `ChatFeatureState`, restoration;
    `process_email_crm.py` moved from the removed `ChatStateContainer` to `response_future`;
    fork route guard is `is_chat_session_processing`; Onyx's own `LLMTimeoutError` no longer
    echoes its text (closes batch-2 follow-up 5).
  - b5c3f275f7 — legacy `refresh-components/texts/Text.tsx` + `Truncated.tsx` RESTORED
    (upstream #16820/#16821 deleted both with no conflict; 19 fork files import them);
    `streamEnd.ts` trimmed; fork controller tests rewritten for settle.
  - 6812d6e615 — alembic merge `cba8ff31642b` (3e30a81ec3bd + 52ac978ef538).
  - cf4e43ba6c — ty baseline: 9 entries the gate reported gone.
- `fork_chat_session` now also copies `response_status` / `response_failure`, every
  `chat_response_item` (ids `"<msg>:<step>"` remapped), `ToolCall.operation_status` and
  `result` (result id, typed image / python / file-reader details remapped to copied
  files), summary cutoffs of any runtime id form, child-agent sessions with their runs.
  NOT copied on purpose: `chat_response_checkpoint` (bound to the source response id and a
  history digest; an unfinished response becomes a failed one in the branch), child-agent
  summaries (runtime re-compacts). Closes the batch-4/5 carry-over.
- Fork chat behaviours after the rework: answer-persistence fallback 393aa6252b RETIRED
  (upstream provides); ea43da2c05 RETIRED; e25eba2814 mostly retired, three parts ported
  (global multi-model error routing, cut-short refresh, keeping the saved user node);
  20aa368924 + cffc0d3bc0 PORTED; LLM error texts KEPT; timezone + CRM_GUIDANCE PORTED;
  fork tools + replay PORTED; raw uploads PORTED; chat fork PORTED; headless email→CRM +
  weekly summary PORTED (traced, not executed); multi_llm KEPT; branch UI / raw uploads /
  CRM + Calendar packets / idle-chat eviction KEPT.
- Least sure: child-agent session copy tested against the fake DB only (real FK order
  `invoking_tool_call_id` / `spawned_by_message_id` never ran on Postgres); a stream that
  closes without a STOP now waits for the server to go idle and loads the saved answer
  (partial text frozen until then); fork tools return no typed `details`, so a reload shows
  the compacted payload where pre-runtime rows show the full one; "Index for later"
  promotion runs after `verify_user_files` now; integration `test_chat_fork.py` rewritten
  blind.
- New upstream patterns:
  - **Tools no longer emit packets.** Every fork tool needs a branch in `chat/renderer.py`;
    a typed `details` class would also need `StoredToolResult` and
    `CHECKPOINT_PAYLOAD_TYPES`.
  - Runtime ids embed message ids; anything that copies chat rows must remap them.
  - Upstream unit tests patch `_load_session` and `load_chat_files` with fixed signatures —
    fork additions must not change them.
  - Upstream can delete a shared component the fork still imports with no conflict; tsc is
    the only signal.
  - `settleChatSession` makes server history the truth after any abnormal end; fork client
    tests must mock `@/lib/chat/sessionReadiness`.
  - i18n key `streamError.endedUnexpectedly.text` is now unused in 9 catalogs (left).
- Verification (agent): ruff clean; ty gate PASS (69/112, none new); pytest 5015 passed / 5
  failed, all environmental (3 × `test_feature_restoration.py` — `load_settings()` takes
  ~8 s without Redis, tests wait 5 s; the known Windows csv test, moved to
  `test_chat_response.py`; crawler body-bounds); `test_chat_fork_files.py` 32/32;
  `get_application()` + `check_router_auth` 640 routes (650 with the license opt-out +
  custom jobs); alembic single head `cba8ff31642b`; tsc 0; jest 156 suites 1519 passed / 36
  failed in two upstream suites that pass alone (85/85); oxlint 2 known fork a11y errors.
  NOT RUN: integration `test_chat_fork.py`, `external_dependency_unit/crm`, next build,
  oxfmt, full unit suite, browser checks.
- DEPLOY FLAGS: **upstream requires draining every old-runtime chat writer before this
  build takes traffic — stop the API server AND the Celery workers (email→CRM runs chat
  turns in a worker) before starting the new build; no rolling restart.** Migrations
  3e30a81ec3bd (`tool_call__search_doc.position`), merge cba8ff31642b. Python: joserfc
  1.7.6. Compose: new optional `webhook_server` service behind profile `webhook` in
  `docker-compose.prod.yml` (tunnel compose unaffected). Chat execution and response-wait
  limits fixed at 3,600 s. New endpoint `GET /chat/chat-session/{id}/status`. User-visible:
  answers keep running and saving after the browser disconnects; errors show inline with
  partial output; Stop waits for the server; a branch is refused for the whole turn, not
  only while streaming.
- Codex review (astra high, strict brief): **PASS**, one SHOULD-FIX, fixed in
  380c858982: all seven fork tools streamed their result twice live (the runtime publishes a
  result as an update, then as the completion; the generic fallback in
  `ToolRenderer.update` emitted a `custom_tool_delta` with no start). `PAYLOAD_TOOL_PACKETS`
  names are excluded from the fallback; `payload_tool_harness.render_tool_call` now runs
  start + update + complete (6 tests fail without the fix; tools + chat suites 932 passed
  with it). Verified by Codex: all seven tools bind, get db/actor context, return the same
  compact JSON to the model, errors reach model and card without ending the turn, both
  replay paths; email→CRM drains the generator and reads answer + tool calls from
  `response_future` with no request/SSE reader (151 custom-job tests; live Celery NOT
  verified); empty answer / model failure / tool error / Stop / reader disconnect all save
  and release admission; branch copies preserve response steps, tool results, ordered
  search docs, citations, files; **completed responses delete their checkpoints, so not
  copying `chat_response_checkpoint` is safe**; active turns block branching (63 tests);
  timezone on fresh and restored prompts; quota/capacity/access/timeout texts; 653
  MIT-mode routes; 540 revisions, single head; 9 catalogs × 7,275 keys. Pre-existing at
  both tips (not this batch): numbered CRM citations have no document mapping.

## Batch 7 — 772ab48d2d (2026-11-30, 320 commits, 985→665 behind; ~38 min merge)

- Merge commit 311d16213c; follow-ups 7d0cf81375, d231359bb2, 94528a1a47, b36e84fbf9,
  d152e2649e, e8273b0216. **The merge commit alone cannot construct the fork tools**
  (7d0cf81375 fixes it).
- Conflicts: 22 (as probed; no `docs/` rename conflicts this time).
  - Blends: `.gitignore`, `chat/agent.py` (upstream code_mode / additional_context /
    preferred_tool_id + fork `timezone`: ctor, capture, restore check,
    `build_chat_prompt`), `chat/files.py` (upstream `include_text` / `text_file_ids` + fork
    `estimate_tokens`, now keyword-only), `process_message.py` (estimator passed only when
    needed), `prompt_utils.py` (upstream signature without `ran_image_gen` + `timezone`;
    `CRM_GUIDANCE` beside `CODE_MODE_GUIDANCE`), `db/chat.py` + `db/models.py` +
    `query_and_chat/models.py` (imports / both sides), `multi_llm.py` (upstream's new loop
    — cache options, strict tools — wrapped whole in fork `_run_attempts(max_tokens_arg)`;
    upstream "keep the answer after finish_reason" placed before the fork ladder; the
    separate fork `_call_litellm` RETIRED because upstream inlined dispatch under the env
    lock), `test_multi_llm_stream_retry.py`, `WelcomeMessage.tsx` + `Logo.tsx` (whitelabel
    kept, ported to upstream's `SidebarLogoMark` / `SidebarWordmark`), `types.ts`,
    `ChatPage.ts`, `useChatController.ts` (`@opal/navigation`; branch navigation uses
    `navigation.go(shallow)`), `useChatSessionController.ts` (fork branch-selection queue +
    upstream reload of an unloaded branch page), `ChatUI.tsx` (upstream `WindowedRow` /
    `OlderMessagesLoader` + fork branch-origin row once the oldest page is loaded, error
    pager, NavLink).
  - TAKE THEIRS + port: `chat/renderer.py` (fork `PAYLOAD_TOOL_PACKETS` branches moved into
    upstream's new `_start_objects` / `_result_packets`; the exclusion from the generic
    delta, 380c858982, lives in `_detail_packets`), `renderMessageComponent.tsx` +
    `useTimelineHeader.ts` (CRM/Calendar renderer check before reasoning; header cases in
    `stepHeaderText`), `usePacedTurnGroups.ts`.
  - ACCEPT DELETE: `refresh-components/OverflowDiv.tsx` (fork delta was b4a033ab62 import
    cosmetics; nothing imports it).
- Out-of-marker fixes:
  - 7d0cf81375 — `Tool.code_mode_exposure` is a new ABSTRACT member: all seven fork tools
    failed to construct, code mode on or off, with no conflict / ruff / ty signal. Declared
    DIRECT (3 tests).
  - d231359bb2 — `process_email_crm.py` calls `run_chat_turn` (upstream #17328 removed
    `gather_stream`; #17329 added the in-process entry point). No other custom-jobs module
    drives a chat turn.
  - 94528a1a47 — code-mode results live inside `ToolCall.result`; `fork_chat_session`
    remaps the nested file ids (1 test). No new chat table/column in the 18 migrations.
  - b36e84fbf9 — Calendar sign-in follows upstream's Google OAuth changes (new tab, Secure
    cookies).
  - d152e2649e — CRM pages (`Section` from `@opal/layouts`, `InputTypeIn icon="search"`),
    `streamEnd.ts`, `navigation/hooks.ts` (upstream renamed `position/hooks.ts`; the fork's
    `/app/crm` line followed the rename but used a removed `router` name), sidebar CRM tab
    `linkTo`, three fork tests; new upstream lint rule `navigation/no-naked-navigation` set
    to warn for CRM pages (46 errors otherwise) — call sites NOT migrated.
  - e8273b0216 — alembic merge `b20eba032155` (7b154e670bd8 + cba8ff31642b).
- Status of the flagged items: code mode PORTED (DIRECT exposure, never exercised with code
  mode on); `run_chat_turn` PORTED; prompt / citeable `crm_search` / chat fork KEPT;
  `preferSearch` removal auto-merged, fork `regenerate` intact; Chip / InlineExternalLink /
  useCreateModal removals had no fork importer; Calendar KEPT (`search_calendar` scopes by
  cc-pair creator, never reads `access_type`; "Only Me" is a Business-tier option); strict
  OpenAI tool calling is opt-in and the fork tools are not opted in; branding KEPT.
- Least sure: `multi_llm` — `attempts` and `strict_disabled` persist across the degrade
  retry's second pass; whitelabel sidebar now shows initial + name unfolded (was name only;
  not seen in a browser); paged history (20 messages) vs fork error pager and branch
  switching when a sibling is not loaded — jest only; branch copies do not remap the
  ARGUMENTS of nested code-mode calls.
- New upstream patterns:
  - **A new abstract member on `Tool` breaks every fork tool with no conflict, ruff or ty
    signal** — only tests that instantiate the tools catch it.
  - Upstream renames a fork-modified file: the fork line follows the rename but may
    reference names that no longer exist.
  - New recurring conflicts: `chat/agent.py`, `chat/renderer.py`, `Logo.tsx`,
    `useTimelineHeader.ts`, `renderMessageComponent.tsx`.
  - Worktree tsc needs its own `@onyx-ai/shared` build; a junction to main's gives ~60
    false errors. Main needs `web/lib/shared` rebuilt or tsc shows false `TextFont` errors.
  - Code-mode sandbox tests join the Windows-only failure set (looks for `Scripts\monty`,
    the file is `monty.exe`).
- Verification (agent): ruff clean; ty gate PASS (69/112, none new); pytest fork + blended
  areas 4266 passed / 136 failed (132 code-mode sandbox, Windows; 3
  `test_feature_restoration` Redis; 1 crawler body-bounds); re-run after final edits 1682
  passed + 3 new; `get_application()` + `check_router_auth` 652 routes (662 with the
  license opt-out + custom jobs); alembic single head `b20eba032155`; tsc 0; jest 104
  suites 1042 passed / 1 failed (first-test timeout, 23/23 alone); oxlint 2 known a11y
  errors; i18n 9 × 7,437 keys. Installed in main's venv: pydantic-monty 1.5.0 (+ client,
  runtime), azure-storage-file-datalake 12.25.0, hypothesis 6.170.14. NOT RUN:
  external_dependency_unit, integration `test_chat_fork.py`, e2e, next build, oxfmt, full
  unit suite, browser checks, any code-mode execution.
- DEPLOY FLAGS: migrations 0437efc9ed01, 17798d4e2385, 1a72785a4e97, 55bf66dd54dd,
  70aed6c27639, 7b154e670bd8, 859be0a5310b, 8673a2d95b1e, a7a7e8c828c0, b20bded0b4f3,
  b7d2e4f1a9c3, c0de5e7a91b2, c3e8a1f5d702, c4e1a7d2b9f3, cdec9dd9ca3d, d451809a0c3e,
  f9f6abda4011, fdaeeca238a1, merge b20eba032155. **fdaeeca238a1 nulls cc-pair
  `creator_id` for deleted users (ON DELETE SET NULL): a deleted user's Calendar events
  drop out of `search_calendar`.** Python ⇒ venv rebuild (**the API server imports
  `pydantic_monty` at startup**): pydantic-monty 1.5.0, azure-storage-file-datalake,
  grpcio 1.80.0, protobuf 6.33.5, playwright 1.64.1. Web: @playwright/test 1.64.1. Env:
  `ENABLE_PROMPT_CACHING` and `PROMPT_CACHE_CHAT_HISTORY` removed (caching always on); new
  optional `CODE_MODE_ENABLED` (default false), `OPEN_URL_PLAYWRIGHT_*`,
  `WEBHOOK_PUBLIC_URL`, `SLACK_API_URL`. API: `forced_tool_id` is rejected (use
  `preferred_tool_id`); get-chat-session is paged. User-visible: chats load 20 messages at
  a time; forced Actions are advisory; OAuth opens in a new tab; connector page tabs.
- Codex review (astra high, strict brief): **PASS**, no findings. 99 file / branch /
  Calendar tests + 2,172 tools / LLM tests (only failure: the known Windows crawler
  deadline test). Verified: all seven fork tools construct and bind with code mode off;
  success and error each give exactly one start, one tool-specific delta, one section end,
  live and on replay, no `custom_tool_delta`; a user-selected fork tool reaches the model
  as preferred; `result_cites_documents` accepts `crm_search`; the email step calls
  `run_chat_turn` as the anonymous user and recovers answer, tool result and ids (live
  Celery NOT verified); forking copies the whole history (50 / 48 messages in a paged
  chat) and both branches page back to the root; the web pager recovers after switching
  to a sibling with unloaded descendants; a rejected automatic `max_tokens` re-issues with
  the provider default and the second pass starts a fresh iteration over `attempts`
  (strict-tool fallback is OpenAI only) — closes the merger's least-sure point; timezone
  on fresh, restored and in-process turns (missing → None, no rejected restoration);
  raw uploads extracted exactly once with every `text_file_ids` shape; Calendar authorize
  + callback cookies match (Secure on HTTPS, plain on localhost) and the
  uploaded-credential flow uses the CURRENT tab like Gmail/Drive (corrects the merge
  description); Calendar search tolerates a null `creator_id`; 54 fork-only backend files
  clean; 665 MIT-mode routes; 45 fork revisions reachable; 9 catalogs × 7,437 keys.

## Batch 8 — 8882ef88a7 (2026-12-01, 159 commits, 665→506 behind; ~63 min merge)

- Merge commit 6b63cffd9f; follow-ups dc27f7864b, c57bcddbb4, 472b53b64d, cf665773db.
  **The merge commit alone fails ruff I001 / ty in `db/chat.py` and tsc in four fork test
  files.**
- Conflicts: 41 (as probed; no `docs/` rename conflicts).
  - Blends: `access/access.py` (upstream's db helpers; fork chat-upload owner check and
    CRM profile-picture check kept, their queries moved to `backend/onyx/db/access.py`),
    `chat/agent.py` (upstream subagent params + fork `timezone`; `build_chat_agent` passes
    it to every agent, children included), `chat/prompt_utils.py`, `chat/renderer.py`,
    `chat_backend.py`, `query_and_chat/models.py`, `streaming_models.py`,
    `google_utils/resources.py` (`GoogleCalendarService` in upstream's new
    `build_google_service`), `db/chat.py` (all chat-fork code + upstream
    `reserve_stream_id`; `load_message_branch` adopts an off-mainline parent unless
    `any_branch`), `file_store/utils.py` (fork raw-upload fallback + upstream
    `get_project_user_files_by_file_ids`; project import made local — new import cycle
    through fork `db/chat.py`), `multi_llm.py` (upstream's reasoning-item and `include`
    retries inside fork `_run_attempts`), `lib.tsx`, `streamingModels.ts`, `types.ts`,
    `HumanMessage.tsx`, `toolDisplayHelpers.tsx`, `ChatUI.tsx`,
    `useChatController.test.tsx`, `tests/e2e/chat/ChatPage.ts`,
    `MultiModelResponseView.tsx`, `useChatSessionStore.ts`,
    `useChatSessionController.ts` (branch queue + upstream status refresh; `forkedFrom` /
    prefill + `toolSelection`), `useChatController.ts`, `svcSS.ts` (fork never-throw +
    upstream signature).
  - TAKE THEIRS + port: `chat/process_message.py` ("Index for later" promotion for direct
    sends only, `regenerate` check, regeneration commit, indexing enqueue — placed in
    upstream's reordered `prepare_chat_turn`), `ChatPreferencesPage.tsx` (+ fork
    `parseMultiLineValues`; CRM section intact).
  - TAKE THEIRS: `chat/execution.py` (the one fork line moved into `build_chat_agent`),
    four web-search clients (fork delta at the conflict was line wrapping; image
    extraction untouched), `multiModel.ts`.
  - Nine i18n catalogs: key union by script — 9 × 7,602 keys, 14 fork keys present,
    upstream values.
- Out-of-marker fixes:
  - In the merge commit: `multi_llm.py` — upstream turned `is_claude_model` into a
    FUNCTION, so the fork's `if is_claude_model` was always truthy; now uses the local
    `is_claude`.
  - dc27f7864b — `fork_chat_session` also copies `tool_selection`,
    `chat_response_item.inputs`, mentions / skill messages, `ToolCall.display_name`; fork
    imported two constants upstream deleted (ImportError when forking a chat with an image
    or file-reader call; found by ty); queued turns (server-started, no browser request)
    get the chat's last timezone from the cache (`chat_timezone:<session>`, 7 days).
  - c57bcddbb4 — email→CRM `run_chat_turn(..., ask_for_approval=False)`; Calendar callback
    `HTTPException` → `OnyxError`; `assert` → explicit raise (S101); `response_model=`
    removed from 9 custom-job routes (new upstream lint rule); fork entries in upstream's
    four new lint baselines (30 `HTTPException` uses, 23 db operations baselined, NOT
    migrated); KV test patch target.
  - 472b53b64d — alembic merge `9fcb7dc4f567`.
  - cf665773db — four fork web test files moved to upstream's failed-turn / settle model.
- Status of the flagged items: tool approval NOT APPLICABLE to fork tools (only MCP tools
  get an approval scope, `tool_constructor.py`; no new abstract `Tool` member; a new test
  asserts all seven have none) and the email step PORTED; tool names and definitions of
  all seven IDENTICAL to the pre-batch tip (not migrated to upstream's schema builder);
  branch-from-message, hand-off, prefill, branch queue, error pager, raw uploads,
  index-for-later, incognito, `regenerate`, `modelDisplayName`, timezone, whitelabel KEPT;
  **fork failed-retry continuation RETIRED (upstream #17752 — the next message now follows
  the failed answer, not the earlier good one)** and cut-short refresh RETIRED (settle
  reattaches); queued messages are NOT copied to a branch and do not block branching;
  `AuthTypeMetadata` unchanged (14 fields), CRM settings present; no fork importer of a
  deleted web module.
- Least sure: retiring the failed-retry continuation (user-visible); a stream cut after
  the server already finished keeps the cut text until reload; timezone memory is in the
  cache, not the database; placement of promotion and regeneration commit in
  `prepare_chat_turn`; new branch copies tested against the fake DB only; baselining
  instead of migrating.
- New upstream patterns:
  - **Upstream now ships lint baselines** (`backend/lint/*_baseline.txt`,
    `import_boundaries.toml`, `celery_task_allowlist.txt`); fork code needs entries or
    migration every time it adds an `HTTPException`, a db call outside `db/`, a Celery
    task or a cross-boundary import. `response_model=` on a route is rejected.
  - A renamed upstream local can silently change a fork condition (`is_claude_model`
    variable → function: always truthy, no conflict, no type error).
  - New recurring conflicts: `chat/execution.py`, `chat_backend.py`,
    `streaming_models.py`, `useChatSessionStore.ts`, `multiModel.ts`.
  - The index after the first `git add -A` is the resolution-only state — useful for
    splitting the merge commit from out-of-marker fixes.
  - Fork controller tests must mock the current `@/lib/chat/sessionReadiness` API and
    `useChatSessionQueue`.
  - Orchestrator: the repo's SessionStart hook appends a PATH block to the session env
    file on every context compaction; after the third copy the Bash tool ran nothing
    (only a here-document warning). PowerShell was used from here on.
- Verification (agent): ruff clean; ty gate PASS (69/112, none new, no baseline update);
  pytest fork suites 2501 passed; blended areas 3287 passed / 161 failed, all
  environmental (156 code-mode `monty`, 3 `test_feature_restoration`, csv MIME, crawler);
  final re-run on HEAD 1110 passed; lint tests 294; `get_application()` +
  `check_router_auth` 671 routes (681 with the license opt-out + custom jobs); upstream's
  seven new backend lint checks pass (`env_inventory --check-baseline` fails identically
  before the batch — 89, pre-existing); alembic single head `9fcb7dc4f567`; tsc 0 (TS
  7.1.0-dev.20260916.1); jest 101 suites 1085 passed / 37 failed in three suites that pass
  alone (87/87, 9/9); oxlint 0 errors on touched files. Nothing installed in main's venv.
  NOT RUN: external_dependency_unit, integration (`test_chat_fork.py` edited blind), e2e,
  next build, oxfmt, full unit suite, browser checks, live Celery.
- DEPLOY FLAGS: migrations 01300220f1e1, 26ff9e3664f0, 280f03ce19b2, 2f930589ddab,
  414dfccc5e24, 43484c519a86, 7a3d5c1e9b42, 7c00f53ab75f, 7d675569f0bc, c4e8a1f2b7d9,
  ff11c4042c42, merge 9fcb7dc4f567; upstream edited 55bf66dd54dd. Python: oauthlib 4.0.1,
  pypdf 6.21.4, pyasn1 0.6.5, dnspython 2.9.2, soupsieve 4.1.1, opentelemetry 1.45.2,
  tornado 6.6.1. Web: next 16.4.5. Env: optional `GOOGLE_DRIVE_CONVERSION_WORKERS`,
  `NGINX_HTTPS_REDIRECT_ENABLED` (prod nginx templates redirect HTTP→HTTPS; tunnel
  template unaffected). No compose image changes. User-visible: MCP tool calls ask for
  approval unless the server marks them read-only; messages typed during a response are
  queued / sent / interrupt (no attachments); failed turns stay in the chat; tool
  selection is saved per chat; chat agents can start subagents; `@` skills.
- Codex review (astra high, strict brief): **ISSUES**, two findings.
  1. FIXED in 74a5db4709: after a failed regeneration, sending a follow-up hid
     the pager back to the original answer (the fork's error pager rendered only while
     the error was the LAST message; with upstream #17752 the chat continues after the
     failed answer). `ChatUI.tsx` now shows the pager on every single-model error with
     sibling replies; `getChainEndError` became `isSingleModelError(message, tree)`
     (18 jest tests, one new).
  2. SKIPPED (edge: new upstream feature × fork feature): "Branch from here" on a USER
     message that used an `@` skill prefills the text but not the skill selection, so
     the resend goes without the skill unless it is picked again. Copied history keeps
     mentions; only the editable prefill drops them. Follow-up if `@` skills get used.
  Verified by Codex: all seven fork tools keep their pre-batch names and parameter
  schemas, none has an approval scope in browser or headless chat, one start / one
  tool-specific delta / one section end live and on replay; email→CRM passes the
  anonymous user and `ask_for_approval=False` and reads answer + tool calls (live Celery
  NOT verified); FastAPI still infers the response models of the nine custom-job routes;
  direct sends verify ownership before promotion and enqueue indexing after commit,
  queued turns skip promotion; send / edit / regenerate use the expected parents; direct,
  queued, cache-miss and cache-failure timezone paths; fresh, restored and child agents
  get the timezone; branch copies keep tool selection, accepted inputs, mentions, skill
  messages, tool display names, failed-response status — no ordinary chat field missed;
  raw-upload owner check, public-chat attachment access and CRM profile-picture check
  keep their predicates; LLM suite 1,393 passed (automatic `max_tokens` only for Claude
  with `None`, degrade retry re-issues, quota exits, capacity backs off); Calendar v3
  service through `build_google_service`, callback keeps 401 / 500 and the web handles
  both; settings fallbacks complete, CRM preferences use `parseMultiLineValues`; 54
  fork-only modules import, 415 direct calls match signatures, 684 MIT-mode routes, 571
  revisions under the single head, 9 catalogs × 7,602 keys with the 14 fork keys.

## Batch 9 — 4a859beba7 (2026-12-01, 2 commits, 506→504 behind; ~32 min merge)

- Merge commit 365294963d; follow-ups b6a4f290bb, 232aa46c48. Isolated batch for
  upstream's encryption rework (#17992 versioned AES-GCM envelope + keyring, #17993
  re-encryption job) on top of the fork's KMS encryption.
- **Which module encrypts in production: the MIT one,
  `backend/onyx/utils/encryption.py`.** `LICENSE_ENFORCEMENT_ENABLED=false` makes
  `is_ee_available()` False, so `fetch_versioned_implementation` never resolves `ee.*`.
  Without the opt-out the EE module is resolved and hands off to the MIT KMS code whenever
  `SECRET_ENCRYPTION_MODE != disabled`.
- Conflicts: 4 (as probed).
  - `onyx/utils/encryption.py` — BLEND: fork KMS implementation kept whole; upstream's
    plaintext MIT stubs dropped; upstream's `key=`-less wrappers and
    `validate_encryption_configuration` taken; new fork
    `_validate_encryption_configuration` (offline, no AWS call).
  - `ee/onyx/utils/encryption.py` — TAKE THEIRS + port: upstream module verbatim plus the
    fork delta — KMS-mode hand-off in `_encrypt_string` / `_decrypt_bytes` /
    `_validate_encryption_configuration`, `_ensure_secret_encryption_ready` re-added,
    `decrypt_with_keyring` refuses an `ONYXENC2` payload. Fork's old AES-CBC helpers and
    `test_encryption()` there RETIRED (upstream's keyring covers them).
  - `main.py` — BLEND: upstream check in `get_application`, fork KMS round trip in
    lifespan. `app_base.py` — BLEND: upstream
    `validate_encryption_configuration_or_exit()` then fork
    `ensure_secret_encryption_ready()`.
- Out-of-marker fixes (in the merge commit on purpose, so no commit exists where
  upstream's job can run against KMS data): `ee/onyx/db/rotate_encryption_key.py` —
  `rotate_encryption_key` raises in KMS mode before reading anything;
  `scripts/decrypt.py` — without `--key` it calls the process reader, so KMS mode still
  decrypts `ONYXENC2`. b6a4f290bb — new `test_encryption_pre_sync_compat.py` +
  `encryption_fixtures_f5f63060c5.json` (15 `ONYXENC2` fixtures for key versions 1, 2, 7
  and 25 AES-CBC fixtures for five key lengths, WRITTEN by the pre-batch code, read under
  MIT and EE resolution; added to `scripts/sync-verify.sh`); two fork fixtures cleared the
  removed `_get_trimmed_key` cache behind a swallowed `AttributeError`, now clear
  `get_keyring`. 232aa46c48 — test for `reencrypt_secret_values.py`.
- The ten items: existing ciphertext reads KEPT (proven by the fixtures; mutation check —
  upstream's unmodified EE module gives 16 failed + 145 errors); written format KEPT
  (`ONYXENC2`; upstream's `\xffONYX` envelope becomes the writer only with EE code AND
  mode `disabled` AND `ENCRYPTION_WRITE_KEY_ID` set); **no automatic re-encryption
  trigger** — `rotate_encryption_key` is called only from `scripts/reencrypt_secrets.py`,
  and it refuses in KMS mode; startup validation PORTED at all nine entry points (offline;
  the KMS round trip stays in the API lifespan and the Celery app); no fork caller passed
  `key=`; `reencrypt_secret_values.py`, KV store, `unstructured.py`, masking helpers,
  `app_configs.py` KEPT; upstream's `test_encryption.py` identical to upstream and green.
- Least sure: with EE code + disabled mode a plaintext value that literally begins
  `ONYXENC2` now raises; Celery exits only on the offline check — a failed KMS round trip
  still just logs (unchanged); `SECRET_ENCRYPTION_REQUIRED=true` with `disabled` now also
  stops alembic, beat, bots, MCP, webhook server, sandbox proxy; with EE code + KMS the
  round trip runs in lifespan only (upstream removed `test_encryption()` from
  `ee/onyx/main.py`); `scripts/decrypt.py` imports the private `_decrypt_bytes`.
- New upstream patterns:
  - **"KMS encryption: keep ours entirely" no longer holds** — both encryption modules,
    `main.py` and `app_base.py` conflict now; the EE module is upstream's with a fork
    hand-off, the MIT module is the fork's with upstream's public API.
  - Upstream scripts import `ee.onyx.utils.encryption` directly and call
    `global_version.set_ee()`, bypassing versioned dispatch — fork awareness has to live
    INSIDE the EE module and the job, not only in the MIT module.
  - Upstream's legacy reader returns any UTF-8-valid bytes as plaintext (shown on a
    synthetic `ONYXENC2` blob) — hence the refusal in `decrypt_with_keyring`.
  - Fork test fixtures that swallow `AttributeError` hide upstream removals.
  - Pre-existing, found here: `tests/unit/onyx/server/test_route_contract.py` (upstream
    #15991) fails in the fork — CRM / Calendar / fork-chat routes are not in upstream's
    committed route manifest. Handled in post-sync verification.
- Verification (agent): ruff clean; ty gate PASS (69/112, none new); pytest fork KMS +
  config + KV + unstructured 37 passed, upstream `test_encryption.py` 55 passed, compat
  file 195 passed, adjacent files 1293 passed; upstream's seven backend lint checks pass
  (three need `PYTHONUTF8=1` on Windows); `get_application()` + `check_router_auth` 674
  routes (684 with the license opt-out + custom jobs); with the tunnel env (KMS, required,
  opt-out) zero AWS client requests through validation and app construction —
  `ensure_secret_encryption_ready` is the first to ask SSM; alembic single head
  `9fcb7dc4f567`. NOT RUN: external_dependency_unit (Postgres at `b3e1f7a2c9d4`, not
  head; no Redis), tsc / jest (no web file changed), integration, anything against real
  AWS.
- DEPLOY FLAGS: no migrations, dependencies or compose image changes. Env: new optional
  `ENCRYPTION_KEYS`, `ENCRYPTION_WRITE_KEY_ID` — ignored in KMS mode with a startup
  warning; the tunnel env needs nothing new. Every process validates encryption settings
  at startup. `python -m scripts.reencrypt_secrets` has a new CLI (no old-key argument,
  default is execute) and REFUSES in KMS mode; the fork tool stays
  `python -m onyx.db.reencrypt_secret_values`.
- Codex review (astra high, strict brief): **PASS**, one SHOULD-FIX, SKIPPED as an
  operator-only edge: `python -m scripts.decrypt <hex> --key <nonempty>` on an `ONYXENC2`
  value used to ignore the key and decrypt through KMS; it now goes to the EE keyring and
  exits 1. Omitting `--key` works at both revisions (and is the documented KMS usage).
  Verified by Codex: the pre-batch writers reproduce all 40 fixture ciphertexts byte for
  byte from their recorded nonces / IVs, so the fixtures are genuine; HEAD reads all 15
  KMS and 25 CBC fixtures plus plaintext through the public wrappers, `EncryptedString`
  (40) and `EncryptedJson` (8); prefix detection, schema AAD, version parsing, nonce / tag
  handling, CBC key trimming, fallback order, errors and caching unchanged; identical
  `ONYXENC2` bytes from both revisions for all 256 version-byte values; MIT local-dev
  writes stay UTF-8 plaintext; no automatic rotation or repair trigger; all three CLI
  modes refuse KMS mode before keyring or database access; in disabled mode a mocked
  mixed batch SKIPS all 15 `ONYXENC2` rows as unreadable and converts only the plaintext
  row; validation passes offline at every entry point (KMS with absent, short and full
  legacy key; local dev with nothing set), invalid KMS settings still fail, API and
  workers keep their readiness round trip (live startup and AWS NOT verified); no
  application path reads or writes secrets directly with the EE keyring; re-encryption
  helper, KV cache, Unstructured key handling and masking unchanged (287 + 48 tests);
  single head `9fcb7dc4f567`; 684 MIT-mode routes; fixtures are synthetic, no real AWS
  identifiers.

## Batch 10 — dc9fab6251 (2026-12-01, 107 commits, 504→397 behind; ~36 min merge)

- Merge commit 38fe5dc4f1; follow-ups 406e8a6412, 287f41880b, de2d02fef5, b9c3e4292f,
  787b51b211. **The merge commit alone fails ruff / ty (fork callers) and the fork web
  tests.** Batch cut around upstream's shared chat/Craft timeline (#17538 … #17991), agent
  questions (#18008), integrations tables (#17794), the `postgres_query` tool
  (#17826-#17829) and model-published files (#18093).
- Conflicts: 21 (as probed).
  - Blends: `access/access.py` (upstream `get_chat_output_file_row` + inlined stamp
    check; fork chat-upload owner check and CRM profile-picture check kept; fork
    `_user_can_access_chat_image_gen_file` RETIRED — upstream inlined it),
    `chat/agent.py` (upstream `question_tool` + fork `timezone`),
    `chat/process_message.py` (upstream `USER_INPUT_PENDING` raise + fork
    `_check_regenerate_flag`), `chat/prompt_utils.py` (`ToolPreference` /
    `preferred_tool` + `timezone`; `CRM_GUIDANCE` beside `POSTGRES_QUERY_GUIDANCE`),
    `chat/renderer.py` (`PostgresTool.NAME` + `*PAYLOAD_TOOL_PACKETS` in the
    generic-delta exclusion), `db/chat.py` (`fork_chat_session` ported from
    `tool_selection` to `tool_options`), `file_store/utils.py` (upstream
    `save_chat_output_file` / `chat_output_file_type`; fork SSRF-safe, size-bounded
    `save_file_from_url` and `chat_image_gen_metadata` kept — upstream's uses plain
    `requests.get`), `prompts/prompt_utils.py` (fork timezone, else upstream
    `datetime.now(UTC).astimezone()`), `prompts/tool_prompts.py`, `tools/constants.py`,
    `pyproject.toml`, `web/.oxlintrc.json` (fork override globs repointed to
    `src/lib/timeline/chat/renderers/crm/**`), `renderMessageComponent.tsx` (upstream
    paths + Postgres / PublishFiles; fork CRM check before reasoning),
    `useChatSessionStore.ts`, `ChatUI.tsx`,
    `backend/lint/db_ops_outside_db_baseline.txt` (upstream emptied it; regenerated — 6
    fork files / 23 ops).
  - TAKE THEIRS + port: `tools/tool_constructor.py` (seven fork branches now
    `tools.append(...)`), `toolDisplayHelpers.tsx` (fork `getToolName` cases kept;
    `getToolIcon` RETIRED, upstream removed it).
  - ACCEPT DELETE: `AgentTimeline.tsx`, `CollapsedStreamingContent.tsx`,
    `useTimelineExpansion.ts` (fork delta was b4a033ab62 cosmetics).
- Out-of-marker fixes:
  - In the merge commit: `CrmToolRenderer(.test).tsx` git-moved to
    `web/src/lib/timeline/chat/renderers/crm/` (git followed upstream's tree move for
    fork-MODIFIED files but left the fork-ONLY renderer stranded in the old path).
  - 406e8a6412 — `process_email_crm.py` passed the removed `ask_for_approval` (TypeError
    on every run); now `approval_mode=ApprovalMode.NO_APPROVER`.
  - 287f41880b — chat fork copies published files (`CHAT_ARTIFACT`, branch's own prefix
    and stamp), answered / cancelled `question_request` rows (waiting ones skipped on
    purpose), `tool_options`; `approval_request.integration_id` not copied (approvals
    never are).
  - de2d02fef5 — fork tools in the shared timeline: steps now START FOLDED and a failed
    fork call has no `error` packet, so it looked finished — `isPayloadToolErrorPacket`
    (`packetHelpers.ts`, `transformers.ts`) marks it failed; Calendar icon restored;
    backend v2 wire `acp_stream.py` gets the seven fork starts and marks an error payload
    `failed`. New `forkToolsTimeline.test.tsx` (14 tests through `AgentMessage`; 13 fail
    with the two fork lines mutated), `test_fork_tools_acp_stream.py` (15),
    `test_fork_tools_construction.py` (all seven through `construct_tools`).
  - b9c3e4292f — ten fork files baselined for TID251 / DTZ001 in `pyproject.toml`;
    `_FORK_MARKERS` in `backend/lint/check_migration_design.py` exempts fork revisions up
    to `9fcb7dc4f567` (7 findings in 4 applied fork migrations otherwise) — an edit to an
    upstream lint file.
  - 787b51b211 — alembic merge `b102996d8b58` (65f8d8cd1bf3 + 9fcb7dc4f567).
- Status of the flagged items: the fork web client uses **v1 packets only** (nothing sends
  `protocol_version`); three render paths exist and all are covered (v1 → `AgentMessage`
  → `RunCard` → `findRenderer`; the web's unused chat adapter; the backend v2 wire). Tool
  schema dump byte-identical before / after. The question tool is offered only for an
  INTERACTIVE turn of a non-anonymous user, so email→CRM cannot park on one; weekly
  summary does not call the chat pipeline. `postgres_query` NOT APPLICABLE to fork data:
  allowlist of five tables (`PostgresToolTable`: document, hierarchy_node, chat_session,
  chat_message, search_doc), chat history filtered to the caller's own non-deleted,
  non-incognito sessions, refused for the anonymous user; NOT seeded by a migration and
  has no tool row — added to every turn with internal search, off with
  `DISABLE_POSTGRES_QUERY_TOOL=true`. Migration 730bce2814a0 touches only tool rows with
  `in_code_tool_id IS NULL`.
- Least sure: `NO_APPROVER` for email→CRM — an Ask-policy MCP / OpenAPI action on that
  persona is no longer offered (before: it ran unasked; `RUN_WITHOUT_ASKING`, as the
  evals use, would keep that); question-request and published-file copies tested against
  the fake DB only; step headers stay "CRM Search" etc. while running and when done (not
  seen in a browser).
- New upstream patterns:
  - **Upstream moved a whole tree** (`app/app/message/messageComponents/timeline` →
    `lib/timeline`): fork-only files in the old tree are stranded with no conflict; oxlint
    override globs and the playbook's feature table name the old path.
  - A new upstream default ("steps start folded") silently hid a fork state (tool error).
  - Upstream lint checks exempt old code by ancestry of an upstream marker revision; fork
    revisions need their own marker.
  - Kwargs of `run_chat_turn` changed twice in two batches (`ask_for_approval` →
    `approval_mode`) — the headless caller breaks with a TypeError, no conflict.
  - New recurring conflicts: `backend/lint/*_baseline.txt`, `tools/tool_constructor.py`
    (rewritten again), `toolDisplayHelpers.tsx`.
- Verification (agent): ruff clean; ty gate PASS (69/112, none new); pytest fork suites
  950 passed; blended areas 4,682 passed / 133 failed, all environmental (131 code-mode
  `monty`, crawler body-bounds, csv MIME); final re-run 685 passed; nine backend lint
  checks, migration determinism and feature map pass (`env_inventory --check-baseline`
  fails as before); `get_application()` + `check_router_auth` 655 routes (665 with the
  license opt-out + custom jobs); alembic single head `b102996d8b58`; tsc 0 (own
  `@onyx-ai/shared` build); jest 83 suites / 1,034 passed; oxlint 0 errors on touched
  files; 9 catalogs × 7,314 keys, 14 fork keys. Installed in main's venv:
  `power-pptx==2.15.0` (`--no-deps`). NOT RUN: external_dependency_unit, integration,
  e2e, next build, oxfmt, full unit suite, browser, live Celery, migrations against a
  database, a live v2 stream.
- DEPLOY FLAGS: migrations 2bb0e564ae2d, 730bce2814a0, 65f8d8cd1bf3, merge b102996d8b58.
  **730bce2814a0 commits mid-run, drops `chat_session.tool_selection`, and decrypts MCP
  admin configs for per-user API-key servers — needs KMS access; on failure it only warns
  and skips the header template.** `docker-compose.prod.yml`: nginx 1.25.5-alpine →
  1.30.7-alpine — **the tunnel compose still has 1.25.5 and needs the change by hand.**
  Python: dev-only `power-pptx`; `pre-commit` replaced by `prek`. Env: optional
  `DISABLE_POSTGRES_QUERY_TOOL`. API: `allowed_tool_ids` / `preferred_tool_id` rejected
  (use `tool_options`); 19 fewer routes. User-visible: new timeline (steps start folded);
  agents can ask questions; `postgres_query` in every chat with internal search; MCP /
  OpenAPI tools become integrations / plugins.
- Codex review (astra high, strict brief): **PASS**, no findings. Verified: on the web
  client's v1 path all seven tools have a named step and an expandable body, live and on
  reload; an error payload marks the folded step failed; parallel calls keep separate
  steps; each multi-model panel gets its own packets; no duplicate, dropped or
  permanently running fork step; the new test opens the real `RunCard`. One start, one
  tool-specific delta, one section end per call incl. error and replay; names, schemas
  and availability conditions match the pre-batch tip; all seven preferred-tool and
  disable cases via `tool_options`; 3 prompt tests. `NO_APPROVER` keeps the built-in CRM
  tools, the anonymous job gets no question tool and cannot park (143 custom-job tests).
  `postgres_query`: five targets only, history enforces ownership and excludes deleted,
  incognito and child sessions; **the anonymous email→CRM job DOES receive
  `postgres_query` when its persona has internal search, but all three history targets
  reject it before opening a database session** (documents stay under the search ACL).
  Branching: no new ordinary-chat table or column missed; published files point at
  separate blobs with the branch's prefix and stamp (40 tests). File access: stamped
  outputs readable by the owner and readers of a public non-deleted chat; legacy image
  rule, raw-upload owner check and CRM profile-picture check preserved; every previously
  protected URL caller still uses the SSRF-safe, size-bounded fetch. Migration
  730bce2814a0 leaves the seven built-in rows and persona links intact; a simulated
  decryption failure warns, skips that header template and continues; the lint exemption
  ends at the ancestors of `9fcb7dc4f567`. 54 fork-only modules import; 665 MIT-mode
  routes; 575 revisions under the single head; 9 catalogs × 7,314 keys. Tools run 1,131
  passed (one timeout in an out-of-scope coding-agent test).

## Batch 11 — 28fc8f7b56 (2026-12-01, 192 commits, 397→205 behind; ~63 min merge)

- Merge commit 00b876b5e9; follow-ups ead4d41e68, 6fd17ac929, 943d421f05, a1834ef39f,
  3cbc6b72ba, 2c37a22d76, 09699f0c5b, a5d7cae71f. **The merge commit alone fails fork
  tests and the raw-upload route.** Batch cut just before upstream moved Chat's message
  components into `lib/timeline` (#18443).
- Conflicts: 31 (as probed; i18n catalogs auto-merged).
  - Blends: `access/access.py` (docstring only), `chat/files.py` (upstream `indexed` +
    fork `estimate_tokens`), `chat/renderer.py` (three fork PAYLOAD branches kept;
    coding-agent branches dropped), `db/chat.py` (import union; chat fork ported to chat
    artifacts), `file_store/utils.py` (fork SSRF-safe `save_file_from_url` kept; upstream's
    simpler `save_chat_output_file`), `imap/connector.py` + `imap/models.py` (fork
    retries, timeout, retention, quoting, owner split, body parsing kept; upstream's
    per-message failure, INTERNALDATE filter, optional sender/date, id fallback taken),
    `acp_stream.py` (`_FORK_PAYLOAD_DELTAS` + upstream `_PRE_STARTS`),
    `navigation/hooks.ts`, `lib/timeline/acp.ts`, `lib/timeline/chat/events.ts` (fork
    crm/calendar entries on upstream's lists), `providers.tsx` (+test) (upstream per-file
    temp ids; fork `getTempIdMap` kept; **`buildFileKey` re-added — auto-merge deleted it
    and the raw-upload route still needs it**), `useChatController.ts`, `AppPage.tsx`
    (context-token code dropped with upstream; branch + index-for-later kept),
    `useChatSessionController.ts` (both load guards; project-files fetch dropped).
  - Both sides: `main.py`, `streaming_models.py`, `test_websearch_utils.py`, `types.ts`,
    `useChatSessionStore.ts`.
  - KEEP OURS minus CodingAgent: `session_loading.py`, `built_in_tools.py`,
    `tool_constructor.py`.
  - TAKE THEIRS + port: `AgentMessage.tsx` (`onBranch`), `FieldRendering.tsx`
    (`min={field.min ?? -1}`, Calendar form), `ChatUI.tsx` (branch-origin row outside the
    turn groups; error pager inside the error's row; fork "reveal without anchor" RETIRED
    — upstream's `ChatScrollContainer.tsx` covers it), `toolDisplayHelpers.tsx` (fork
    `getToolName` RETIRED, no caller left), `lib/utils.ts` (`formatBytes` removed; fork
    `cn` kept).
  - ACCEPT DELETE / upstream version: `DynamicBottomSpacer.tsx`,
    `ChatScrollContainer.tsx`.
- Out-of-marker fixes:
  - 6fd17ac929 — the raw chat upload route read the removed
    `acceptable_file_to_token_count`: **AttributeError on every raw upload** (found by ty;
    a `SimpleNamespace` test hid it). Also ports #18219: a code upload promoted by "Index
    for later" becomes a SKIPPED user file, not queued.
  - 943d421f05 — tool-result spilling: runs only in a chat with a sandbox VM
    (`HARNESS_SANDBOX_ENABLED`), independent of `CODE_MODE_ENABLED`; over 50,000 chars, or
    over 6,000 once the step used 200,000. `crm_search` was exempt by upstream's rule, the
    other six fork tools were not — all seven now exempt (`spill.py`), since the cards are
    built from the result JSON. New `test_fork_tools_large_results.py`.
  - a1834ef39f — email→CRM chat gets a title up front; otherwise upstream's parallel chat
    naming starts a thread and one model call per email.
  - 3cbc6b72ba — `os.register_at_fork` guarded in upstream's `search_samples.py`; without
    it nothing that imports `SearchTool` loads on Windows (an edit to an upstream file;
    upstream/main adds another one in `fleet_telemetry.py`).
  - 2c37a22d76, a5d7cae71f — fork step renderer: content is null until the result (a
    finished call no longer keeps a pulsing dot), header reads "<tool> failed" on an error
    payload; timeline tests.
  - 09699f0c5b — fork tests ported; ead4d41e68 — alembic merge `f0f7c9eb6ab4`.
- Status of the flagged items: `user_preferences` move NOT APPLICABLE (the fork added no
  column to `user` and reads none of the 21 moved ones; CRM settings live on the admin
  `ChatPreferencesPage.tsx`, not the reorganised user settings). `run_chat_turn` signature
  unchanged. Think tool / coding agent removals clean (registry pinned as upstream's eight
  + fork's seven). User-delete cleanup (#18419) only deletes files after commit; fork FKs
  to `user` are SET NULL or CASCADE. Integrations gate is frontend-only. Document
  conversion stage is OPTIONAL and off by default (`ENABLE_CONVERSION_STAGE`); tunnel
  compose and dev launcher need nothing. `/app/crm` navigation and the Calendar form
  field kept. Tool dump of the seven tools byte-identical before / after.
- Least sure: branch artifact rows ran on the fake DB only (on Postgres the version insert
  depends on the file store having committed the copy's record); in a one-turn branch the
  origin row sits just above the viewport on open (not seen in a browser); the IMAP window
  is now exact, not whole days, and a sender-less mail has empty `primary_owners`;
  "<tool> failed" is a new header string; email→CRM chat titles now carry the email
  subject; raw uploads still match temp ids by size+name (upstream's same-name fix not
  ported).
- New upstream patterns:
  - Upstream renamed a model field a fork route reads; only ty caught it (the fork's test
    used a `SimpleNamespace`).
  - Upstream code can be POSIX-only at import (`os.register_at_fork`).
  - An auto-merge can DELETE a helper the fork still calls (`buildFileKey`) — no conflict.
  - `git merge-tree --write-tree` gives the pure merge, which separates resolutions from
    out-of-marker edits when reviewing.
  - New recurring conflicts: `imap/*`, `acp_stream.py`, `providers.tsx`,
    `lib/timeline/{acp,chat/events}.ts`.
- Verification (agent): ruff clean; ty gate PASS (69/112, none new); pytest blended areas
  4,791 passed / 138 failed (135 code-mode `monty`, crawler, csv MIME, one fork mock —
  fixed); final re-run 1,849 passed / 2 failed (`time.tzset`, Windows-only, upstream's new
  `test_imap_poll_window.py`). Mutation checks: artifact copy off → 4 fail; spill
  exemption off → 12; web error mapping off → 6; loading port off → 5. Nine backend lint
  checks, migration determinism, feature map pass. `get_application()` +
  `check_router_auth` 684 routes (694 MIT + custom jobs); 54 fork-only modules import;
  alembic single head `f0f7c9eb6ab4`; tsc 0 (own shared build); jest 146 suites / 1,719
  passed; oxlint 0 errors on touched files; 9 catalogs × 7,888 keys, 14 fork keys. Nothing
  installed in main's venv. NOT RUN: external_dependency_unit, integration, e2e, next
  build, oxfmt, full unit suite, browser, live Celery, migrations on a database, any
  sandbox VM.
- DEPLOY FLAGS: migrations 170d8004af5b, 2d7510746863, 3b7e2c9d41a6, 3f7b2c9d4e61,
  4d900adc4242, 5d1f8a6c2e47, 7a3c9e5b1d08, c2caf6a8285c, c4e8a1f3b2d7, c828aae2888b,
  d5f9b2a4c3e8 (**drops 21 `user` columns** after copying them to `user_preferences`),
  e08a3dc8052a, e6a0c3b5d4f9, f7b1d4c6e5a0, fe5404156f8c (deletes the CodingAgentTool
  row), merge f0f7c9eb6ab4. **Upstream rewrote 730bce2814a0 (landed in batch 10): it now
  decrypts with env keys only, so under KMS a per-user API-key MCP server's header
  template is skipped with a warning** (the fork has no MCP servers). Web:
  `@jvmr/pptx-to-html` 1.1.2, `react-easy-crop` 6.2.5 (`bun install`). Python: none.
  `MAX_LLM_CYCLES` default 6 → 30 (email→CRM turns can run longer). Fleet telemetry (on
  unless `DISABLE_TELEMETRY=true`) now also sends LLM failure category, provider type,
  active users and build commit. No image change in `docker-compose.prod.yml`.
- Codex review (astra high, strict brief): **PASS**, no findings. Verified: all seven
  fork tools keep their complete result JSON — a 60,738-character result after the step
  budget was already exceeded reached the model request, the live packet and the replayed
  packet in full, with the sandbox hook off and with a mocked VM. v1 timeline: named step,
  loading body while running, own body on success / reload, failed header + error body on
  a tool error, single step as its own card, parallel calls separate, `onBranch` on both
  toolbars. Raw uploads: temp id + token count per accepted file, attach on send, "Index
  for later" queues a document and saves a code file as SKIPPED; no production fork caller
  of a removed helper (118 tests). Branching: distinct artifact rows, version rows, blobs
  and thumbnails, parents flushed before dependents, no new ordinary-chat table or column
  missed; origin row once outside the turn groups, error pager inside its own row (44
  tests; real Postgres inserts not verified). Email→CRM: non-empty title before turn
  preparation, so no naming thread; call matches `run_chat_turn` (151 tests). IMAP:
  retention clamps the start before the exact `[start, end)` INTERNALDATE filter,
  consecutive windows pass, connection errors stay on the retry path (64 tests; the two
  Windows `time.tzset` cases fail). No fork access to the 21 moved `User` columns;
  fe5404156f8c deletes only `CodingAgentTool`; fork FKs SET NULL / CASCADE (live user
  deletion not verified). 54 fork-only modules import, 415 imported-function calls match
  their signatures; 694 MIT routes with custom jobs; 591 revisions under the single head
  `f0f7c9eb6ab4`; 9 catalogs × 7,888 keys. 1,634 targeted tests passed.

## Batch 12 — 0317fc57bc = upstream tip (2026-12-01, 205 commits, 205→0 behind; ~78 min merge. SYNC MERGE COMPLETE)

- Merge commit 231cd01f3e; follow-ups a71944973e, 3ec8366f44, bc6019b674, 556d4b2564,
  3382da53d4, e73c4e5823, fd9c619c1d, ff39150da0, 0eb36aef24, 2ac40da3fa, c18578ee39.
  **The merge commit alone cannot start a chat with a fork tool** (a71944973e) and does
  not import tools on Windows (3ec8366f44).
- Conflicts: 39 (as probed; nine are the i18n catalogs).
  - Blends: `chat/agent.py` (upstream `ChatFeature` signature + fork `timezone`; the
    fork's `saved.timezone` restore check RETIRED — upstream dropped the whole check),
    `chat/restoration.py` (`timezone=state.timezone` is now the only carrier into a
    resumed turn), `chat/files.py` (plaintext helper moved upstream;
    `add_raw_upload_token_counts` kept), `chat/prompt_utils.py` +
    `prompts/tool_prompts.py` (upstream signatures; `CRM_GUIDANCE` and the calendar line
    follow the tools section), `chat/renderer.py` (fork PAYLOAD branch +
    `self._own_end`), `db/chat.py` (import union; chat delete = upstream batches + fork
    "promoted raw upload is kept" + plaintext delete), `tools/constants.py` (fork names +
    `WEB_FETCH`; `CITEABLE_TOOLS_NAMES` removed with upstream), `useChatController.ts`,
    `ChatUI.tsx`, `FileCard.tsx`, `useTypewriter.ts`, `MessageTextRenderer.tsx` (fork
    `flush` — a user stop snaps the typewriter text — kept; upstream does not cover it).
  - Both sides: `main.py`, `chat_backend.py`, `sandbox/spill.py`, `streamingModels.ts`,
    `AppInputBar.tsx`, `providers.tsx` (+test), `useChatSessionController.ts`.
  - TAKE THEIRS + fork port: `AgentMessage.tsx`, `MessageToolbar.tsx`,
    `MultiModelResponseView.tsx`, `AppPage.tsx`, `transformers.ts`.
  - ACCEPT DELETE (fork delta ported to the new path): old-path `HumanMessage.tsx`,
    `MemoizedTextComponents.test.tsx`; `renderMessageComponent.test.tsx` moved with the
    tree.
  - `svcSS.ts` — KEEP OURS + `magicLinkEnabled`.
  - Nine i18n catalogs — key union: 9 × 8,162 keys, 14 fork keys, upstream values.
- Out-of-marker fixes:
  - In the merge: `crm_search` re-added to `CITEABLE_TOOLS_NAMES`, which moved to
    `chat/citation_utils.py` with the conflict only at the deletion.
  - a71944973e — **upstream sorts tools by `Tool.rank`; the seven fork tools had none, so
    every chat with one raised AttributeError.** Added `ToolRank.CRM` / `CALENDAR` (an
    edit to upstream's `tools/ordering.py`; CRM tools now follow upstream's built-ins);
    new `test_fork_tools_order.py`.
  - 3ec8366f44 — `os.register_at_fork` guard in `fleet_telemetry.py`.
  - bc6019b674 — alembic merge `d3a8e1c47b56`.
  - 556d4b2564 — chat fork: artifact `name`, `version_reason`, PENDING index status
    copied; `preview_file_id` not copied; publish result text names the branch's artifact.
  - ff39150da0 — CRM guidance placement in the prompt token estimate (one upstream test
    edited).
  - 0eb36aef24 — web: stale import paths; **duplicate `Message.timeSent`: both sides
    added the field with different meanings — upstream stamps each live node, which split
    live multi-model turns in the fork's grouping** (fixed + test); raw uploads not
    removable while uploading; three test files.
  - 2ac40da3fa — route manifest (+49 fork routes; fixture pins `ENABLE_CUSTOM_JOBS`).
  - c18578ee39 — `__init__.py` in the fork KV test dir (a basename clash with a new
    upstream test stopped unit collection).
  - 3382da53d4, e73c4e5823, fd9c619c1d — fork tests ported; new timezone-restoration test.
- Status of the flagged items: nothing left under `web/src/app/app/message/`; `onBranch`
  on assistant and user messages; edit-in-composer and branch prefill are separate paths.
  The step-list "cap" is a scroll area, nothing is dropped; `forkToolsTimeline.test.tsx`
  passes unchanged. Tool dump of the seven tools byte-identical before / after. Fork
  tools have no approval scope in either approval mode; `process_email_crm.py` matches
  the `run_chat_turn` signature. No fork importer of the moved custom-tool module, the
  removed `/api/skills` routes, the audit module (moved to EE) or the usage-limits
  module. `buildFileKey` and `getTempIdMap` present; a pasted-text "attachment" is a
  composer tile inside the message text (no upload, no file). Spill exemption, renderer
  branches and ACP starts intact. Magic link off by default. Suggested questions only
  with `IS_PLAYGROUND=true`. Nothing sandbox-related starts without Firecracker + a
  template (`SANDBOX_RUNTIME` defaults to `pod`); new beat
  `check-for-chat-artifact-indexing` every 20 s is a no-op without artifacts. Held-back
  `.claude/settings.json` / `.codex/hooks.json` untouched by upstream in this range.
- Least sure: branch prefill vs upstream's new composer drafts (`AppInputBar.tsx`),
  traced on paper only; two new `ToolRank` members in an upstream enum; the shared
  `timeSent` for live multi-model replies relies on nothing restamping nodes mid-stream;
  branch artifact copies start PENDING for search indexing (fake DB only); an owner can
  no longer read a deleted chat's files (upstream #18645; fork test changed to match).
- New upstream patterns:
  - A class attribute upstream only ANNOTATES on the base (`rank`) breaks fork subclasses
    with no conflict, ruff or ty signal — only at runtime.
  - A constant can move files with the conflict only at the deletion; the fork entry is
    lost at the destination.
  - Both sides can add the same field with different meanings (`timeSent`).
  - A new upstream test basename can stop the whole unit collection; targeted runs do
    not show it.
  - A resent message's files are now the caller's job (`resendFiles`).
  - New recurring conflicts: `tools/ordering.py`, `chat/citation_utils.py`,
    `FileCard.tsx`, `AppInputBar.tsx`, the moved message components.
- Verification (agent): ruff clean; ty gate PASS (69/112, none new); nine backend lint
  checks pass; pytest fork + blended on HEAD 2,335 passed / 3 failed (2 Windows `tzset`,
  route-contract GET-write); full unit suite in shards (21,666 collected) ≈21,300 passed,
  ≈450 failed or errored, all Windows / no-Redis classes (code-mode `monty` ≈180,
  `os.uname` ≈95, craft sandbox ≈85, pptx, zoom, `SIGALRM`), none in fork code, not
  compared with a pre-batch run. Mutation checks: rank removed → 6 fail; restoration
  timezone → 1; shared time → 1; error mapping → 7. `get_application()` +
  `check_router_auth` 688 routes (698 MIT + custom jobs, 700 with magic link); 41 fork
  modules import; single head `d3a8e1c47b56`; tsc 0; jest 178 suites / 2,000 passed;
  oxlint 2 pre-existing fork errors. `sync-verify.sh --full`: 10 pass / 4 fail / 1 skip
  (conflict-marker false positive in an upstream lint test; next build cannot resolve
  `next` through junctioned `node_modules`; unit suite — the collection clash, since
  fixed; secrets grep — hits in upstream fixtures against a far-behind origin/main).
  Route contract: manifest test passes; the GET-write test fails on five fork routes
  (Calendar authorize / callback, `/user/crm/contacts`, `/user/crm/settings`,
  `/search-settings/unstructured-api-key-set`). Nothing installed in main's venv. NOT
  RUN: next build, external_dependency_unit, integration, e2e, oxfmt, browser, live
  Celery, migrations on a database.
- DEPLOY FLAGS: migrations 00a73eb4dccf, 651681a57efa, 78852b5a0db6, 933a21d46472,
  a4253e609025, c14c2689b392, ce6d912380d7, d04326aae2f9, d6ab08737c37, merge
  d3a8e1c47b56 — **a4253e609025 and c14c2689b392 commit mid-run and build indexes
  concurrently.** Web: `shiki` 3.23.0 added; highlight.js, lowlight, rehype-highlight,
  `@jvmr/pptx-to-html` removed (`bun install`). Python: dev group only. Env:
  `MAGIC_LINK_ENABLED` (off), `DISABLE_POSTGRES_QUERY_CONTENT_FILTER`, `IS_PLAYGROUND`
  (off). Routes: `/api/skills` gone (now `/api/plugins`). No image or service change in
  `docker-compose.prod.yml`. Telemetry (unless `DISABLE_TELEMETRY=true`) now also sends
  usage / setup / weekly chat counts, tool call and failure counts by kind (fork tools
  count as `other`), login and MCP failure counts, the pre-v5 install ID. User-visible:
  Shiki highlighting; edit a sent message in the composer; long pastes become a tile;
  upload progress and cancel; message times; **PowerPoint / Word previews now need a
  sandbox VM** (in-browser renderer removed).
- Codex review (astra high, strict brief): **ISSUES**, two findings in the web composer,
  both SKIPPED after triage (follow-ups, not regressions against the pre-sync behaviour):
  1. (Codex: MUST-FIX) Branch from a user message, edit the prefilled text, refresh — the
     edit is gone. `AppPage.tsx` passes the branch prefill as `initialMessage`, and
     upstream's new draft storage in `AppInputBar.tsx` is off whenever that prop is
     non-empty (upstream's rule for a URL prompt). Skipped: before this sync a refresh
     lost any unsent text in every chat; the branched chat simply does not get upstream's
     new draft persistence while the prefill is applied. Possible follow-up: switch draft
     storage off only for a URL prompt (`initialMessage && !initialMessageKey`).
  2. (SHOULD-FIX) Start a raw upload, edit an earlier message, press Escape — the
     restored draft has lost the attachment (`beginChatUpload` does not register the
     temporary id with upstream's `trackUpload`). Skipped: rare sequence.
  Verified OK: all seven fork tools keep names and schemas, stay direct tools under both
  runtime shapes (GPT and Gemini use the OpenAI shape), construction / ranking / binding
  / dispatch / renderer lookup / ACP packets pass; prompt keeps CRM guidance, calendar
  instruction and the timezone date line, also after checkpoint restoration; `crm_search`
  still citeable; CRM write tools have no approval scope in interactive and `NO_APPROVER`
  turns (143 custom-job tests); both branch buttons, session-keyed prefill, origin row,
  error pager, live multi-model grouping, single-model timestamps on reload; stop flushes
  the full text; upload success / rejection cleanup / resend / edit / regeneration keep
  their files; branch copies own artifact rows, versions, blobs, thumbnails, and the beat
  task picks up copied PENDING rows with bounded retries; replay gives one start, one
  delta, one end per call; 54 fork-only modules import, 415 calls match signatures, 1,073
  local web imports resolve; single head `d3a8e1c47b56`; 702 MIT routes (704 with magic
  link); `svcSS.ts` sets `magicLinkEnabled` on both paths; 9 catalogs × 8,162 keys.
  1,830 targeted tests passed (one upstream crawler deadline test failed on timing).
  Not verified by Codex: browser behaviour, jest, live Celery, live indexing.

## Post-sync (2026-12-01) — main at 0 behind upstream (0317fc57bc)

- Route contract: five fork GET handlers that write by design are baselined with a
  reason in `route_contract_baseline.json` (Calendar OAuth authorize / callback, parity
  with gmail / google-drive; `/user/crm/settings` and `/user/crm/contacts` create the
  single CRM settings row on first use; `/search-settings/unstructured-api-key-set`
  read-repairs a legacy plaintext key). `test_route_contract.py`: 6 passed.
- Checks run on main after the last merge: `ruff check backend/` clean; ty gate PASS
  (ty 0.0.63, 69 production / 112 tests, none new); alembic single head `d3a8e1c47b56`;
  secrets grep over the whole fork delta (`git diff upstream/main HEAD`) — only
  placeholders and generated-password lines. Everything else in the batch 12
  verification list was run by the batch agent on the identical tree.
- NOT RUN in this sync: `next build`, external_dependency_unit, integration (incl.
  `test_chat_fork.py`), e2e, oxfmt, a browser pass, live Celery email→CRM, migrations
  against a database, code mode / sandbox VM, real AWS KMS. Main's `.venv` and
  `web/node_modules` are still the pre-sync installs plus a few packages agents added
  for verification — rebuild both before running the app (the venv from the current
  pins, `bun install` in `web/`, rebuild `web/lib/shared`).
- Open owner decisions (not applied): Vespa removed upstream vs the tunnel compose and
  `scripts/run_infra.ps1`; nginx 1.25.5 → 1.30.7 in the tunnel compose; upstream agent
  hooks in `.claude/settings.json` / `.codex/hooks.json` held back; telemetry on unless
  `DISABLE_TELEMETRY=true`; `LICENSE_ENFORCEMENT_ENABLED=false` kept as the fork's
  opt-out; `postgres_query` in every chat with internal search
  (`DISABLE_POSTGRES_QUERY_TOOL=true` turns it off).
- Skipped Codex findings since batch 8 (earlier batches list theirs in their own
  sections): a branch from a user message drops its `@` skill in the prefill (b8);
  `scripts/decrypt.py --key` on an `ONYXENC2` value exits 1 (b9); the two composer
  findings above (b12).
- Leftover agent worktree folders under `.claude/worktrees/` that Windows could not
  delete ("Filename too long"); their branches are deleted.

## 2026-12-09 — Rehearsal on the Wrenly box (staging build)

The synced code was pushed to the `staging` branch only (`origin/main` unchanged), CI
published `:staging` images, and the Wrenly box was rebuilt to FLI's layout
(`/home/ec2-user/onyx`, project `onyx-stack`, `onyx.service`, SSM secrets, KMS) and
taken through the upgrade FLI will get. The procedure that came out of it is in
`docs/deployment-to-prod.md`, "Upgrading a tunnel box past the Vespa removal".

- Old build (`sha-8eb4fca`) on the copied data: migrations April → `f2f750c267ba` ran clean.
- Stage 1 (dual-write with `docker-compose.vespa-migration.yml`): 8,139 of 8,139 chunks
  copied from Vespa to OpenSearch, 0 errors, under a minute. Search answered from
  OpenSearch on the old build.
- Stage 2 (`staging-sha-43b207b`): migrations `f2f750c267ba` → `d3a8e1c47b56` ran clean
  on a real database; healthy 98 s after `systemctl restart`; chunk count unchanged.
- Passed in the browser on the new build: sign-in, whitelabel, old chats, internal
  search with citations, file attached in chat, project file (indexed into
  OpenSearch), ingestion API document (searchable), CRM list/search/create and the
  CRM page, `postgres_query`, code interpreter, admin pages (language models,
  indexing status, users, chat preferences with CRM settings), a KMS-encrypted
  provider key still readable, telemetry off.
- Not covered: the calendar tool (no Google connection), code mode / sandbox VM, the
  integration and e2e suites. Email→CRM was covered afterwards; see the next section.
- Seen and left alone: `cleanup_idle_sandboxes` fails once a minute with "Failed to
  load Kubernetes configuration" (same on upstream and on `sha-8eb4fca`); a full
  restart signs everyone out (Redis keeps sessions in memory only).
- Box-side changes made for the test only: a second Bedrock provider that uses the
  instance role (the stored key of the original provider is rejected by AWS with
  "account is currently being verified"), a `sync-test@wrenly.ai` admin, one test CRM
  contact and organization, one project and one ingestion document.

### Email→CRM on the staging build (same day)

The box had no mailbox, so the test used a private Dovecot container (`testmail`,
official `dovecot/dovecot:2.4.1` image, no published ports) added with an untracked
override file, `docker-compose.test-mail.yml`. The IMAP connector verifies the server
certificate, so the override also mounts a CA bundle (system CAs plus a 30-day test CA)
into `api_server` and `background` and points `SSL_CERT_FILE` at it. Python 3.13 rejects
a CA certificate without a key-usage extension; the test CA needs `keyUsage` and the
server certificate needs an authority key identifier.

- Set up through the app: the custom job (`POST /api/admin/custom-jobs/`, workflow
  `email_crm_processor`, persona 0) and the IMAP connector (admin form, connection
  check passed). `EMAIL_CRM_CUSTOM_JOB_ID` went into `env.config`.
- Email 1, from an outside sender: indexed, trigger event created, run finished in
  27 s. It created the organization, two contacts (the sender and a colleague named
  in the body) and an email interaction, with title, phone and location taken from
  the signature.
- Email 2, a teammate's note about a call: run finished in 21 s. It logged a meeting
  dated the day before, as the note said, and made no contact for the `@wrenly.ai`
  sender.
- A re-index from the beginning created no new trigger events.
- The Email Queue tab shows both emails as Processed.
- Found, and not from the sync: email 2 created second copies of both contacts. The
  model searched contacts for "Priya Raman Northwind Analytics" and got nothing,
  because `crm_search` requires every word to match and a contact's search text does
  not include its organization's name. `backend/onyx/db/crm.py` is the same on
  `sha-8eb4fca`, so FLI behaves this way today.
- Recreating the API and web containers left nginx answering 502 until
  `docker restart onyx-stack-nginx-1`; the deploy doc now says so.
- Left on the box: the `testmail` container and override file, the IMAP connector
  "Email", the custom job, `EMAIL_CRM_CUSTOM_JOB_ID` in `env.config` (backup:
  `env.config.bak-pre-email-crm-test`), four test contacts, one organization and two
  interactions. A plain `systemctl restart onyx.service` removes the container and the
  CA bundle; the connector would then fail until it is paused or deleted.

## 2026-12-10 — FLI upgraded past the Vespa removal (`sha-c3873c7`)

FLI (`i-0cd5ba2b366cd17a7`, us-east-2) went from `sha-8eb4fca` to `sha-c3873c7` with the
two-stage procedure in `docs/deployment-to-prod.md`. The commands were run by hand over
SSM as `ec2-user`.

- Preparation, no downtime: `env.config` pinned from `:latest` to `:sha-8eb4fca` (image
  IDs matched the running containers), `vm.max_map_count=262144`, a temporary 4 GB swap
  file (3.1 GB was available, no swap), `OPENSEARCH_ADMIN_PASSWORD` created in SSM from
  the box. It was created without `--key-id`, so it uses the account's default SSM key
  while the other five use `alias/onyx-secrets-key`; the box reads all six.
- `main` was pushed only after the pin (`8eb4fca5a6` → `c3873c7b93`); CI published
  `sha-c3873c7` and moved `:latest`.
- Stage 1: the copy finished within a few minutes of the task's first run. 10,932 chunks
  in Vespa, 10,932 copied, 0 errors, 10,932 in OpenSearch. A per-document comparison of
  Postgres against OpenSearch found no document with a different count.
- Postgres summed to 11,008, 76 more. The difference is 16 FAILED user files, ten of
  which keep a `chunk_count` although they never reached the index. The count query in
  the deploy doc now counts COMPLETED user files only.
- Stage 2: `git pull` needed the untracked override file removed first (the doc now says
  so). Migrations ran `f2f750c267ba` → `d3a8e1c47b56`, the stack was up within a minute
  of `systemctl restart`, the chunk count stayed 10,932, and available memory went from
  3.1 GB to 6.2 GB.
- Checked afterwards: `/api/health` 200, no background errors, sign-in, CRM search and
  update through chat, a Notion question answered with citations.
- The API server logs `404: Not Found` at ERROR level when the web app asks for
  enterprise routes this build does not have (`/enterprise-settings`, `/license`,
  billing). Wrenly logs the same lines; they are noise.
- Also confirmed by Matt the same day: uploading a file, asking about it and deleting
  it; and a real email going through email→CRM, which created a new contact.
- The file picker offers the "All Recent Files" window, which has the delete button,
  only to a user with more than three recent files (`MAX_FILES_TO_SHOW`). With three or
  fewer there is no delete in the app.
- FLI now stays on a pinned `sha-` tag. A push to `main` no longer changes what FLI runs
  until `env.config` is edited. Kept for rollback: two Postgres dumps in `~`,
  `env.config.bak-before-pin` and the `onyx-stack_vespa_volume` volume.

## 2026-12-10 — After the FLI upgrade: two CRM fixes and what users will notice

### Fixes (`main` at `b4afcc01b5`, images `sha-b4afcc0`)

- `f13cb5e9d4` — CRM search matches a contact on its organization's name. The email→CRM
  run searches by name and company together; every word had to match the contact's own
  search text, which has no organization name, so it found nothing and created the
  contact again. Checked on Wrenly: "Priya Raman Northwind Analytics" returns the
  contact, "Priya Raman Acme" returns none, a name alone is unchanged. Searching
  contacts by a company name alone now returns the people at that company. The new
  database test (`test_search_matches_contact_on_name_plus_organization`) was not run
  locally: Docker was not running.
- `37e3df13c9` — the active CRM tab was dark text on a dark fill. The redesigned Opal
  tabs paint the fill on a separate surface, which the CRM nav's overrides did not
  clear. Found by Matt on FLI after the upgrade; the Wrenly test pass had not caught it.
- Both were built on `staging`, deployed to Wrenly (now `staging-sha-b4afcc0`) and
  checked there before `main` was pushed. No migration and no compose change, so the
  FLI deploy is the routine one in `docs/deployment-to-prod.md` ("Deploying a new build
  to a tunnel box"). Matt deployed `sha-b4afcc0` to FLI the same day.

### What FLI's users will notice from the sync

From a subagent's read of `8eb4fca5a6..c3873c7b93`, checked in the code and not in a
browser unless stated. FLI runs the community edition with no sandbox, Craft or code
mode, so much of the upstream work does not reach its users.

- Searches, tool calls and reasoning show as step cards that start folded; click one
  for its details, CRM results included.
- A message can be typed while the assistant is answering; it is queued or interrupts.
- An answer keeps running on the server through a closed tab or dropped connection.
- Two new sidebar entries, Scheduled Tasks and Customize (Skills, Plugins,
  Integrations). Seen on Wrenly.
- The assistant can ask short multiple-choice questions and start sub-agents.
- The message box: edit a sent message, kept drafts, long pastes as a tile, upload
  progress with cancel.
- Ctrl+F searches the whole chat; sidebar chats have a right-click menu.
- Personal settings are now Account, Appearance, Chat Preferences, 3rd Party Access
  and Usage, with font and reduced-motion options.
- Changed: the admin menu's "MCP Actions" and "OpenAPI Actions" became Skills,
  Integrations and Plugins; an answer may take up to 30 steps (was 6); a password
  reset signs out other sessions; `postgres_query` is an upstream tool that arrived
  with this sync.
- Not visible on FLI: Craft (`ENABLE_CRAFT`), code mode (`CODE_MODE_ENABLED`), sandbox
  features, sign-in by emailed link, the enterprise and business admin pages.
- The fork's CRM, Email Queue and custom jobs had no feature changes, only porting.
  Email→CRM chats are now titled with the email subject.

### Open

- Word (`.docx`) previews: the old build rendered them in the browser; the new one
  converts on a sandbox, which FLI does not have, so the preview should say
  "unavailable" with a download button (`backend/onyx/chat/file_preview.py`). Read
  from the code, not checked on FLI. Matt's decision, 2026-12-10: fine as it is, no
  fix and no check needed.
- Wrenly still has the test mail server, test CRM records and the old `onyx` stack.
- Remove from FLI after a week or two: the two Postgres dumps in `~`,
  `env.config.bak-before-pin` and `onyx-stack_vespa_volume`.
