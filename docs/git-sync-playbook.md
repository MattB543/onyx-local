# Playbook: Batched Upstream Sync for onyx-local Fork

## Overview

This playbook documents how to sync MattB543/onyx-local with onyx-dot-app/onyx when 100+ commits have accumulated. It was developed and refined during a 438-commit sync across 9 batches (completed March 2026), a 774-commit sync (July 2026), a 522-commit sync in 4 batches (September 2026), a 216-commit sync in 4 batches (2026-09-23, ~15-50 min per batch), and a 2,065-commit sync in 12 batches (2026-11-30 to 12-01, ~30-70 min per batch, single-pass variant).

The approach: merge upstream in adaptively-sized batches (conflict-budget probing, ~25-100 commits) using a staged Opus agent pipeline per batch, with human decision-making between analysis and implementation, and an advisory Codex sanity check after each batch lands. For a large gap, use the **single-pass variant** (below): one agent per batch does analysis and implementation without a human decision point, and a Codex review gates the next batch.

## When to Use This Playbook

- Fork is 50+ commits behind upstream
- Running `git rev-list --count HEAD..upstream/main` returns a large number
- You want to preserve all custom fork features while catching up

## Pre-work

### 1. Safety snapshot

```bash
git branch pre-sync-backup   # snapshot before anything starts
git fetch upstream            # ensure we have latest
```

### 2. Assess the gap

```bash
git rev-list --count HEAD..upstream/main          # commits behind
git rev-list --count upstream/main..HEAD          # commits ahead
git diff --name-only HEAD...upstream/main | wc -l # files changed by both sides
```

### 3. Identify custom fork commits

```bash
# List commits ahead of upstream (our custom work)
git log --oneline upstream/main..HEAD
```

Categorize each commit as:

- **Genuinely custom** (CRM, KMS, deployment, etc.) — must preserve
- **Cherry-picks of upstream** — accept upstream's version (canonical source)

### 4. Refresh the custom features table

The "Custom Fork Features" table at the bottom of this playbook goes stale between syncs. Launch a cheap read-only agent to diff `upstream/main..HEAD`, compare against the table, and report additions/removals — update the table before the first batch.

### 5. Plan batch boundaries (adaptive sizing)

Don't use a fixed batch size — probe conflict density and let it set the boundary. `git merge-tree --write-tree HEAD <target>` performs an in-memory merge and reports conflicted files without touching the working tree, so probing is cheap:

```bash
MERGE_BASE=$(git merge-base HEAD upstream/main)
COMMITS=$(git rev-list --reverse ${MERGE_BASE}..upstream/main)

# Probe candidate batch endpoints at 25/50/75/100 commits out
for N in 25 50 75 100; do
  TARGET=$(echo "$COMMITS" | sed -n "${N}p")
  [ -z "$TARGET" ] && break
  CONFLICTS=$(git merge-tree --write-tree HEAD $TARGET 2>/dev/null | grep -c "CONFLICT" || true)
  echo "batch of $N commits → ~$CONFLICTS conflicts (target: $(git log --oneline -1 $TARGET))"
done
```

Pick the **largest batch that stays under a conflict budget of ~15 conflicted files**, then adjust:

- **Align boundaries with major PRs** — don't split a large refactor across batches
- **Isolate high-risk changes** — give major reworks (e.g., LLM provider refactor, component library migration) their own batch, even if the probe says the conflict count is low
- Low-conflict stretches can merge in one 100-commit batch; a hairy refactor should shrink to its own small batch

Historical reference: the 438-commit sync used fixed 50-commit batches with 4-65 conflicts per batch — the probe would have merged the quiet stretches faster and split the two worst batches.

## Per-Batch Workflow: Staged Agent Pipeline

### Computing the target commit

Re-run the conflict probe from Pre-work step 5 to pick this batch's size, then:

```bash
MERGE_BASE=$(git merge-base HEAD upstream/main)
TARGET=$(git rev-list --reverse ${MERGE_BASE}..upstream/main | sed -n "${BATCH_SIZE}p")
git log --oneline $TARGET -1  # verify
```

After each batch merges, `MERGE_BASE` advances automatically — always recompute (including the probe; conflict density changes as the merge-base moves).

---

### Stage 1: Conflict Analysis Agent (Opus, isolated worktree)

Launch an Opus agent with `isolation: "worktree"` to attempt the merge and report conflicts.

**Agent prompt should include:**

- Target commit hash
- List of known recurring conflict files with resolution patterns (see below)
- List of custom fork features to flag

**What the agent does:**

1. Runs `git merge <target> --no-edit` in the worktree
2. Lists all conflicted files (`git diff --name-only --diff-filter=U`)
3. For each conflict: shows both sides, explains the change, recommends resolution
4. Notes auto-merged files that touch custom features
5. Aborts the merge (`git merge --abort`)
6. Returns a conflict report

**Output:** Per-file recommendations (KEEP OURS / TAKE THEIRS / MANUAL BLEND).

### User Decision Point

Review the conflict report. For each file:

- Approve the recommendation, OR
- Override with different instructions
- Add notes for tricky blends

**Pro tip:** For batches with <10 conflicts and familiar patterns, skip straight to Stage 3 with the approved recommendations — Stage 2 (separate planning agent) adds overhead without value for simple merges. Stages 2+3 can be collapsed into a single implementation agent.

### Stage 2: Merge Plan Agent (Opus) — optional for simple batches

Only needed when conflicts require complex blending (e.g., structural refactors, API changes).

**What it does:**

1. Reads both versions of each conflicted file
2. Writes exact merged code for "manual blend" files
3. Checks cross-file consistency (imports, types, model fields)

### Stage 3: Implementation Agent (Opus, isolated worktree)

**Agent prompt should include:**

- Target commit hash
- Complete resolution instructions for every conflict
- Categorized file lists: manual blend files first, then "take theirs" bulk list, then modify/delete files

**What the agent does:**

0. Asserts the worktree is not behind main: `git merge-base --is-ancestor main HEAD` (2026-08 sync: a worktree branched 1 commit behind main produced a "clean" merge silently missing the newest fork commit). If it fails, `git reset --hard main` first.
1. Runs `git merge <target> --no-edit` in the worktree
2. Resolves manual blend conflicts first (reads files, applies precise edits)
3. Bulk-resolves "take theirs" files: `git checkout --theirs <file>`
4. Handles modify/delete conflicts: `git rm <file>` for accepted deletions
5. Stages everything: `git add -A`
6. Verifies no conflict markers: `grep -r "<<<<<<< " --include="*.py" --include="*.ts" --include="*.tsx" .`
7. Runs the ty gate with main's venv (the worktree has none): `<main-checkout>/.venv/Scripts/python.exe scripts/ty_baseline_gate.py`. It must pass (see "Type-check Gate (ty)").
8. Commits: `git commit --no-edit`
9. Ends its report with a **Learnings** section: new conflict files not in the recurring table, resolutions that deviated from the playbook defaults, upstream patterns worth knowing. The orchestrating session appends this to the sync notes (see below) — the agent must NOT write the notes file itself from the worktree.

### Single-pass variant (no human decision point)

Used for the 2,065-commit sync (2026-11-30). The user delegates the resolutions; the loop per batch is:

1. **Probe and cut.** Conflict density per commit was low (0.1-0.3 files per commit), so batches ran 100-320 commits with 20-40 conflicted files. The cut points were upstream's reworks, not a conflict budget: the chat runtime rewrite (30 commits, its own batch), the encryption rework (2 commits, its own batch), the shared chat/Craft timeline, and the move of Chat's message components into `lib/timeline`.
2. **One agent per batch** (worktree-isolated) does Stage 1 and Stage 3 in one pass without aborting the merge. Keep the common procedure, hard rules and report format in one instructions file that every batch's agent reads first; the per-batch prompt then holds only the parameters (expected `main` SHA, merge base, target, probed conflicts) and a numbered list of the upstream changes in range that matter for the fork. Read the range's commit subjects to write that list — the agent answers each item explicitly (PORTED / KEPT / RETIRED / NOT APPLICABLE, with file:line), which is what makes the "silent" breaks surface.
3. **Verify and fast-forward** (next section). Check before merging: `main` is an ancestor of the branch, the target is an ancestor, the count behind upstream is as expected, no conflict markers, and an empty diff for the files the sync must not touch (`.claude/settings.json`, `.codex/hooks.json`, `docs/`, the tunnel compose, `scripts/run_infra.ps1`).
4. **Codex review BEFORE the next batch starts** (Stage 4, strict brief). One review per batch, no re-check loops.
5. **Triage, notes, cleanup.** Fix what is real, skip the rest (see the triage rule in Stage 4), append the batch section to `docs/sync-notes.md`, delete the branch.

