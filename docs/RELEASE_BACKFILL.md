# Release backfill

`scripts/backfill_releases.py` stores past earnings releases so reports have an
earlier quarter to compare with. See [ADR 030](DECISIONS.md#adr-030) for the reasons.
For blocked 6-Ks use [SIX_K_BACKFILL](SIX_K_BACKFILL.md) instead.

| Group in the plan | What is stored |
| --- | --- |
| `missing_exhibits` | EX-99 documents of stored earnings 8-Ks that have none. The filing row does not change |
| `earlier_filing` | Earnings 8-Ks accepted 60–130 days before the company's latest stored one: cover page and selected documents, without supporting images |

Filings accepted on or after the live cutoff belong to the service. The tool lists
them as `left_to_live_service` and never stores them.

## Safety

- The tool builds no publisher. New rows carry `backfilled_at`, and the service
  never acquires, publishes or retries them. They stay without `published_at`.
- Ingestion keeps running. The tool makes at most 2 SEC requests a second, in
  addition to the service's 5. Run one copy at a time. It stops if SEC answers 403
  or 429.
- Writes are conditional. Nothing is overwritten or deleted.
- Deploy a service version that knows `backfilled_at` first.

Preview contacts SEC with the contact details in the private configuration. Apply
writes to production. Each run needs separate approval.

## Run

Keep plans and audits private and outside Git.

```bash
.venv/bin/python -m scripts.backfill_releases preview \
  --account ACCOUNT_ID --output PRIVATE_DIR/plan-001.json
```

Preview prints counts. The plan lists each filing and document, and `notes` gives a
reason for each company or filing with nothing to store.

Start with a few companies, check them, then run the whole plan:

```bash
.venv/bin/python -m scripts.backfill_releases apply \
  --account ACCOUNT_ID --plan PRIVATE_DIR/plan-001.json \
  --image 'ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com/finbot-prod-ingestion@sha256:DEPLOYED_DIGEST' \
  --audit PRIVATE_DIR/apply-001.jsonl --only PG,NFLX,TSLA --execute
```

`--image` is the verified running image. The tool checks it before each filing and
stops if a deployment starts.

After an interruption or failure, run **the same plan** again with a new audit file.
Finished documents are skipped. A new plan has a new time, which would conflict with
a file that was stored just before its row was written.

Documents over the 64 MiB limit are counted as `too_large` and left out.
