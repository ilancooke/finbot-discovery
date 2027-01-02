"""Store earlier earnings releases, and exhibits that selection missed.

Nothing here can announce a filing: no publisher is built, and every new row
carries backfilled_at, which the service ignores. Ingestion keeps running.
Preview reads SEC and AWS. Apply stores exactly the saved plan.
"""
import argparse
import asyncio
from collections import Counter
from contextlib import ExitStack, closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from scripts.failed_work import Target, digest, load, private_file, sync_write, write_document
from finbot_ingestion.aws_config import AWSIOConfig, StorageConfig
from finbot_ingestion.aws_execution import AWSExecution
from finbot_ingestion.config import IngestionConfig
from finbot_ingestion.domain import Artifact, Company, Filing
from finbot_ingestion.domain.checkpoints import ArtifactCheckpoint, FilingCheckpoint
from finbot_ingestion.execution import BlockingExecution
from finbot_ingestion.ingestion.artifact_downloader import ArtifactDownloader
from finbot_ingestion.ingestion.config import WorkflowConfig
from finbot_ingestion.ingestion.discovery_service import DiscoveryService
from finbot_ingestion.ingestion.work_control import WorkControl
from finbot_ingestion.repositories.dynamodb import (
    DynamoDBArtifactRepository, DynamoDBConfig, DynamoDBExecution, DynamoDBFilingRepository)
from finbot_ingestion.repositories.dynamodb.serialization import decode, record, restore, timestamp
from finbot_ingestion.repositories.errors import RepositoryConflict, RepositoryDataError
from finbot_ingestion.repositories.package_checkpoint import assert_same_artifact, assert_same_filing
from finbot_ingestion.sec.client import SecClient
from finbot_ingestion.sec.errors import SECDataError, SECDocumentTooLarge, SECHTTPError, SECNetworkError
from finbot_ingestion.sec.rate_limiter import SECRateLimiter
from finbot_ingestion.sec.urls import document_url
from finbot_ingestion.selection.policy import AcquisitionPolicy, POLICY_VERSION
from finbot_ingestion.storage.errors import StorageConflict, StorageLimitError
from finbot_ingestion.storage.s3_artifact_store import S3ArtifactStore

FORMAT = 'finbot-release-backfill'
PREFIX = 'finbot-prod'
# The report worker looks for a previous release in this range.
NEAREST, FURTHEST = timedelta(days=60), timedelta(days=130)
EARNINGS = 'earnings_item_2_02'
# Production may use 5 a second. Together they stay under SEC's limit of 10.
SEC_REQUESTS_PER_SECOND = 2
SEC_ERRORS = (SECDataError, SECHTTPError, SECNetworkError)
EX_99 = re.compile(r'EX-99(?:\.\d+)?')


def refused(error):
    """SEC is turning this computer away. Carrying on would only make it worse."""
    return isinstance(error, SECHTTPError) and error.status_code in (403, 429)


def deployment(sts, ecs, target, *, image=None):
    """Read the running service's own settings. Apply also pins its exact image."""
    if sts.get_caller_identity()['Account'] != target.account:
        raise ValueError('wrong AWS account')
    services = ecs.describe_services(cluster=PREFIX, services=[PREFIX]).get('services', [])
    if len(services) != 1:
        raise ValueError('cannot identify the production service')
    task = services[0]['taskDefinition']
    containers = ecs.describe_task_definition(taskDefinition=task)['taskDefinition']['containerDefinitions']
    if len(containers) != 1 or containers[0]['name'] != 'ingestion':
        raise ValueError('unexpected ingestion container')
    env = {v['name']: v['value'] for v in containers[0].get('environment', [])}
    expected = {'AWS_REGION': target.region, 'COMPANIES_TABLE': target.prefix + '-companies',
                'FILINGS_TABLE': target.prefix + '-filings', 'ARTIFACTS_TABLE': target.prefix + '-artifacts'}
    if any(env.get(name) != value for name, value in expected.items()) or not env.get('LIVE_INGESTION_START_AT'):
        raise ValueError('unexpected production environment')
    if image is not None:
        if not re.search(r'@sha256:[0-9a-f]{64}$', image) or containers[0]['image'] != image:
            raise ValueError('the running image is not the verified one')
        if len(services[0].get('deployments', [])) != 1 or services[0]['runningCount'] != services[0]['desiredCount']:
            raise ValueError('a deployment is in progress')
    return env