The merge commit alone was broken in most batches (fork callers of removed kwargs, stranded fork files, a fork route reading a renamed field). The agent fixes these in follow-up commits on the same branch; review and bisect at the branch head, never at the merge commit.

### Merging Worktree Back to Main

The worktree branch already contains main's history (it branched from main), so adopting it is a fast-forward — no merge conflicts to resolve:

```bash
git merge --ff-only <worktree-branch>
```

If `--ff-only` fails, main moved during the batch (e.g., a sync-notes commit landed). Either rebase the worktree branch onto main first, or — since `pre-sync-backup` exists — inspect what moved and use `git reset --hard <worktree-branch>` if main's extra commits should be discarded. Do NOT fall back to a normal merge and hand-resolve overlap conflicts; the worktree's tree is always the correct result.

**Note:** If pre-commit hooks are slow, `--no-verify` is fine on any commit made here — the code was already verified in the worktree.

### Sync notes (per-batch learnings)

Keep a rolling `docs/sync-notes.md`. After each merge-back, the orchestrating session appends one section on main:

```markdown
## Batch N — <target-commit-short-hash> (<date>)

- Conflicts: <count> (<files not already in the recurring table>)
- Deviations from playbook defaults: <what and why, or "none">
- New upstream patterns: <API/structure changes future batches will hit>
- Codex sanity check: <PASS or issues found + how fixed>
```

This is appended on main only (never from a worktree) so the notes file can't itself become a merge conflict between worktrees. After the full sync, fold any stable patterns from the notes into this playbook's "Recurring Conflict Files" and "Conflict Resolution Defaults" tables.

### Stage 4: Codex Sanity Check (advisory, runs in parallel)

After each batch lands on main, launch Codex (via the `codex-as-subagent` skill, read-only) to independently review the merge. A non-Claude model catches correlated blind spots an Opus reviewer shares with the Opus implementer.

**Run it concurrently with the next batch's Stage 1 analysis** — verifying batch N doesn't block analyzing batch N+1, so it adds ~zero wall-clock time.

**Give it:**

- The batch's merge commit (`git show <merge-commit> --stat`) plus full diffs of the files that had conflicts
- The resolution decisions made (which files were KEEP OURS / TAKE THEIRS / MANUAL BLEND)
- The "Custom Fork Features" table from this playbook

**Ask it to check:**

- Leftover conflict markers
- Custom features dropped or half-merged (e.g., a "take theirs" that deleted a CRM elif branch)
- Resolutions that look wrong given both sides' intent
- Import/type breakage in the touched files

**Output:** a structured verdict — PASS, or a list of issues each with file, problem, and suggested fix.

**Write a strict brief** (2026-11-30). An open "review this merge" prompt on a 200-commit batch returns a long list of technically true findings in features the fork does not run. The brief that worked:

- Context: pre-batch tip, merge commit and its parents, the notable upstream changes in range, each fork follow-up commit, and the merger's resolution decisions and claims.
- Lettered checks in priority order, each naming the fork feature, the files and the concrete failure to look for, plus the test files it may run.
- A definition of MUST-FIX: breakage in the fork's **normal configuration** — MIT-only (`LICENSE_ENFORCEMENT_ENABLED=false`), single tenant, no `ENABLE_CC_PAIR_ACCESS_FILTER`, no SYNC_RESTRICTED connectors, OpenSearch index, code mode off, no sandbox VM, no MCP servers, web client on v1 packets.
- An explicit "do NOT report" list: upstream features the fork does not enable, cosmetics, performance, pre-existing issues, upstream behaviour in upstream code, anything already logged as a follow-up in the sync notes.
- A cap of 6 findings and "an empty findings list is a good answer".

Batches 8-11 under this brief returned 2, 1, 0 and 0 findings (astra, high).

**Triage rule.** Codex findings are advisory. Skip a finding that is a rare edge case, intended behaviour, or technically true but of no consequence; fix a finding that breaks a fork feature in the normal configuration. Record skipped findings in the sync notes with one line on why. Do not re-run the review to get a clean PASS.

**Codex is advisory only — it never edits files.** If it flags something real, the orchestrating session (or a Stage 3-style agent) applies the fix on main, keeping one writer per batch. The next batch's analysis then recomputes from the corrected merge-base (the "always recompute MERGE_BASE" rule already handles this). Record the verdict in the sync notes.

### Cleanup after each batch

```bash
git branch -D <worktree-branch>           # delete the worktree branch
git rev-list --count HEAD..upstream/main   # verify progress
```

---

## Recurring Conflict Files

These files conflict in nearly every batch because our fork adds code in the same regions upstream modifies. The resolution pattern is stable:

