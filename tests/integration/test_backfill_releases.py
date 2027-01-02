"""The release backfill through the real repositories, S3 store and running service."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from finbot_ingestion.domain import Company
from finbot_ingestion.domain.sec_items import FilingObservation, SECItemMetadata
from finbot_ingestion.ingestion.recovery_service import RecoveryService
from finbot_ingestion.ingestion.work_control import Outcome
from finbot_ingestion.repositories.errors import RepositoryConflict, RepositoryDataError
from finbot_ingestion.sec.client import DownloadedDocument
from finbot_ingestion.sec.errors import SECDocumentTooLarge, SECHTTPError
from finbot_ingestion.sec.filing_index import FilingIndex, PackageDocument
from finbot_ingestion.sec.urls import document_url, filing_index_url
from finbot_ingestion.selection.policy import AcquisitionPolicy, Decision
from scripts import backfill_releases as ops
from tests.support.dynamodb import ACCESSION, NOW, make_artifact, make_filing
from tests.support.ingestion import BUCKET, run

OLD, LATER, NOISE = '0000320193-26-000900', '0000320193-26-000901', '0000320193-26-000902'
TARGET = ops.Target('123456789012', 'us-east-1', 'finbot-prod')
CUTOFF = NOW - timedelta(days=2)
ENV = {'ARTIFACT_BUCKET': BUCKET, 'LIVE_INGESTION_START_AT': CUTOFF.isoformat()}
AT = NOW + timedelta(days=30)
COVER = b'<p>Item 2.02 Results</p><p>Exhibit 99.1.</p>'


def old_filing(accession, days, form='8-K'):
    return make_filing(accession_number=accession, form_type=form, filed_at=NOW - timedelta(days=days), discovered_at=AT,
        filing_index_url=filing_index_url('320193', accession), company_name=None, primary_document_name='cover.htm')


@pytest.fixture
def setup(system, monkeypatch, tmp_path):
    db = system.db
    packages = {ACCESSION: [('Primary.htm', '8-K', 'Cover'), ('letter.htm', 'EX-99.1', 'Letter to Shareholders')],
                OLD: [('cover.htm', '8-K', 'Cover'), ('release.htm', 'EX-99.1', 'Earnings release'),
                      ('deck.pdf', 'EX-99.2', 'Earnings presentation')]}
    history = [(old_filing(OLD, 91), ('2.02', '9.01')), (old_filing(NOISE, 80), ('5.02',))]
    downloads, errors = [], {}

    def index(filing):
        if ('index', filing.accession_number) in errors:
            raise errors['index', filing.accession_number]
        rows = packages[filing.accession_number]
        return FilingIndex(tuple(PackageDocument(n, document_url('320193', filing.accession_number, n), k, d)
                                 for n, k, d in rows), rows[0][0], ('2.02',), 'known')

    def download(url, *, max_bytes, context=None):
        name = url.rsplit('/', 1)[-1]
        if name in errors:
            raise errors[name]
        downloads.append(name)
        return DownloadedDocument(COVER, 'text/html', url)

    def observations(company, *, start, end, discovered_at):
        assert (end - start) == timedelta(days=70)
        return tuple(FilingObservation(f, SECItemMetadata(f.accession_number, f.company_cik, 'known', items))
                     for f, items in history if start <= f.filed_at <= end)

    monkeypatch.setattr(system.sec, 'get_filing_index', index)
    monkeypatch.setattr(system.sec, 'download_document', download)
    monkeypatch.setattr(system.sec, 'get_filing_history', observations, raising=False)
    service = system.worker()
    service.discovery.selection = AcquisitionPolicy(CUTOFF)
    tool = system.worker().discovery
    tool.selection = AcquisitionPolicy(datetime(2000, 1, 1, tzinfo=timezone.utc))

    async def seed():
        # The live filing as an older policy left it: the cover page only.
        await db.companies.upsert(Company('AAPL', '320193', 'Apple'))
        await db.companies.upsert(Company('NEW', '999999', 'No results yet'))
        await db.filings.create_if_absent(make_filing())
        await db.filings.record_selection(ACCESSION, Decision('SELECT', ops.EARNINGS), NOW,
                                          policy_version='earnings-acquisition-v3')
        await service.discovery.packages.persist(make_filing(), [make_artifact(document_type='8-K')],
            primary_document_name='Primary.htm', completed_at=NOW)
        await db.artifacts.record_selection(ACCESSION + '/Primary.htm', Decision('SELECT', 'primary_report'), NOW,
                                            policy_version='earnings-acquisition-v5')
        await service.process_artifact(ACCESSION + '/Primary.htm')
    run(seed())
    downloads.clear()
    assert len(system.messages.events) == 1
    count = iter(range(100))
    def plan():
        made = run(ops.preview(tool, TARGET, ENV, AT))
        path = tmp_path / f'plan-{next(count)}.json'
        with ops.private_file(path) as file:
            ops.write_document(file, made)
        return ops.load(path, ops.FORMAT)
    def apply(made, *, check=lambda: ENV, only=None):
        audit = tmp_path / f'audit-{next(count)}.jsonl'
        return run(ops.apply(tool, made, audit, check=check, only=only)), audit
    return SimpleNamespace(system=system, db=db, service=service, tool=tool, packages=packages, history=history,
                           downloads=downloads, errors=errors, plan=plan, apply=apply, rows=db.memory.tables)


def snapshot(setup):
    return json.dumps([sorted(map(str, setup.rows['filings'].items())), sorted(map(str, setup.rows['artifacts'].items())),
                       sorted(setup.system.s3.objects, key=str)], default=str)


def test_preview_changes_nothing_and_lists_both_groups(setup):
    before = snapshot(setup)
    plan = setup.plan()
    assert snapshot(setup) == before and setup.downloads == ['Primary.htm']
    found = {e['kind']: [(d['filename'], d['reason']) for d in e['documents']] for e in plan['entries']}
    assert found == {'missing_exhibits': [('letter.htm', 'unidentified_exhibit')],
                     'earlier_filing': [('cover.htm', 'primary_report'), ('release.htm', 'earnings_release')]}
    assert plan['notes'] == [{'ticker': 'NEW', 'reason': 'no_earnings_8_k'}]
    assert ops.summary(plan)['documents'] == 3


def test_apply_stores_the_plan_and_the_service_never_acts_on_it(setup):
    live = dict(setup.rows['filings'][(ACCESSION,)])
    result, _ = setup.apply(setup.plan())
    assert result == {'done': {'stored': 3, 'filings': 2}, 'failed': []}
    assert setup.rows['filings'][(ACCESSION,)] == live
    filing = setup.rows['filings'][(OLD,)]
    release = setup.rows['artifacts'][(OLD + '/release.htm',)]
    # The fields the report worker reads.
    assert (filing['cik'], filing['form_type'], filing['selection_reason']) == ('0000320193', '8-K', ops.EARNINGS)
    assert (release['document_type'], release['selection_reason'], release['size_bytes']) == (
        'EX-99.1', 'earnings_release', len(COVER))
    assert '/AAPL/' in release['s3_uri'] and filing['company_name'] == 'Apple'
    for row in (filing, release, setup.rows['artifacts'][(ACCESSION + '/letter.htm',)]):
        assert row['backfilled_at'] and not {'published_at', 'pending_work_kind', 'ready_snapshot_id'} & set(row)
    setup.downloads.clear()
    before = snapshot(setup)
    async def scenario():
        await RecoveryService(setup.service).run_pass()
        assert await setup.service.process_filing(OLD) == Outcome.SKIPPED
        assert await setup.service.publish_filing(OLD) == Outcome.SKIPPED
        for name in (OLD + '/release.htm', ACCESSION + '/letter.htm'):
            assert await setup.service.process_artifact(name) == Outcome.SKIPPED
        await setup.service.process_filing(ACCESSION)
        assert await setup.service.publish_filing(ACCESSION) == Outcome.COMPLETE
        # Even a service whose cutoff reached back this far must not announce it.
        setup.service.discovery.selection = setup.tool.selection
        assert await setup.service.publish_filing(OLD) == Outcome.SKIPPED
    run(scenario())
    assert snapshot(setup) == before and not setup.downloads
    assert len(setup.system.messages.events) == 1


def test_backfilled_rows_cannot_be_marked_published(setup):
    setup.apply(setup.plan())
    with pytest.raises(RepositoryConflict):
        run(setup.db.artifacts.mark_published(OLD + '/release.htm', AT))
    with pytest.raises(RepositoryDataError):
        run(setup.db.filings.mark_enumerated(OLD, primary_document_name='cover.htm', artifact_count=1,
            completed_at=AT, artifact_ids=(OLD + '/cover.htm',)))


def test_repeat_and_interrupted_runs_resume_without_downloading_again(setup):
    plan = setup.plan()
    setup.downloads.clear()
    setup.db.memory.fail_put = OLD + '/release.htm'
    with pytest.raises(Exception, match='injected'):
        setup.apply(plan)
    assert (OLD,) not in setup.rows['filings'] and (OLD + '/cover.htm',) in setup.rows['artifacts']
    setup.db.memory.fail_put = None
    result, _ = setup.apply(plan)
    assert result['failed'] == [] and (OLD,) in setup.rows['filings']
    assert sorted(setup.downloads) == ['cover.htm', 'letter.htm', 'release.htm']
    before = snapshot(setup)
    result, _ = setup.apply(plan)
    assert result['done'] == {'already_stored': 3, 'filings': 2} and snapshot(setup) == before
    assert setup.plan()['entries'] == []


def test_only_selected_tickers_are_stored(setup):
    plan = setup.plan()
    with pytest.raises(ValueError, match='ZZZ'):
        setup.apply(plan, only={'ZZZ'})
    assert setup.apply(plan, only={'AAPL'})[0]['done']['filings'] == 2


def test_filings_the_service_owns_are_left_alone(setup):
    # Only a later anchor can put a filing after the cutoff into the range.
    later = old_filing(LATER, 1)
    anchor = make_filing(accession_number='0000320193-26-000950', filed_at=NOW + timedelta(days=80),
                         filing_index_url=filing_index_url('320193', '0000320193-26-000950'))
    setup.packages[anchor.accession_number] = setup.packages[ACCESSION]
    async def add():
        await setup.db.filings.create_if_absent(anchor)
        await setup.db.filings.record_selection(anchor.accession_number, Decision('SELECT', ops.EARNINGS), NOW,
                                                policy_version='earnings-acquisition-v5')
    run(add())
    setup.history.append((later, ('2.02',)))
    plan = setup.plan()
    assert LATER not in {e['accession'] for e in plan['entries']}
    assert {'ticker': 'AAPL', 'accession': LATER, 'reason': 'left_to_live_service'} in plan['notes']


def test_filing_taken_by_the_service_after_preview_is_not_overwritten(setup):
    plan = setup.plan()
    run(setup.db.filings.create_if_absent(replace(old_filing(OLD, 91), company_name='Apple')))
    row = dict(setup.rows['filings'][(OLD,)])
    result, _ = setup.apply(plan)
    assert [f['accession'] for f in result['failed']] == [OLD] and setup.rows['filings'][(OLD,)] == row


def test_reasons_are_recorded_when_nothing_can_be_stored(setup):
    setup.packages[OLD] = setup.packages[OLD][:1]
    setup.errors['index', ACCESSION] = SECHTTPError(404, 'x')
    plan = setup.plan()
    assert plan['entries'] == []
    assert {n.get('accession'): n['reason'] for n in plan['notes']} == {
        ACCESSION: 'sec_SECHTTPError', OLD: 'no_ex_99_document', None: 'no_earnings_8_k'}
    setup.history.clear()
    assert {'ticker': 'AAPL', 'reason': 'no_earlier_earnings_8_k'} in setup.plan()['notes']


@pytest.mark.parametrize('status', [403, 429])
def test_refusal_by_sec_stops_the_run(setup, status):
    plan = setup.plan()
    setup.errors['letter.htm'] = setup.errors['index', ACCESSION] = SECHTTPError(status, 'x')
    with pytest.raises(SECHTTPError):
        setup.apply(plan)
    assert (OLD,) not in setup.rows['filings']
    with pytest.raises(SECHTTPError):
        setup.plan()


def test_one_failed_or_oversized_document_does_not_stop_the_rest(setup):
    plan = setup.plan()
    setup.errors.update({'letter.htm': SECHTTPError(404, 'x'), 'cover.htm': SECDocumentTooLarge('big')})
    result, audit = setup.apply(plan)
    assert [f['accession'] for f in result['failed']] == [ACCESSION]
    assert result['done'] == {'too_large': 1, 'stored': 1, 'filings': 1}
    assert [json.loads(line)['action'] for line in audit.read_text().splitlines()].count('failed') == 1


def test_changed_plan_rules_or_deployment_stop_before_writing(setup, tmp_path):
    plan, before = setup.plan(), snapshot(setup)
    for changed in ({**plan, 'policy': 'earnings-acquisition-v4'}, {**plan, 'bucket': 'other'}):
        with pytest.raises(ValueError, match='preview again'):
            setup.apply(changed)
    def check(calls=[]):
        calls.append(1)
        if len(calls) > 1:
            raise ValueError('a deployment is in progress')
        return ENV
    with pytest.raises(ValueError, match='deployment'):
        setup.apply(plan, check=check)
    assert snapshot(setup) == before
    path = tmp_path / 'edited.json'
    path.write_text((tmp_path / 'plan-0.json').read_text().replace('letter.htm', 'other.htm'))
    with pytest.raises(ValueError, match='changed operator file'):
        ops.load(path, ops.FORMAT)


def test_unidentified_exhibit_images_are_not_followed(setup, monkeypatch):
    """The live path: a deck full of images must not fail or widen the filing."""
    from finbot_ingestion.ingestion import discovery_service
    inspected = []
    monkeypatch.setattr(discovery_service, 'supporting_images',
                        lambda filing, package, content: inspected.append(1) or {})
    setup.packages[LATER] = [('cover.htm', '8-K', 'Cover'), ('deck.htm', 'EX-99.1', 'Earnings presentation')]
    async def scenario():
        await setup.db.filings.create_if_absent(replace(old_filing(LATER, 1), company_name='Apple', discovered_at=NOW))
        await setup.service.process_filing(LATER)
        return await setup.db.filings.get_checkpoint(LATER)
    progress = run(scenario())
    assert progress.selected_artifact_ids == (LATER + '/cover.htm', LATER + '/deck.htm')
    assert progress.ready_published_at and len(inspected) == 1
    assert setup.rows['artifacts'][(LATER + '/deck.htm',)]['selection_reason'] == 'unidentified_exhibit'


def test_image_chosen_before_the_new_rules_is_still_accepted(setup):
    """Work already under way when the new version is deployed must finish."""
    from finbot_ingestion.domain.checkpoints import ArtifactCheckpoint, FilingCheckpoint
    image = make_artifact('chart.jpg')
    old = dict(selection_policy='earnings-acquisition-v4', selection_decision='SELECT', selection_checked_at=NOW)
    parent = FilingCheckpoint(accession_number=ACCESSION, enumeration_completed_at=NOW, enumerated_artifact_count=2,
        resolved_primary_document_name='Primary.htm', selection_reason=ops.EARNINGS,
        selected_artifact_ids=(ACCESSION + '/Primary.htm', image.artifact_id), **old)
    child = ArtifactCheckpoint(artifact_id=image.artifact_id, selection_reason='supporting_content_image', **old)
    assert run(setup.service.discovery.authorize_artifact(image, make_filing(), parent, child))


class Cloud:
    image = '123456789012.dkr.ecr.us-east-1.amazonaws.com/finbot-prod-ingestion@sha256:' + 'a' * 64
    def __init__(self, **env):
        self.env = {'AWS_REGION': 'us-east-1', 'COMPANIES_TABLE': 'finbot-prod-companies',
                    'FILINGS_TABLE': 'finbot-prod-filings', 'ARTIFACTS_TABLE': 'finbot-prod-artifacts', **ENV, **env}
        self.deployments, self.account = [{}], TARGET.account
    def get_caller_identity(self):
        return {'Account': self.account}
    def describe_services(self, **kwargs):
        return {'services': [{'taskDefinition': 't', 'deployments': self.deployments, 'runningCount': 1, 'desiredCount': 1}]}
    def describe_task_definition(self, **kwargs):
        return {'taskDefinition': {'containerDefinitions': [{'name': 'ingestion', 'image': self.image,
            'environment': [{'name': k, 'value': v} for k, v in self.env.items()]}]}}


def test_deployment_check_reads_settings_and_pins_the_image():
    cloud = Cloud()
    assert ops.deployment(cloud, cloud, TARGET)['ARTIFACT_BUCKET'] == BUCKET
    assert ops.deployment(cloud, cloud, TARGET, image=cloud.image)
    with pytest.raises(ValueError, match='verified'):
        ops.deployment(cloud, cloud, TARGET, image=cloud.image[:-1] + 'b')
    cloud.deployments = [{}, {}]
    with pytest.raises(ValueError, match='in progress'):
        ops.deployment(cloud, cloud, TARGET, image=cloud.image)
    cloud.account = '999999999999'
    with pytest.raises(ValueError, match='account'):
        ops.deployment(cloud, cloud, TARGET)
    other = Cloud(FILINGS_TABLE='elsewhere')
    with pytest.raises(ValueError, match='environment'):
        ops.deployment(other, other, TARGET)


@pytest.mark.parametrize('args', [['preview'], ['preview', '--output', 'x', '--execute'],
                                  ['apply', '--plan', 'p', '--audit', 'a', '--image', 'i']])
def test_commands_need_explicit_options(args, monkeypatch, capsys):
    monkeypatch.setattr(ops.boto3, 'Session', lambda **kwargs: pytest.fail('no client expected'))
    assert ops.main([args[0], '--account', TARGET.account, *args[1:]]) == 1
    assert 'ValueError' in capsys.readouterr().out
