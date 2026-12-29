# Filings to discovery · operator preparation

Steps 1.5 and 1.6 were rehearsed offline. The active repository remains `ilancooke/finbot-filings`.
Keep the Python distribution, resource names, release journal, event payloads and
runtime configuration stable. The ordinary pipeline rejects IAM trust changes.
Do not push a trust change to enabled delivery or replay the phase-0 installer.

## Two pins and one live identity

During the reviewed cutover change `REPOSITORY = FILINGS` to
`REPOSITORY = DISCOVERY` in `scripts/delivery_core.py` and change only
`/finbot-filings@` to `/finbot-discovery@` in the production subject in
`infra/cdk/config.prod.json`. Confirm the observed immutable GitHub subject
and repository ID first. Stop if either differs from the expected identity.
The access stack derives its two environment subjects from that same configuration.
The historic phase-0 specification stays unchanged.

CI export, image publication and new build validation require the active name.
After cutover, retained CI images and reviewed seeds may retain the filings name.
A plan using one records `historical_release`. Apply and recovery reread the
verified receipt and match its manifest and digest. Rollback must reference
the same release. Ordinary reuse must preserve the baseline digest.
Drain existing candidates before switching identity. Do not replay old candidates.

## Before the GitHub rename

- Check name availability, repository ID, branch and environment protections,
  current main CI, service health and the latest verified receipt. Preserve
  uncommitted work. Schedule a merge freeze, close both delivery flags and
  drain outstanding jobs before cutover. Record their original values.
- Verify independent operator access for both stack updates and recovery.
  Confirm that the runtime stack executor can perform the exact trust update.
  Review any missing permissions separately. Never expand pipeline permissions
  as a shortcut.
- Capture private copies of the original runtime and delivery-access templates,
  role trusts, effective access documents, environment bindings, proof versions,
  service snapshot, verified receipt and current pointer version/ETag.
  Check the snapshot against the receipt using `baseline_receipt`.
- Prepare candidate JSON from those original templates. Replace only the
  repository segment in the three exact OIDC subjects. Compare both pairs
  offline, with files outside Git and restricted to the operator.

```bash
.venv/bin/python -m scripts.check_repository_rename \
  --runtime "$PRIVATE/runtime-filings.json" "$PRIVATE/runtime-discovery.json" \
  --access "$PRIVATE/access-filings.json" "$PRIVATE/access-discovery.json"
```

The checker compares parsed JSON against the three deployed logical role IDs.
It detects extra differences and fails on unexpected subjects or missing roles.
It cannot attest to the source of the files, effective permissions or live state.

## Operator utility and approval boundaries

Run `scripts.repository_migration` from a clean, reviewed main checkout with
full history. Use the package virtual environment and the independent operator
identity. Keep the same private directory outside Git on a trusted volume across
the local move. Use an absolute path for `PRIVATE` and a previously verified
private copy of the installed bindings for `BINDINGS`. The operator needs
read access to the original authorization objects, provider history, templates,
IAM metadata, images, GitHub runs and settings. Confirm the historical provider
run remains accessible. Compare the bindings with the installation record.
GitHub cannot return secret values for comparison.

The utility never renames a repository, updates stacks, dispatches workflows
or opens flags. Prepare and verify read remote state only. Apply and recover
write private S3 journal/evidence objects and GitHub environment secrets.
Obtain explicit approval for each live operation. Keep credentials, plan files,
checkpoints and full templates private.

### Before moving anything

Land the reviewed preparatory code under the filings identity. Close both
delivery flags, wait for jobs to drain and verify green main push CI.
Run the following command **before** changing the repository, pins or trusts.

```bash
.venv/bin/python -m scripts.repository_migration prepare \
  --bindings "$BINDINGS" --directory "$PRIVATE/rename"
```

Keep the printed digest separately as `PLAN_SHA`. Review the private
`plan.local.json` and back it up securely. It pins the original access
documents, bindings, stack identities, snapshot, receipt and pointer ETag.
Prepare also checks that no application changes await delivery and rechecks
the original provider migration. If preparation fails, resolve the cause
before cutover and prepare in a new directory.