def scan(db, table):
    pages = db.client.get_paginator('scan').paginate(TableName=table, ConsistentRead=True)
    return [decode(item) for page in pages for item in page.get('Items', [])]


def documents(package, decisions, *, exhibits_only):
    kinds = {d.filename: d.document_type for d in package.documents}
    return [dict(filename=name, document_type=kinds[name], reason=decision.reason)
            for name, decision in sorted(decisions.items()) if decision.selected
            and (not exhibits_only or EX_99.fullmatch((kinds[name] or '').upper()))]


async def inspect(discovery, filing, progress, *, exhibits_only):
    """Apply the normal selection rules. Returns documents to store, or why there are none."""
    package = await discovery.execution.call(discovery.sec.get_filing_index, filing=filing)
    admission, decisions, _ = await discovery.select_package(filing, package, progress)
    if not admission.selected:
        return package, [], admission.reason
    found = documents(package, decisions, exhibits_only=exhibits_only)
    if not any(EX_99.fullmatch((d['document_type'] or '').upper()) for d in found):
        return package, [], 'no_ex_99_document'
    return package, found, None


async def preview(discovery, target, env, at, *, log=lambda message: None):
    """Build the complete plan without changing anything."""
    db = discovery.filings.execution
    cutoff = AcquisitionPolicy.from_env(env).live_start_at
    companies = {row['cik']: Company(row['ticker'], row['cik'], row['name'])
                 for row in scan(db, db.config.companies_table)}
    exhibits = {row['accession_number'] for row in scan(db, db.config.artifacts_table)
                if EX_99.fullmatch((row.get('document_type') or '').upper())}
    stored, earnings = set(), {}
    for row in scan(db, db.config.filings_table):
        if row.get('record_type') == 'filing_ready':
            continue
        filing = DynamoDBFilingRepository._validate(row)
        stored.add(filing.accession_number)
        if (filing.form_type == '8-K' and row.get('selection_decision') == 'SELECT'
                and row.get('selection_reason') == EARNINGS):
            earnings.setdefault(filing.company_cik, []).append((filing, restore(FilingCheckpoint, row)))
    entries, notes = [], []

    async def consider(kind, filing, progress):
        try:
            package, found, reason = await inspect(discovery, filing, progress, exhibits_only=kind == 'missing_exhibits')
        except SEC_ERRORS as error:
            if refused(error):
                raise
            found, reason = [], 'sec_' + type(error).__name__
        if not found:
            notes.append(dict(ticker=filing.ticker, accession=filing.accession_number, reason=reason))
            return
        entries.append(dict(kind=kind, ticker=filing.ticker, accession=filing.accession_number,
            filing=record(replace(filing, primary_document_name=package.primary_document_name)
                          if kind == 'earlier_filing' else filing),
            primary=package.primary_document_name, documents=found))

    for count, (cik, company) in enumerate(sorted(companies.items(), key=lambda c: c[1].ticker), 1):
        log(f'{count}/{len(companies)} {company.ticker}')
        known = sorted(earnings.get(cik, []), key=lambda pair: pair[0].filed_at)
        if not known:
            notes.append(dict(ticker=company.ticker, reason='no_earnings_8_k'))
            continue
        for filing, progress in known:
            if (progress.enumeration_completed_at is not None and progress.terminal_at is None
                    and filing.accession_number not in exhibits):
                await consider('missing_exhibits', filing, progress)
        latest = known[-1][0].filed_at
        try:
            history = await discovery.execution.call(discovery.sec.get_filing_history, company=company,
                start=latest - FURTHEST, end=latest - NEAREST, discovered_at=at)
        except SEC_ERRORS as error:
            if refused(error):
                raise
            notes.append(dict(ticker=company.ticker, reason='sec_' + type(error).__name__))
            continue
        earlier = 0
        for observation in history:
            filing, items = observation.filing, observation.sec_items
            if filing.form_type != '8-K' or (items.status == 'known' and '2.02' not in items.items):
                continue
            if items.status != 'known':
                notes.append(dict(ticker=company.ticker, accession=filing.accession_number, reason='unknown_items'))
                continue
            earlier += 1
            if filing.accession_number in stored:
                continue
            if filing.filed_at >= cutoff:
                # The service owns these. A backfilled row would hide one from it.
                notes.append(dict(ticker=company.ticker, accession=filing.accession_number, reason='left_to_live_service'))
                continue
            await consider('earlier_filing', replace(filing, company_name=company.name),
                           FilingCheckpoint(accession_number=filing.accession_number))
        if not earlier:
            notes.append(dict(ticker=company.ticker, reason='no_earlier_earnings_8_k'))
    return dict(format=FORMAT, version=1, target=vars(target), created_at=timestamp(at), policy=POLICY_VERSION,
                bucket=env['ARTIFACT_BUCKET'], entries=entries, notes=notes)