| File                                                    | Our addition                    | Resolution                                                                                                                                                            |
| ------------------------------------------------------- | ------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `backend/onyx/tools/constants.py`                       | CRM + Calendar tool IDs         | **KEEP OURS + add new upstream IDs.** Our version is a superset. Just append any new upstream constants (e.g., `MEMORY_TOOL_ID`).                                     |
| `backend/onyx/db/models.py`                             | CRM enums in import block       | **MANUAL BLEND.** Keep our enums (`ThemePreference`, `UserFileStatus`, `DefaultAppMode`) + add any new upstream enums (`SharingScope`, etc.).                         |
| `backend/onyx/chat/prompt_utils.py`, `backend/onyx/prompts/tool_prompts.py` | `CRM_GUIDANCE` + calendar instruction in tool guidance | **MANUAL BLEND.** Take upstream's signatures (they changed in most batches of the 2026-11 sync); `CRM_GUIDANCE` and the calendar line follow the tools section, and the prompt token estimate must count them in the same place. Keep the `timezone` param. Run `test_fork_chat_prompt.py`. |
| `backend/onyx/server/query_and_chat/session_loading.py` | CRM tool elif blocks            | **MANUAL BLEND.** Keep our CRM/Calendar elif blocks alongside upstream's new tool blocks (e.g., PythonTool). They're separate branches — no overlap.                  |
| `backend/onyx/main.py`                                  | `ENABLE_CUSTOM_JOBS` import     | **MANUAL BLEND.** Keep our import + add any new upstream imports (`CACHE_BACKEND`, `DISABLE_VECTOR_DB`, etc.).                                                        |
| `web/src/lib/navigation/hooks.ts` (was `lib/position/hooks.ts`, before that `hooks/useAppFocus.ts`) | `"crm"` app position | **MANUAL BLEND.** Keep `"crm"` in the parameterless position arm, the href case -> `/app/crm`, `isCrm()`, and the `/app/crm` pathname branch. `AppSidebar.tsx` CRM tab calls `isCrm()`. |
| `web/src/app/app/services/lib.tsx`                      | `timezone` in chat payload      | **MANUAL BLEND.** Keep both `timezone` (ours) and `additional_context` (theirs) in the payload. Import conflict: take theirs.                                         |
| `web/src/lib/auth/svcSS.ts`                             | Never-throw auth-metadata fallback | **MANUAL BLEND.** Blended in 5 of 9 batches of the 2026-07 sync. Keep our `buildFallbackAuthTypeMetadata` + try/catch `getAuthTypeMetadataSS`; add any new upstream `AuthTypeMetadata` fields to BOTH the fallback and the success path (required fields break tsc silently otherwise). |
| `backend/onyx/chat/files.py` (was `chat_utils.py`)      | Raw chat-upload token counting  | **MANUAL BLEND.** Fork-only `chat_file_utils.py` provides the token helpers; `files.py` keeps `add_raw_upload_token_counts` / `estimate_tokens`. Upstream refactors of chat file loading tend to delete the call sites — without them raw uploads silently get token_count=0. The raw upload route (`server/query_and_chat/chat_files.py`) reads upstream's file-validation result object; when upstream renames a field there only ty notices. |
| `web/next.config.js`                                    | `allowedDevOrigins` (ngrok host) + `"mime"` in `transpilePackages` | **MANUAL BLEND.** Take upstream's file, then re-add both fork entries (commit 4b17ea2b05). Looks cosmetic in the probe but is not. |
| `backend/onyx/llm/multi_llm.py`                        | Claude `max_tokens` + capacity backoff | **MANUAL BLEND.** Fork delta is `_default_claude_max_tokens`/`auto_max_tokens` (fills in ONLY when the caller passes `max_tokens=None` — never cap caller-set values; upstream's chat loop passes its own context-aware allowance since #14605), the `BadRequestError` -> `_run_attempts(None)` degrade retry (auto value only), and the `_is_quota_exhaustion`/`LLM_SERVICE_UNAVAILABLE_*` ladder. Upstream's reasoning-none learning loop nests inside `_run_attempts` (`nonlocal reasoning_effort`). Upstream's `request_params` recording must reflect the actual `max_tokens_arg`. Check whether upstream has upstreamed a fork helper before blending (the `_anthropic_*` helpers moved to `model_capabilities.py` in 2026-09). |
| `backend/onyx/file_store/utils.py`                      | Per-chat file scoping in `verify_user_files` | **MANUAL BLEND.** Upstream hardens file-reference validation here (#14824, 2026-09). Take every upstream check (unparseable `user_file_id` rejected; existing user file must be owned AND match the descriptor id) and keep the fork's raw-chat-upload / project fallback for descriptors without a `user_file_id`. Security-sensitive — get a Codex review. |
| `backend/onyx/tools/tool_implementations/web_search/clients/google_pse_client.py` | Web search result image extraction | **MANUAL BLEND.** Keep fork image extraction on the same (encoded, timeout-bounded) response upstream fetches. |
| `web/src/lib/connectors/credentials.ts`                 | `google_calendar` credential type + template | **MANUAL BLEND.** Looks b4a033ab62-only in `--no-merges` history but carries fork Calendar code from merge commits. Add the fork entries to upstream's `CredentialTemplateMap`. |
| `web/src/hooks/useChatController.ts`, `web/src/views/AppPage.tsx` | Chat fork ("Branch from here"), raw chat uploads, incognito drop handling | **MANUAL BLEND.** Keep `onBranchFromMessage` (incl. `toolConfigurationRef.current.handOffTo(newSessionId)` so branches inherit per-chat filters/tool states), pending prefill, `initialMessageKey`, raw uploads + index-for-later, incognito `beginUpload`+`setCurrentMessageFiles`. |
| `web/src/app/app/services/streamingModels.ts`, `web/src/lib/timeline/chat/hooks/packetProcessor.ts` | CRM/Calendar packet types (enumerated in several frontend files + `session_loading.py`) | **MANUAL BLEND.** Usually import-block only; keep every fork packet type/branch. |
| `backend/onyx/chat/renderer.py`, `backend/onyx/server/query_and_chat/acp_stream.py`, `backend/onyx/server/query_and_chat/streaming_models.py` | Fork tool packets built from the tool's result text (`PAYLOAD_TOOL_PACKETS`, `_FORK_PAYLOAD_DELTAS`, fork starts) | **MANUAL BLEND.** Since the 2026-11 chat runtime, tools return a `ToolResult` and emit no packets. Keep one start, one tool-specific delta and one section end per fork call, live and on replay, and the fork names in the generic-delta exclusion. Run `test_crm_tool_packets.py`, `test_calendar_tool_packets.py`, `test_fork_tools_acp_stream.py`. |
| `backend/onyx/tools/tool_constructor.py`, `built_in_tools.py`, `tools/ordering.py`, `chat/citation_utils.py`, `tool_implementations/sandbox/spill.py` | The seven fork tools: construction, registry, `ToolRank.CRM` / `CALENDAR`, `crm_search` in `CITEABLE_TOOLS_NAMES`, spill exemption | **MANUAL BLEND / TAKE THEIRS + port.** `tool_constructor.py` was rewritten upstream more than once in the 2026-11 sync — take theirs and re-add the seven branches. Upstream keeps adding per-tool contract members (abstract methods, `rank`, approval scope); `test_fork_tools_construction.py`, `test_fork_tools_order.py`, `test_fork_tools_large_results.py` and `test_built_in_tools_registry.py` are the gate. Dump the seven tool schemas before and after and compare. |
| `backend/onyx/chat/agent.py`, `chat/restoration.py`, `chat/execution.py`, `chat/process_message.py` | `timezone` through the turn (and into a resumed turn), `_check_regenerate_flag`, answer-persistence fallback, capacity error text | **MANUAL BLEND.** Upstream's signatures + the fork kwargs. `restoration.py` is the only carrier of `timezone` into a turn resumed after an approval or a question. |
| `backend/onyx/db/chat.py`, `backend/onyx/server/query_and_chat/chat_backend.py` | `fork_chat_session` + `_copy_fork_artifacts`, chat delete keeping a promoted raw upload, fork route | **MANUAL BLEND.** After every batch ask: which table or column does an ordinary chat populate now that a branch does not copy? (2026-11: tool-call runtime ids, `tool_options`, question requests, published files, artifact versions and their new columns.) A branch needs its own blobs, never a shared one. |
| `backend/onyx/access/access.py`                         | Raw chat-upload owner check, CRM profile-picture check | **MANUAL BLEND.** Take upstream's file-access rules; keep the two fork checks. Security-sensitive. |
| `backend/onyx/connectors/imap/connector.py`, `imap/models.py` | Retries, socket timeout, 7-day retention, quoting, owner split, body parsing | **MANUAL BLEND.** Upstream reworked the poll window (exact INTERNALDATE) and per-message failures in 2026-11; retention clamps the start before upstream's filter. |
| `backend/onyx/utils/encryption.py`, `backend/ee/onyx/utils/encryption.py`, `backend/onyx/main.py`, celery `app_base.py` | KMS (`ONYXENC2`) | **MANUAL BLEND.** See the KMS row in the defaults table. |
| `backend/lint/*_baseline.txt`, `backend/lint/check_migration_design.py`, `backend/tests/unit/onyx/server/route_contract_{manifest,baseline}.json` | Fork entries in upstream's lint baselines, `_FORK_MARKERS`, fork routes in the route manifest | **Regenerate, then re-add the fork entries.** Regenerate the manifest with `ONYX_UPDATE_ROUTE_MANIFEST=1`. Fork GET handlers that write (OAuth callbacks, get-or-create CRM settings, key read-repair) are baselined with a reason. |
| `web/src/lib/timeline/acp.ts`, `chat/events.ts`, `chat/transformers.ts`, `chat/packetHelpers.ts`, `chat/renderers/crm/**` | Fork tool steps in the shared chat/Craft timeline (`isPayloadToolErrorPacket`, crm/calendar entries, `CrmToolRenderer`) | **MANUAL BLEND / TAKE THEIRS + port.** Keep the fork entries on upstream's lists. `forkToolsTimeline.test.tsx` goes through `AgentMessage` and is the gate: named step, loading body, own result body, failed state. |
| `web/src/lib/timeline/chat/message/**` (`HumanMessage`, `MultiModelResponseView`, `multiModel.ts`, `messageComponents/{AgentMessage,MessageToolbar,toolDisplayHelpers}.tsx`, `renderers/MessageTextRenderer.tsx`), `web/src/hooks/useTypewriter.ts` | `onBranch` for assistant and user messages; typewriter `flush` on stop | **TAKE THEIRS + port.** Upstream rewrites these every sync; the fork delta is small. |
| `web/src/sections/chat/ChatUI.tsx`, `web/src/sections/input/AppInputBar.tsx`, `web/src/sections/cards/FileCard.tsx`, `web/src/lib/projects/providers.tsx`, `web/src/app/app/stores/useChatSessionStore.ts`, `web/src/hooks/useChatSessionController.ts` | Branch-origin row, single-model error pager (`isSingleModelError`), branch prefill, raw uploads (`getTempIdMap`, `buildFileKey`), index-for-later | **MANUAL BLEND / TAKE THEIRS + port.** Check after the merge that `buildFileKey` still exists — an auto-merge deleted it once. |
| `web/src/i18n/messages/*.json` (9 locales) + connector catalog `SOURCE_DESCRIPTION_KEYS` | `googleCalendar` source description (after `gmail`) + chat-fork `branch.*` keys | **KEEP OURS + take upstream keys.** Every fork `ValidSources` member needs a catalog description key or tsc fails; `keyParity` needs the key in all 9 files (catalogs are CRLF in this checkout). |

| `backend/onyx/auth/users.py`                            | `current_admin_user` / `current_curator_or_admin_user` | **KEEP OURS.** Since 2026-09 these are `require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)` / `require_permission(Permission.MANAGE_CONNECTORS)` aliases (NOT role checks: `User.role` is a nullable tombstone upstream). ~40 fork call sites (CRM, custom jobs) + test `dependency_overrides` depend on the names. Follow-up to retire: migrate call sites to `require_permission` directly. |
| `backend/onyx/server/documents/connector.py`            | Google Calendar SA-credential + callback routes | **MANUAL BLEND.** Take upstream's import block; fork routes use `require_permission(Permission.MANAGE_CONNECTORS)` (parity with gmail/gdrive) and `current_user`. Any dependency not accepted by `auth_check.check_router_auth` fails api_server startup. |
| `backend/onyx/background/celery/apps/{heavy,primary}.py` | `tasks.custom_jobs` registration | **MANUAL BLEND.** Keep the fork include alongside upstream's new task modules. |
| `web/.oxlintrc.json`, `pyproject.toml` `per-file-ignores` | i18n `no-raw-jsx-text` fork override; C901 fork entries | **KEEP OURS + take upstream additions.** Fork strings are exempt from i18n (5-locale `keyParity.ts` makes catalog keys impractical); extend the override when upstream widens the ratchet globs. |

## Conflict Resolution Defaults

These guide the analysis agent's recommendations:

| Category                       | Default                                 | Notes                                                                |
| ------------------------------ | --------------------------------------- | -------------------------------------------------------------------- |
| CRM module (models, tools, UI) | Keep ours, integrate alongside upstream | Our code sits in separate elif/list branches                         |
| KMS encryption                 | Blend (no longer "keep ours entirely")  | Since upstream's encryption rework (2026-11): the MIT module `backend/onyx/utils/encryption.py` is the fork's (KMS, `ONYXENC2`) plus upstream's public API; the EE module is upstream's plus a fork hand-off to KMS; scripts bypass the versioned dispatch. Give an encryption change its own batch and a Codex review |
| Custom jobs framework          | Keep ours                               | `ENABLE_CUSTOM_JOBS` in main.py, task registration in celery workers |
| Google Calendar connector      | Keep ours                               | Cookie constants, callback route, tool construction                  |
| Deployment configs             | Keep ours                               | Tunnel, bootstrap, EC2 — separate files from upstream                |
| Frontend components (non-CRM)  | Take theirs                             | Upstream does major UI refactoring regularly                         |
| DB models/migrations           | Keep both sides                         | Merge Alembic heads afterward                                        |
| Cherry-picked commits          | Accept upstream's version               | They're the canonical source                                         |

## Post-Sync Fixes (expect these every time)

After all batches merge, there will be integration drift to fix:

### 1. Frontend type drift in custom pages

Our CRM/Calendar pages reference component APIs that upstream changed. Common fixes:

- **Import paths:** `assistants` → `agents`, `refresh-components/` → `sections/`, `@opal/components` migration
- **Component props:** `Button disabled={x}` → `<Disabled disabled={x}><Button>`, `width="xl"` → `width="lg"`, removed props like `titleIconInline`
- **Type changes:** upstream dropped `MinimalUserSnapshot.full_name` — our fork deliberately RE-ADDS it (`backend/onyx/server/models.py`, `full_name=u.personal_name` in `users.py`); keep ours. Other enum members dropped/renamed: follow upstream
- **Missing enum members:** `ValidSources.GoogleCalendar` may get lost — re-add it along with `GoogleCalendarConfig` and source map entry

**Fix process:** Run `npx tsc --noEmit`, categorize errors as ours vs upstream, fix only ours.

### 2. Backend import breakage

Upstream refactors can break import chains through our custom code. Watch for:

- Functions renamed or removed during refactors (e.g., `cleanup_legacy_kv_store_redis_cache` dropped during CacheBackend refactor)
- New abstraction layers replacing direct calls (e.g., `CacheBackend` replacing raw Redis)

**Fix process:** Run the custom feature test suite, trace any `ImportError` through the chain, re-add or adapt the missing symbols.

### 3. Alembic dual heads

If upstream added migrations and we have our own, there will be multiple Alembic heads. This is a deploy blocker.

```bash
cd backend && python -m alembic heads           # check for multiple heads
python -m alembic merge heads -m "merge_upstream_sync_heads"  # create merge migration
python -m alembic heads                          # verify single head
```

### 4. Test mock drift

Upstream may change method signatures (e.g., adding `.unique()` to query results) that break our test mocks. Fix by updating mocks to match new signatures.

### 5. Formatting/linting

Run prettier on modified custom files, ruff on modified Python files. These are cosmetic but should be clean before pushing.

### 6. Tunnel compose drift (prod boxes)

FLF and FLI run `deployment/docker_compose/docker-compose.prod-tunnel.yml`, a fork-only file that upstream does not have, so **a sync never updates it**. When upstream changes a third-party image (MinIO, Postgres, Redis, OpenSearch, nginx, code-interpreter) or its settings in `docker-compose.prod.yml`, copy the change into the tunnel file by hand. For OpenSearch that includes the heap (`OPENSEARCH_JAVA_OPTS`), the ulimits and the environment of the `opensearch` service.

```bash
# Image lines that differ between upstream's prod compose and our tunnel compose
norm() { grep -E '^\s+image:' "$1" | sed -E 's#\$\{BASE_IMAGE_REGISTRY:-docker.io\}/##; s#image: library/#image: #' | sort -u; }
diff <(norm deployment/docker_compose/docker-compose.prod.yml) <(norm deployment/docker_compose/docker-compose.prod-tunnel.yml)
git log <merge-base>..upstream/main --format='%h %s' -- deployment/docker_compose/docker-compose.prod.yml
```

Known, intended differences (as of 2026-12-08): the diff shows only `certbot/certbot` (Cloudflare terminates TLS) and `chrislusf/seaweedfs` (the `object-store` service, not adopted), both on upstream's side. The Onyx app image lines are the same text; the boxes pull `ghcr.io/mattb543/*` through `ONYX_*_IMAGE` in `env.config`. Every other difference needs a decision.

Tunnel-compose open items from the 2026-11-30 sync (owner decisions, not applied by the sync):

- [x] Upstream **removed Vespa**; the application code talks to OpenSearch only. Done 2026-12-08: the tunnel file starts `opensearch` (upstream's image, heap, ulimits and `opensearch-data` volume) in place of the Vespa `index` service, and sets `OPENSEARCH_HOST` and `OPENSEARCH_ADMIN_PASSWORD` on `api_server` and `background`. The box-side steps are in `docs/deployment-to-prod.md`, "Upgrading a tunnel box past the Vespa removal".
- [x] `scripts/run_infra.ps1` started an `index` service that upstream's compose no longer has. Done 2026-12-08: it starts `opensearch`.
- [x] nginx 1.25.5-alpine → 1.30.7-alpine. Done 2026-12-08.
- [x] `code-interpreter` pinned to upstream's version tag (`CODE_INTERPRETER_IMAGE_TAG` still overrides it). Done 2026-12-08. Bump the tag when upstream does.
- [ ] Upstream added `mcp_server` (on by default), an optional `webhook_server` profile and an optional SeaweedFS `object-store` (MinIO stays the default). Still not in the tunnel file.
- [x] FLI was upgraded on 2026-12-10, with its index copied from Vespa to OpenSearch first (10,932 chunks, no re-indexing). Record: `docs/sync-notes.md`, "FLI upgraded past the Vespa removal". Any other box still on a Vespa build needs the same two stages; a box that skips the copy starts with an empty index.

Fork-only settings in the tunnel file that a copy from upstream must keep: `DISABLE_TELEMETRY=${DISABLE_TELEMETRY:-true}` on `api_server` and `background` (fleet telemetry is off unless `env.config` turns it on), the `minioadmin` fallbacks, and the `127.0.0.1` nginx bind.

Why: on 2026-09-25 the FLI deploy went down because the tunnel file still pulled MinIO from `quay.io`, which MinIO had made private. Upstream had already switched to its own mirror, `onyxdotapp/minio` (#15086, 9/24). FLF kept working only because it had the image cached from 9/23. A box without a cached image (Wrenly, a fresh install) fails with `unauthorized` on `docker compose up`, after the restart's `down` has removed the old containers.

## Type-check Gate (ty)

Upstream runs `ty` only on pull requests and merge queues. The fork pushes straight to `main`, so `scripts/ty_baseline_gate.py` fails on any **new** ty diagnostic in `backend/`. The known diagnostics are in two committed baselines, `scripts/ty_baseline/production.txt` and `scripts/ty_baseline/tests.txt`. Each line is `path<TAB>description`, with no line numbers, so edits do not churn the baseline.

- **Run it after every batch** and before pushing: `.venv/Scripts/python.exe scripts/ty_baseline_gate.py` (Linux: `.venv/bin/python`). It takes about 30 s. Exit 0 = pass, 1 = new diagnostics (listed with `file:line`), 2 = tool failure (for example, ty is not the version that `pyproject.toml` pins).
- **New diagnostic:** fix the code, or add `# ty: ignore[<rule>]` for a false positive. Upstream code is ty-clean in upstream CI, so after a sync a new diagnostic usually comes from a fork blend or from fork code that uses a changed upstream API.
- **Update the baselines only on purpose:** run `python scripts/ty_baseline_gate.py --update`, review `git diff scripts/ty_baseline/`, and commit the baseline with the change. Also run `--update` when the gate reports that baseline diagnostics are gone, and in the same commit as a ty version bump.
- **Pre-push hook:** install it once per clone with `sh scripts/install-git-hooks.sh`. It runs the gate only when the push changes `backend/`, `pyproject.toml`, `uv.lock`, or the gate files. It exports each pushed commit with `git archive` to a temporary directory and checks it there with that commit's own gate and baselines, so uncommitted edits do not affect the result (about 3 s of export plus the ty run per pushed branch). `TY_GATE_PYTHON` overrides the interpreter.
- **CI:** `.github/workflows/fork-ty-gate.yml` (fork-only) runs the same gate on each push to `main`, with upstream's ty environment on a GitHub-hosted arm64 runner. If CI reports diagnostics that the local run does not, the CI packages differ from the local venv. The log prints the lines in baseline format, and the `ty-current-diagnostics` artifact holds the full current files.

## Verification Checklist (before pushing)

Keep this as a runnable script (`scripts/sync-verify.sh`) so agents and the Codex checker can execute it mechanically — per batch for the cheap checks (tsc, custom-feature pytest), and in full before pushing.

Known baseline (as of 2026-07-29, ruff-clean tree):

- `ruff check backend/` must run from the **repo root** — the per-file-ignores in `pyproject.toml` are rooted there and silently stop matching if run from inside `backend/`. The script does this correctly.
- Fork code is ruff-clean; a nonzero ruff result after a sync means the merge introduced it. Exception class: `alembic merge heads` emits unused `op`/`sa` imports and the `black` post-write hook is broken in the venv — run `ruff check --fix` + `ruff format` on each new merge migration.
- On the Windows dev box, ~30 unit tests fail for environmental reasons (symlinks/POSIX file modes, signals, Docker, mimetypes registry, cp1252 default encoding) — in `test_simple_job_terminate.py`, `test_save_chat.py` (csv/TABULAR), `test_confluence_checkpointing.py`, `sandbox_proxy/`, `server/features/craft/sandbox/` (sandbox_daemon, safe_extract, docker_manager_config), `utils/test_process_isolation.py`, `skills/test_pptx_skill_docs.py`. As of 2026-09-23 the set is **67** (10,954 pass, ~26 min): add `server/features/craft/` (`test_outputs_manifest`, `test_nextjs_dev`, `session/test_webapp_info`), `connectors/zoom/` (18 — Windows `OSError [Errno 22]` in `cross_connector_utils/miscellaneous_utils.py`), `connectors/test_connector_download_limits.py` (2 — POSIX `0o600` modes), `connectors/gitbook/test_gitbook_parsing.py` (fixture read as cp1252). Failures **outside** that set are real regressions. (`ee/server/log_export/test_log_collection.py` is excluded by the script — `os.geteuid` at collection time aborts the whole run on Windows.)
- As of 2026-12-01 (21,666 unit tests collected) the Windows set is about 450: code-mode sandbox tests that need a `monty` binary (~180), `os.uname` (~95), Craft sandbox (~85), plus pptx, zoom, `SIGALRM`, `time.tzset`. Run the suite in shards; a new upstream test whose basename equals a fork test's stops the whole collection unless the fork test directory is a package (`__init__.py`).
- `backend/tests/unit/onyx/server/test_route_contract.py` pins every route's permission gate in `route_contract_manifest.json`. After a sync, regenerate it with `ONYX_UPDATE_ROUTE_MANIFEST=1` (the fixture pins `ENABLE_CUSTOM_JOBS` on, so fork routes are in it) and review the diff.
- Web formatting is `oxfmt` (upstream dropped prettier 2026-07); the check only works on LF checkouts, so the script skips it on Windows — CI is the real gate.
- `web/` has only `bun.lock` (no package-lock.json) — `npm ci` fails; install with `bun install --frozen-lockfile`.
- Always run jest with `--maxWorkers=3` (default worker count manufactures ~7 spurious timeout failures) and never concurrently with pytest.
- Local `oxlint` needs `NODE_OPTIONS=--experimental-strip-types` (its `.ts` plugins); `ods check-getattr` (Linux binary) cannot run locally — annotate fork `getattr` calls with `# ods: ignore[getattr]` by convention.
- `ruff format --check backend/` is not a gate (72 pre-existing repo-wide diffs); `ruff check` is. `alembic merge heads` leaves unused imports (broken `black` hook) — `ruff check --fix` + `ruff format` the new file.
- Worktree tsc: `@opal/*` resolves from source via tsconfig `paths`; build `web/node_modules` as a real dir of per-entry junctions to main's, COPY (not junction) newly added packages. Never `bun install` against the junction.
- After any `refactor(opal): ...scale...` commit, diff every `gap=`/`padding=`/`rounding=` line in fork files against upstream's copy — silent visual regressions produce no conflict, tsc, or lint signal.
- After a batch, run `ruff check backend/` BEFORE tests: upstream widening `select` (B, PERF, C901 in 2026-09) lands violations only in fork-only code.
- Cosmetic-conflict signal: `git log --no-merges <merge-base>..main -- <file>` resolving to only `b4a033ab62` (Feb-2026 eslint/memo rewrites) or the cherry-picks `9947837f9f`/`bc324a8070` means TAKE THEIRS — but ALWAYS also read `git diff <merge-base> main -- <file>`: fork code that arrived via earlier merge commits is invisible to `--no-merges` (2026-09-23: `credentials.ts` carried the Calendar template). Consider reverting b4a033ab62's cosmetic hunks to stop the recurring noise (~70% of the 2026-09-23 conflicts were b4a033ab62-only).
- Agent-tool worktrees are created at **origin/main**, not local main — step 0 of Stage 3 (`merge-base --is-ancestor main HEAD`, else `git reset --hard main`) fired in every batch of the 2026-09-23 sync.
- Per batch, run only the fork suites + the specific test files for blended areas (target ~15-20 min/batch). Broad directory sweeps (`tests/unit/onyx/connectors`, `server`, `redis`…) sit idle for minutes on Windows socket timeouts and look hung; the full unit suite (~22 min) runs once at the end with `-o faulthandler_timeout=300`.
- Set `LITELLM_LOCAL_MODEL_COST_MAP=True` for pytest: litellm's live price list drops legacy models and flips fork/upstream tests.
- Removed-kwarg class: upstream deletes "dead" parameters that only fork callers still pass (2026-09-23: `bypass_acl` → email→CRM TypeError on every run), and mocked fork tests hide it. After each batch, grep fork code for params removed in the range.
- tsc on main between `bun install`s: web pins a TS 7 nightly; until main is re-installed, run `node node_modules/typescript-7/bin/tsc -p tsconfig.json --noEmit`. Delete `.next/dev/types` + `.next/types` first — stale typed-route files produce false `RouteImpl`/`Cannot find module .../page.js` errors after upstream moves routes.

```
[ ] git rev-list --count HEAD..upstream/main  → 0
[ ] npx tsc --noEmit                          → 0 errors (or only upstream errors)
[ ] npx next build                            → compiles (Windows NTFS colon issue is OS-level, not code)
[ ] python -m pytest backend/tests/unit/ -v   → all pass
[ ] python -m ruff check backend/             → clean (or only pre-existing upstream issues)
[ ] python scripts/ty_baseline_gate.py        → PASS (no new ty diagnostics)
[ ] npx prettier --check "src/**"             → clean on custom files
[ ] python -m alembic heads                   → single head
[ ] Tunnel compose image diff (Post-Sync Fix 6) → only the known differences (certbot, seaweedfs); every tunnel image pulls anonymously
[ ] git diff origin/main..HEAD | grep -iE "AKIA|aws_secret|password=" → no real secrets
[ ] Custom features functional: CRM, KMS, Calendar, custom jobs, deployment
[ ] Fork pages looked at in a browser on the staging build (see "Rollout after the sync")
```

## Rollout after the sync (staging, rehearsal, prod)

A merged and green `main` is not yet a deployed sync. The 2026-11-30 sync went out this way, and each step caught something the merge checks did not.

1. **Pin the prod boxes before pushing `main`.** A push to `main` moves `:latest`, and `onyx.service` pulls on every start. A box that still names `:latest` in `env.config` would take the new backend on its next restart, on top of its old compose file. Set `IMAGE_TAG` and the three `ONYX_*_IMAGE` values to the `sha-<commit>` tag the box already runs, and confirm the image IDs match the running containers. FLI has named a `sha-` tag since 2026-12-10, so for FLI this step is a check, not a change.
2. **Build on `staging` first.** `git push origin main:staging` builds `staging` and `staging-sha-<commit>` images without touching `:latest`.
3. **Rehearse on the Wrenly test box.** It is set up like FLI (same paths, project name, `onyx.service`, SSM, KMS, no tunnel) and follows `:staging`. Run the upgrade there with the commands the prod box will get, and write those commands into `docs/deployment-to-prod.md` as you go. The rehearsal is where the two-stage Vespa procedure and the nginx 502 came from.
4. **Test in a browser on the staging build, and look at the fork's pages.** Sign-in, old chats, internal search with citations, a file uploaded to a project (attached through the project, not the message), CRM pages and CRM through chat, email-to-CRM, admin pages. A function check is not enough: the CRM tab selector passed every function check and was dark text on a dark fill, which only a person looking at it noticed.
5. **Push `main`, wait for the images, deploy with the box's own procedure**, and repeat the checks there. Commands on FLI are run by hand over SSM as `ec2-user`.
6. **Ask what users will notice.** A subagent that reads the range and separates what a community-edition box without a sandbox shows from what is gated gave a usable summary in about six minutes, and found a changed feature (Word previews now need a sandbox) that no test covers. The 2026-12-10 summary is in `docs/sync-notes.md`.

What went wrong on the way, so the next rollout checks for it:

- A procedure step that was never run in that order (`git pull` over an untracked copy of a tracked file) failed on the first real use. Run the written commands, in order, on the test box.
- A count check built on Postgres bookkeeping did not match the index, because FAILED user files keep a `chunk_count`. Compare per document before deciding a copy lost data.
- A new SSM parameter was created with the account's default key, not the prefix's key. `bootstrap-env.sh` reads every parameter in one call before each start, so check that the box can read all of them straight after adding one.

## Lessons Learned

### What worked well

- **Conflict-budget batch sizing** — probe with `git merge-tree` and take the largest batch under ~15 conflicted files. (The original sync used fixed 50-commit batches, which ranged 4-65 conflicts; adaptive sizing smooths that out.)
- **Isolated worktrees** for implementation agents — safe to attempt merges without affecting main
- **Collapsing stages 2+3** for simple batches saved significant time
- **Consistent conflict resolution patterns** — the same ~8 files conflict every batch with the same resolution, making later batches faster
- **`--no-verify` on merge commits** — pre-commit hooks can hang on large merges; verification was done in the worktree

### What to watch out for

- **Merge-back should be a fast-forward** — if `--ff-only` fails, main moved during the batch; figure out what moved rather than hand-resolving overlap conflicts. The worktree's tree is always the correct result.
- **`.claude/worktrees/` directories** get accidentally staged by `git add -A` — ensure `.gitignore` covers them
- **Modify/delete conflicts recur** for files upstream deleted — accept deletion and `git rm` each time until they stop appearing
- **Codex review per non-trivial batch pays off** — 2026-09-23: it caught a merge-introduced behavior change (caller-set Claude max_tokens cap), a security regression in a fork feature (branched chats dropping per-chat search filters), and the anonymous-persona break in email→CRM; none had a conflict marker or test failure.
- **Upstream file moves confuse git** — files moved from `refresh-components/` to `sections/` or `assistants/` to `agents/` cause rename-tracking conflicts. Take theirs.
- **EE endpoint hardening** — after sync, `fetchEnterpriseSettingsSS` and `fetchCustomAnalyticsScriptSS` may need `response.ok` guards and 404 tolerance for non-enterprise deployments
- **`LICENSE_ENFORCEMENT_ENABLED=false`** should be set in dev scripts to match backend behavior

### Silent breaks seen in the 2026-11-30 sync (no conflict marker)

Each of these produced a clean merge and, in most cases, green fork tests. Put the matching check in the batch brief.

- **Removed or renamed kwargs and fields that only fork code uses.** `run_chat_turn` changed its kwargs twice in two batches (`ask_for_approval` → `approval_mode`); the headless email→CRM caller raised `TypeError` on every run. A renamed model field (`acceptable_file_to_token_count`) broke every raw chat upload; only ty caught it, because the fork test used a `SimpleNamespace`. Prefer tests that construct the real object or call the real signature.
- **New abstract members on a base class.** A new abstract `Tool` member makes every fork tool fail at instantiation, not import. Keep a construction test that builds all seven fork tools through `construct_tools`.
- **A class attribute upstream only annotates on the base** (`Tool.rank`, read when tools are sorted) raised `AttributeError` in every chat with a fork tool — no conflict, ruff or ty signal. After a batch that touches the tool contract, list everything upstream reads off a tool and check all seven fork tools.
- **A constant moves files and the conflict shows only at the deletion** (`CITEABLE_TOOLS_NAMES` → `chat/citation_utils.py`); the fork entry is lost at the destination unless re-added.
- **Both sides add the same field with different meanings** (`Message.timeSent`): it merges cleanly and changes behaviour (live multi-model turns were split).
- **Upstream moves or deletes a whole tree.** Git follows the move for files the fork modified and leaves fork-only files stranded in the old path (the CRM renderer, twice). tsc is the only signal. After such a batch, list what is left in the old directory, and update the oxlint override globs, jest paths and the feature table below.
- **An auto-merge deletes a helper the fork still calls** (`buildFileKey`). Grep fork callers of every symbol upstream removed in the range.
- **Architecture changes that move where a fork feature plugs in.** Tools stopped emitting packets (the renderer builds them from the result text, so each fork tool needs a renderer branch and a start in `acp_stream.py`); result spilling cut large tool results the fork's cards are built from (fork tools are exempt in `spill.py`); runtime ids must be remapped when a chat's rows are copied into a branch.
- **A new upstream default hides a fork state.** Timeline steps start folded, so a failed fork tool call looked finished until an error payload was mapped to the failed state.
- **A renamed upstream local makes a fork condition always true** (`is_claude_model`). Read the auto-merged result of every file both sides changed, not only the conflicted ones.
- **Upstream lint checks with baselines.** New backend lint checks (`backend/lint/*_baseline.txt`, per-file ignores in `pyproject.toml`) land violations only in fork code; baseline the fork files instead of migrating them mid-sync. Checks that exempt old code by ancestry of an upstream marker revision need a fork marker (`_FORK_MARKERS` in `backend/lint/check_migration_design.py`).
- **Fork style overrides on a component upstream redesigned.** The CRM nav cleared the tab's own background and set a dark label. Upstream moved the pill's fill to a separate sliding surface (`.opal-tabs-surface`), so the active CRM tab became dark text on a dark fill (fixed in `37e3df13c9`). After a sync that touches an Opal component, grep fork files for selectors that reach into it (`[&_.opal-`, `[&_[role=`) and look at each page.
- **Upstream replaces a browser-side feature with one that needs a sandbox.** Word (`.docx`) previews were rendered in the browser; they now go through a sandbox PDF conversion, which a box without a sandbox answers with "preview unavailable" (`backend/onyx/chat/file_preview.py`). Found by reading the range for user-facing changes, not by any test. Accepted as it is on 2026-12-10; the point for the next sync is to look for this kind of change.
- **POSIX-only upstream code at import time** (`os.register_at_fork`) stops whole import chains on the Windows dev box; guard it.
- **Upstream agent hooks.** Upstream's `.claude/settings.json` / `.codex/hooks.json` were held back. The repo's SessionStart hook appends a PATH block to the session env file on every context compaction; after the third copy the Bash tool printed only a here-document warning and ran nothing. If that happens, run everything through PowerShell (and Git Bash explicitly for shell scripts), and confirm each state change with a second command — a "silent" failed merge-back looks like success.
- **`git worktree remove` fails with "Filename too long"** on Windows for most agent worktrees. The branch deletes fine; remove the leftover folders under `.claude/worktrees/` by hand (or with long-path support enabled) after the sync.

### Timing

2026-11-30 (2,065 commits, 12 batches, one long session over two days, single-pass variant): merges took ~30-45 min for ordinary batches of 100-320 commits and ~60-70 min for the three rework batches (chat runtime, error/branch handling in the new chat UI, files + scrolling). Each batch then waited for its Codex review before the next one started.

2026-09-23 (216 commits, 4 batches, one session): batch 1 ~50 min (full unit suite run per batch — don't), batch 2 ~36 min (broad test sweep sat on socket timeouts), batches 3-4 ~16 / ~22 min under the narrow per-batch test rule. Codex reviews (astra medium, ~10-15 min each) ran concurrently with the next batch.

The full 438-commit sync took ~3 sessions across 2 days:

- Batches 1-6: first session (analysis + implementation per batch, ~45 min each)
- Batches 7-9: second session (~30 min each, patterns were established)
- Post-sync fixes: ~2 hours (type drift, test failures, alembic, formatting)

## Custom Fork Features (must preserve in every sync)

Refresh this table before each sync (Pre-work step 4) — diff `upstream/main..HEAD` and reconcile against it.

| Feature            | Key files                                                                                                                               | How to verify                                                                                                                                                     |
| ------------------ | --------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| CRM module         | `backend/onyx/db/crm.py`, `backend/onyx/tools/tool_implementations/crm/`, `backend/onyx/server/features/crm/`, `web/src/views/crm/`, `web/src/views/Crm*.tsx`, `web/src/app/app/crm/`, `web/src/lib/hooks/useCrm*.ts`, `web/src/lib/timeline/chat/renderers/crm/CrmToolRenderer.tsx` | `pytest backend/tests/unit/onyx/db/test_crm_queries.py backend/tests/unit/tools/test_crm_tool_packets.py backend/tests/unit/tools/test_crm_list_tool.py backend/tests/unit/onyx/server/features/test_crm_api.py` |
| CRM + Calendar tool cards in chat (shared timeline) | Backend: `backend/onyx/chat/renderer.py` (fork packets from the tool result), `backend/onyx/server/query_and_chat/acp_stream.py`, `streaming_models.py`, `backend/onyx/tools/ordering.py` (`ToolRank.CRM` / `CALENDAR`), `backend/onyx/chat/citation_utils.py` (`crm_search` citeable), `backend/onyx/tools/tool_implementations/sandbox/spill.py` (seven tools exempt from result spilling). Web: `web/src/lib/timeline/chat/renderers/crm/`, `web/src/lib/timeline/chat/{packetHelpers,transformers,events}.ts`, `web/src/lib/timeline/acp.ts`, `web/src/lib/timeline/chat/hooks/packetProcessor.ts` | `pytest backend/tests/unit/tools/test_fork_tools_construction.py backend/tests/unit/tools/test_fork_tools_order.py backend/tests/unit/tools/test_fork_tools_acp_stream.py backend/tests/unit/tools/test_fork_tools_large_results.py backend/tests/unit/tools/test_crm_tool_packets.py backend/tests/unit/tools/test_calendar_tool_packets.py`; `cd web && npx jest src/lib/timeline/chat/renderers/crm --maxWorkers=3` |
| AWS KMS encryption | `backend/onyx/utils/encryption.py`, `backend/ee/onyx/utils/encryption.py` (note: `tests/unit/ee/.../test_encryption.py` is upstream-owned; our fork test is `test_kms_encryption.py`) | `pytest backend/tests/unit/onyx/utils/test_kms_encryption.py backend/tests/unit/ee/onyx/utils/test_encryption.py backend/tests/unit/onyx/configs/test_secret_encryption_config.py` |
| Secret encryption at rest (KV) | `backend/onyx/key_value_store/store.py`, `backend/onyx/db/reencrypt_secret_values.py`, `backend/onyx/configs/app_configs.py`, `backend/onyx/file_processing/unstructured.py`, migration `a1d4f89ce352` | `pytest backend/tests/unit/onyx/key_value_store/ backend/tests/unit/onyx/configs/test_secret_encryption_config.py backend/tests/unit/onyx/file_processing/test_unstructured.py` |
| Custom jobs        | `backend/onyx/custom_jobs/`, `backend/onyx/server/manage/custom_jobs/`, `backend/onyx/background/celery/tasks/custom_jobs/`, `backend/onyx/db/custom_jobs.py`, our entries in `backend/onyx/background/celery/tasks/beat_schedule.py` | `pytest backend/tests/unit/onyx/custom_jobs/ backend/tests/unit/onyx/db/test_custom_jobs.py backend/tests/unit/onyx/server/manage/test_custom_jobs_api.py`        |
| Google Calendar    | `backend/onyx/connectors/google_calendar/`, `backend/onyx/db/calendar.py`, `backend/onyx/tools/tool_implementations/calendar/`, `web/src/lib/googleCalendar.ts`, `web/src/lib/types.ts` (ValidSources.GoogleCalendar), `web/src/lib/connectors/connectors.tsx`, `web/src/lib/sources.ts`, `web/src/app/admin/connectors/[connector]/pages/gcalendar/`, callback route `web/src/app/admin/connectors/[connector]/auth/callback/route.ts`, GOOGLE_CALENDAR scope block in `backend/onyx/connectors/google_utils/shared_constants.py` | `pytest backend/tests/unit/tools/test_calendar_tool_packets.py backend/tests/unit/onyx/db/test_calendar_queries.py backend/tests/unit/onyx/connectors/google_calendar/test_connector.py` |
| Email triggers     | `backend/onyx/indexing/adapters/document_indexing_adapter.py`, `backend/onyx/custom_jobs/steps/fetch_email_trigger_payload.py`          | `pytest backend/tests/unit/onyx/indexing/test_email_trigger_emission.py`                                                                                          |
| Email-to-CRM pipeline + Email Queue tab | `backend/onyx/custom_jobs/workflows/email_crm_processor.py`, `backend/onyx/custom_jobs/steps/process_email_crm.py`, `backend/onyx/server/features/crm/email_queue_api.py`, `web/src/views/CrmEmailQueuePage.tsx`, `web/src/lib/hooks/useCrmEmailQueue.ts`, `web/src/app/app/crm/emailQueueService.ts` | `pytest backend/tests/unit/onyx/custom_jobs/test_email_crm_workflow.py backend/tests/unit/onyx/custom_jobs/test_email_crm_steps.py` — runs the chat pipeline headless as `get_anonymous_user()` through `run_chat_turn(..., approval_mode=ApprovalMode.NO_APPROVER)` with the chat title set up front (no naming call per email); since upstream #14671 the anonymous user needs the persona public AND listed, and `bypass_acl` is gone (#14943). `run_chat_turn`'s kwargs changed several times in the 2026-11 sync — check the call after every batch |
| Email retention (7-day IMAP window) | `backend/onyx/connectors/imap/connector.py`, `backend/onyx/db/custom_jobs.py`, `web/src/lib/connectors/connectors.tsx`, `web/src/app/admin/connectors/[connector]/pages/ConnectorInput/NumberInput.tsx`, `.../pages/FieldRendering.tsx` | `pytest backend/tests/unit/onyx/connectors/imap/test_imap_connector.py backend/tests/unit/onyx/db/test_custom_jobs.py` |
| CRM policy fields + category taxonomy | `backend/onyx/db/crm.py`, `backend/onyx/db/models.py`, `backend/onyx/prompts/tool_prompts.py`, `backend/onyx/server/features/crm/models.py`, `backend/onyx/server/features/crm/csv_utils.py`, `web/src/views/crm/crmOptions.ts`, migration `d4061bb581a7` | `pytest backend/tests/unit/onyx/db/test_crm_queries.py backend/tests/unit/onyx/server/features/test_crm_api.py backend/tests/unit/tools/test_crm_list_tool.py` (asserts `party_affiliation`/`us_state`/`principal`) |
| CRM `updated_at` = last activity (DB triggers) | Migration `39db7165c7ac` (a BEFORE UPDATE stamp trigger on `crm_contact` / `crm_organization` / `crm_interaction`, plus AFTER triggers on tags, owners, interactions, attendees and org membership; attendee `user_id` FK changed to `ON DELETE CASCADE`; index `ix_crm_interaction_attendee_contact_interaction`), matching `CrmInteractionAttendee` changes in `backend/onyx/db/models.py` | `pytest backend/tests/external_dependency_unit/crm/` against a database migrated with `alembic upgrade head` (the fixture fails if the triggers are missing). Upstream never touches these tables; on rebase keep the revision at the head of the fork chain |
| Strict CRM AI tools (no silent drops) | `backend/onyx/tools/tool_implementations/crm/` (`validation.py`; `crm_update` `add_tag_ids`/`remove_tag_ids` and `updated`/`no_changes`; unknown fields rejected; `crm_create` `not_applied_fields` and `warnings`; owners by teammate email; one transaction per call; honest attendee confidence; `crm_list` rejects inapplicable/malformed filters; `page_size` max 25 in `crm_list`/`crm_search`; `crm_get` include checks; owner, org, attendee and logger names via `CrmNames` in `models.py`), `backend/onyx/db/crm.py` (bool tag helpers, diff-based `replace_interaction_attendees`, `find_assignable_users_by_email`, attendee-aware `list_interactions` with id tie-breaker, batch name lookups), refresh in `post_interaction` (`backend/onyx/server/features/crm/api.py`). UI effect: contact and org timelines include attendee-only interactions | `pytest backend/tests/external_dependency_unit/crm/` (migrated DB) plus the CRM module unit tests above |
| Built-in tool seeding (CRM + Calendar) | `backend/onyx/tools/built_in_tools.py`, `backend/onyx/tools/constants.py`, `backend/onyx/tools/tool_constructor.py`, `backend/onyx/server/query_and_chat/session_loading.py`, seed migrations `b6c7d8e9f0a2`, `d7e8f9a0b1c2`, `f5b6c7d8e9f0` | `pytest backend/tests/unit/tools/test_built_in_tools_registry.py` |
| Chat file scoping (per-chat uploads) | `backend/onyx/chat/chat_file_utils.py`, `backend/onyx/server/query_and_chat/chat_files.py`, `backend/onyx/chat/files.py` (`add_raw_upload_token_counts`), `backend/onyx/file_store/utils.py` (also the SSRF-safe, size-bounded `save_file_from_url`), `backend/onyx/access/access.py` (raw-upload owner check), `web/src/lib/projects/providers.tsx` (`getTempIdMap`, `buildFileKey`) | `pytest backend/tests/unit/onyx/chat/test_chat_file_utils.py backend/tests/unit/onyx/server/query_and_chat/test_chat_files.py backend/tests/unit/onyx/db/test_chat_deletion.py backend/tests/unit/file_store/test_utils.py backend/tests/unit/onyx/access/test_user_file_access.py` |
| Web search result images | `backend/onyx/context/search/models.py`, `backend/onyx/tools/tool_implementations/web_search/clients/`, `backend/onyx/db/chat.py`, `backend/ee/onyx/server/query_and_chat/models.py`, migration `b7e3a1f09c42` | `pytest backend/tests/unit/onyx/tools/tool_implementations/websearch/ backend/tests/unit/onyx/db/test_chat_search_doc_image.py backend/tests/unit/ee/onyx/server/query_and_chat/test_models.py` |
| Chat answer persistence fix | `backend/onyx/chat/process_message.py` (commit 393aa6252b) | No test — the fallback persisting completed answers with empty `answer_tokens` must not be reverted; a "take theirs" here silently restores the "terminated prior to completion" placeholder bug |
| `MinimalUserSnapshot.full_name` | `backend/onyx/server/models.py`, `backend/onyx/server/manage/users.py` (`full_name=u.personal_name`) | No test — upstream dropped the field; we re-add it. Keep ours. |
| `auth_check` admin dependency | `backend/onyx/server/auth_check.py` (`current_admin_user` in accepted-dependency chain) | No test — dropping it breaks app startup for admin-only routes |
| Whitelabel branding | `WHITELABEL_NAME` in `backend/onyx/configs/app_configs.py`, `backend/onyx/server/settings/models.py`, `backend/onyx/server/settings/store.py`, `web/src/lib/settings/types.ts`, `web/src/lib/app/components/Logo.tsx`, `web/src/app/app/components/WelcomeMessage.tsx` | grep `whitelabel_name`/`WHITELABEL_NAME` across those files |
| Google Drive write scopes + Calendar scope | `backend/onyx/connectors/google_utils/shared_constants.py`, `resources.py`, `google_kv.py`, `backend/ee/onyx/server/oauth/google_drive.py` | `pytest backend/tests/unit/onyx/connectors/google_drive/test_google_drive_scopes.py` |
| CRM frontend unit tests | `web/src/lib/crmService.test.ts`, `web/src/components/ContactAvatar.test.tsx`, `web/src/views/crm/crmOptions.test.ts`, `web/src/views/crm/components/crmDateUtils.test.ts`, `web/src/views/crm/components/CrmDateRangeFilter.test.ts` | `cd web && npx jest src/lib/crmService.test.ts src/components/ContactAvatar.test.tsx src/views/crm` |
| Cloudflare Tunnel  | `deployment/docker_compose/docker-compose.prod-tunnel.yml`, `deployment/docker_compose/env.ec2.cloudflare.template`, `deployment/data/nginx/app.conf.template.tunnel`, `deployment/docker_compose/onyx.service.tunnel`, `deployment/docker_compose/bootstrap-env.sh` | Files exist and are unmodified                                                                                                                                    |
| Image publishing + prod deploy | `.github/workflows/build-images.yml`, `deployment/docker_compose/docker-compose.prod.yml`, `deployment/docker_compose/env.prod.template`, `backend/Dockerfile` (no `--require-hashes`), `backend/Dockerfile.model_server` | Files exist; Dockerfile keeps hashless pip install (commit 03d16f7794) |
| ty baseline gate | `scripts/ty_baseline_gate.py`, `scripts/ty_baseline/`, `scripts/git-hooks/pre-push`, `scripts/install-git-hooks.sh`, `.github/workflows/fork-ty-gate.yml` | `python scripts/ty_baseline_gate.py` passes; see "Type-check Gate (ty)" |
| Windows dev scripts | `scripts/run_api_server.ps1`, `run_bg_jobs.ps1`, `run_frontend.ps1`, `run_infra.ps1`, `run_model_server.ps1`, `stop_all.ps1`, `tail_logs.ps1`, `start_dev.ps1`, `start_bg_jobs.ps1`, `scripts/sync-verify.sh` | Files exist and are unmodified |
| CRM sidebar nav    | `web/src/sections/sidebar/AppSidebar.tsx`                                                                                               | CRM button present with SvgOrganization icon                                                                                                                      |
| Timezone in chat   | `web/src/app/app/services/lib.tsx` (payload field), `backend/onyx/chat/agent.py` (`timezone` on the chat feature), `backend/onyx/chat/restoration.py` (carries it into a resumed turn), `backend/onyx/utils/datetime_utils.py`, `backend/onyx/prompts/prompt_utils.py`, `backend/onyx/chat/prompt_utils.py` (calendar-tool timezone guidance) | `pytest backend/tests/unit/onyx/chat/test_fork_chat_prompt.py` (date line, `CRM_GUIDANCE`, calendar instruction) and the timezone case in the restoration tests |
| LLM resiliency (Claude max_tokens + capacity backoff) | `backend/onyx/llm/multi_llm.py` (explicit `max_tokens` for Claude models, backoff retries on provider capacity errors), `backend/onyx/llm/model_capabilities.py`, `backend/onyx/llm/utils.py`, `backend/onyx/configs/model_configs.py`, `backend/onyx/configs/chat_configs.py`, `backend/onyx/chat/process_message.py` (user-facing capacity error text) | `pytest backend/tests/unit/onyx/llm/test_multi_llm.py backend/tests/unit/onyx/llm/test_multi_llm_stream_retry.py backend/tests/unit/onyx/llm/test_token_limit_lookups.py` — commits be0cc5db51, 6ea39ca4f0; `multi_llm.py` now conflicts every sync (recurring) |
| IMAP parsing + timeout fixes | `backend/onyx/connectors/imap/connector.py` (socket timeout, address-preserving header/body parsing), `backend/onyx/connectors/imap/models.py`, `backend/onyx/indexing/adapters/document_indexing_adapter.py` (no double commit in `post_index`) | `pytest backend/tests/unit/onyx/connectors/imap/test_imap_connector.py backend/tests/unit/onyx/indexing/test_email_trigger_emission.py` — commits 94988dace2, 8f9ec6e21c, 9c8eede6b3 |
| Chat fork ("Branch from here") | `backend/onyx/db/chat.py` (fork/copy helpers), `backend/onyx/db/models.py` (`ChatSession` fork-origin columns), `backend/onyx/server/query_and_chat/chat_backend.py` + `models.py` (fork route), migration `b3e1f7a2c9d4`, `web/src/hooks/useChatController.ts`, `web/src/app/app/stores/useChatSessionStore.ts`, `web/src/app/app/services/lib.tsx`, `web/src/sections/chat/ChatUI.tsx` (branch-origin row; single-model error pager with `chainEndError.ts`), `web/src/views/AppPage.tsx`, `web/src/lib/timeline/chat/message/{HumanMessage,MultiModelPanel,MultiModelResponseView}.tsx`, `.../message/messageComponents/{AgentMessage,MessageToolbar}.tsx`, `web/src/sections/input/AppInputBar.tsx`, fork keys in all 9 `web/src/i18n/messages/*.json`. The copy covers tool calls (runtime ids remapped), `tool_options`, answered questions, published files and artifact versions (`_copy_fork_artifacts`) | `pytest backend/tests/unit/onyx/db/test_chat_fork_files.py`; `cd web && npx jest src/sections/chat --maxWorkers=3`; integration `backend/tests/integration/tests/chat/test_chat_fork.py`; e2e `web/tests/e2e/chat/chat_branch.spec.ts` — commit 2b1ac7b840 |

## Safety

- **`pre-sync-backup` branch** should always exist before starting a sync
- **Never force-push main** during a sync — if something goes wrong, reset to the backup branch
- **Check for secrets** before pushing — real AWS account IDs, KMS key IDs, API keys can slip into docs or configs
- **Don't commit `.claude/worktrees/`** — ensure `.gitignore` covers both root and `private_docs/` paths