### After the rename and approved trust updates

Confirm the observed immutable subject. Commit the two pin changes on the same
history under discovery and verify main CI with delivery skipped. Recreate both
virtual environments after moving the checkout. Use independent, approved change
sets for the access stack first and runtime second. Require only in-place role
trust updates. Compare the saved originals and downloaded results with the
template checker. Confirm the three actual role trusts and stable stack status.

```bash
plan_args=(--directory "$PRIVATE/rename" --plan-sha256 "$PLAN_SHA")
.venv/bin/python -m scripts.repository_migration verify "${plan_args[@]}" --phase baseline
.venv/bin/python -m scripts.repository_migration apply "${plan_args[@]}" --phase baseline
```

Apply records a new immutable transition receipt linked to the old parent and
advances the pointer conditionally. It preserves the image and configuration.
Only the expected trust substitutions and stack completion metadata may
differ. The administrator receipt uses the preparation commit, reserved run
number zero and a unique numeric suffix. Confirm `baseline.local.json` lists
all three environments with automatic application disabled. Keep both flags
closed and freeze main throughout qualification.

### Fresh qualification and proof

Separately authorize and dispatch **Qualify restricted application delivery**
once at the exact discovery main commit. This performs live permission probes
and a same-image singleton stop/start. Schedule the outage. Wait for successful
completion, a healthy restored task, recorded qualification and drained jobs.
Do not retry a partial qualification blindly.

```bash
.venv/bin/python -m scripts.repository_migration verify "${plan_args[@]}" --phase authorize
.venv/bin/python -m scripts.repository_migration apply "${plan_args[@]}" --phase authorize
```

The qualification intent must match the transition snapshot. The verified
receipt may advance only the service task revision. The utility checks the
workflow attempt, permission results, GitHub protections, effective access
and original provider evidence. Version 3 of the proof references the original
version 2 proof under its original identity and separately binds the new
qualification to discovery. It preserves the old provider evidence. The
legacy installer in `transition_policy.py` cannot perform this transition.

Inspect `authorize.local.json` for all three installations. Verify access,
receipt, service health and alarms. Automatic eligibility is restored in the
bindings, but flags remain closed. Verify the next controlled release and
restore routine delivery only under the approved rollout plan.

## Interruption and recovery

- A failed environment write can leave mixed bindings. Keep delivery closed.
  Inspect the phase checkpoint, repeat verify and retry the same apply with
  the original plan and same main commit. Repeated writes reuse matching
  immutable bytes and reinstall identical bindings in all environments.
  A changed parent, mismatched proof or conflicting archive object blocks.
- If only one stack changed, restore it first. If both changed, reverse runtime
  then access using independently approved change sets. Restore the original
  repository name and local paths. Revert the pins on main while retaining
  the preparation commit and migration utility. Verify main CI and both
  original templates, environment protections and effective access. A
  compensating receipt can be required even if only stack timestamps changed.
- After a completed qualification the new revision must match its verified
  receipt. If a failed workflow left a changed service without complete evidence,
  use the [deployment recovery runbook](DEPLOYMENT.md) and reconcile that
  incident first. Never force a pointer, manufacture proof or accept unrelated
  runtime changes. Recovery applies only during the frozen migration window,
  before subsequent releases.

```bash
.venv/bin/python -m scripts.repository_migration verify "${plan_args[@]}" --phase recover
.venv/bin/python -m scripts.repository_migration recover "${plan_args[@]}"
```

Review `recover.local.json`, latest receipt and original proof. The command
reinstalls the captured bindings after validation and leaves both flags closed.
It does not undo a GitHub rename or an AWS trust update.

## Offline rehearsal

```bash
.venv/bin/python -m pytest -q tests/unit/test_repository_migration.py \
  tests/unit/test_repository_rename.py tests/unit/test_authorization.py
```

Fixtures simulate both identities, role and stack changes, a conditional
journal, qualification records, interrupted writes and reversal. They do
not exercise live IAM, GitHub secret delivery, or a real ECS handoff.