def summary(plan):
    return dict(filings=dict(Counter(e['kind'] for e in plan['entries'])),
                documents=sum(len(e['documents']) for e in plan['entries']),
                reasons=dict(Counter(d['reason'] for e in plan['entries'] for d in e['documents'])),
                notes=dict(Counter(n['reason'] for n in plan['notes'])))


async def store(discovery, entry, at):
    """Store one planned filing. The filing row comes last, so it always has its documents."""
    filings, artifacts = discovery.filings, discovery.artifacts
    filing = restore(Filing, entry['filing'])
    durable = await filings.get(filing.accession_number)
    progress = await filings.get_checkpoint(filing.accession_number)
    if entry['kind'] == 'missing_exhibits':
        if durable is None or progress.selection_decision != 'SELECT':
            raise RepositoryConflict('the stored filing changed')
        assert_same_filing(durable, filing)
        filing = durable
    elif durable is not None:
        if progress.backfilled_at is None:
            raise RepositoryConflict('the live service already has this filing')
        assert_same_filing(durable, filing)
    selection = dict(selection_policy=POLICY_VERSION, selection_decision='SELECT', selection_checked_at=at, backfilled_at=at)
    result = Counter()
    for document in entry['documents']:
        name = document['filename']
        artifact = Artifact(accession_number=filing.accession_number, company_cik=filing.company_cik,
            ticker=filing.ticker, form_type=filing.form_type, filename=name, document_type=document['document_type'],
            sec_url=document_url(filing.company_cik, filing.accession_number, name), discovered_at=at)
        existing = await artifacts.get(artifact.artifact_id)
        if existing is not None:
            assert_same_artifact(existing, artifact)
            result['already_stored'] += 1
            continue
        try:
            saved = await discovery.downloader.acquire(artifact, filing)
        except SECDocumentTooLarge:
            result['too_large'] += 1
            continue
        artifact = replace(artifact, s3_uri=saved.s3_uri, stored_at=saved.stored_at,
                           content_type=saved.content_type, size_bytes=saved.size_bytes)
        await artifacts.create_backfilled(artifact, ArtifactCheckpoint(
            artifact_id=artifact.artifact_id, selection_reason=document['reason'], **selection))
        result['stored'] += 1
    if entry['kind'] == 'earlier_filing' and durable is None:
        await filings.create_backfilled(filing, FilingCheckpoint(accession_number=filing.accession_number,
            enumeration_completed_at=at, resolved_primary_document_name=entry['primary'],
            enumerated_artifact_count=len(entry['documents']), selection_reason=EARNINGS, **selection))
    return dict(result)


async def apply(discovery, plan, audit, *, check, only=None):
    """Store the plan's filings, or those of a few tickers. Running it again resumes."""
    if plan['policy'] != POLICY_VERSION or plan['bucket'] != check()['ARTIFACT_BUCKET']:
        raise ValueError('the plan was made for different rules or storage; preview again')
    entries = plan['entries']
    if only is not None:
        unknown = set(only) - {e['ticker'] for e in entries}
        if unknown:
            raise ValueError('not in the plan: ' + ', '.join(sorted(unknown)))
        entries = [e for e in entries if e['ticker'] in only]
    at = datetime.fromisoformat(plan['created_at'])
    done, failed = Counter(), []
    with private_file(audit) as file:
        sync_write(file, dict(action='start', plan_sha256=digest(plan), filings=len(entries)))
        for entry in entries:
            check()
            name = dict(ticker=entry['ticker'], accession=entry['accession'])
            try:
                result = await store(discovery, entry, at)
            except (*SEC_ERRORS, RepositoryConflict, RepositoryDataError, StorageConflict, StorageLimitError) as error:
                sync_write(file, dict(action='failed', error_type=type(error).__name__, **name))
                failed.append(dict(error_type=type(error).__name__, **name))
                if refused(error):
                    raise
                continue
            sync_write(file, dict(action='stored', result=result, **name))
            done.update(result)
            done['filings'] += 1
    return dict(done=dict(done), failed=failed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['preview', 'apply'])
    parser.add_argument('--account', required=True)
    parser.add_argument('--region', default='us-east-1')
    parser.add_argument('--profile', default='default')
    parser.add_argument('--private-config', type=Path,
        default=Path(__file__).resolve().parents[1] / 'infra/cdk/config.local.json')
    parser.add_argument('--output', help='New private plan file (preview)')
    parser.add_argument('--plan', help='Saved plan file (apply)')
    parser.add_argument('--audit', help='New private audit file (apply)')
    parser.add_argument('--image', help='Verified running image URI with its digest (apply)')
    parser.add_argument('--only', help='Comma-separated tickers (apply)')
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.action == 'preview':
            if not args.output or args.plan or args.audit or args.image or args.only or args.execute:
                raise ValueError('preview takes --output only')
            if Path(args.output).exists():
                raise ValueError('choose a new output file')
        elif not (args.plan and args.audit and args.image and args.execute) or args.output:
            raise ValueError('apply requires --plan, --audit, --image and --execute')
        target = Target(args.account, args.region, PREFIX)
        plan = load(args.plan, FORMAT) if args.plan else None
        if plan is not None and plan['target'] != vars(target):
            raise ValueError('plan target differs')
        session = boto3.Session(profile_name=args.profile, region_name=args.region)
        config = Config(connect_timeout=5, read_timeout=10, retries={'mode': 'standard', 'total_max_attempts': 3})
        with ExitStack() as stack:
            sts, ecs = [stack.enter_context(closing(session.client(name, config=config))) for name in ('sts', 'ecs')]
            check = lambda: deployment(sts, ecs, target, image=args.image)
            env = check()
            agent = json.loads(args.private_config.read_text())['sec_user_agent']
            sec = stack.enter_context(SecClient(IngestionConfig(agent, SEC_REQUESTS_PER_SECOND),
                limiter=SECRateLimiter(SEC_REQUESTS_PER_SECOND)))
            execution = stack.enter_context(BlockingExecution(max_workers=1, name='sec'))
            db = stack.enter_context(DynamoDBExecution.from_config(DynamoDBConfig.from_env(env), session=session))
            s3 = stack.enter_context(AWSExecution.from_config('s3', AWSIOConfig(args.region), session=session))
            storage = StorageConfig.from_env(env)
            discovery = DiscoveryService(sec, execution, DynamoDBFilingRepository(db), DynamoDBArtifactRepository(db),
                WorkControl(WorkflowConfig()),
                # Only this tool looks past the live cutoff. It never changes the service's own.
                selection=AcquisitionPolicy(datetime(2000, 1, 1, tzinfo=timezone.utc)))
            discovery.downloader = ArtifactDownloader(sec, execution, S3ArtifactStore(s3, storage),
                                                      max_artifact_bytes=storage.max_artifact_bytes)
            if plan is None:
                plan = asyncio.run(preview(discovery, target, env, datetime.now(timezone.utc),
                                           log=lambda message: print(message, flush=True)))
                with private_file(args.output) as file:
                    write_document(file, plan)
                result = dict(plan=args.output, **summary(plan))
            else:
                only = {t.strip().upper() for t in args.only.split(',')} if args.only else None
                result = asyncio.run(apply(discovery, plan, args.audit, check=check, only=only))
        print(json.dumps(result, indent=2))
        return 1 if result.get('failed') else 0
    except (ValueError, KeyError, OSError, *SEC_ERRORS, RepositoryConflict, RepositoryDataError,
            BotoCoreError, ClientError) as error:
        print(json.dumps({'error_type': type(error).__name__, 'detail': str(error) if isinstance(error, ValueError)
            else 'Stopped. Check any audit file, then run the same plan again.'}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
