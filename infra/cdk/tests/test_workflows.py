"""Guard exact image transfer, one coordinator and main/environment boundaries."""
from pathlib import Path
import json
import re
import yaml

ROOT = Path(__file__).resolve().parents[3]


def workflows():
    return {p.stem:yaml.load(p.read_text(),Loader=yaml.BaseLoader) for p in (ROOT/'.github/workflows').glob('*.yml')}


def test_ci_and_delivery_workflow_contracts():
    all_=workflows();ci=all_['ci'];infra=all_['infra']
    assert set(all_)=={'ci','infra','rollback','qualify-application'}
    assert ci['on']['push']['branches']==['main'] and 'pull_request' in ci['on']
    assert ci['permissions']=={'contents':'read'}
    validate=ci['jobs']['validate']
    assert 'environment' not in validate and 'permissions' not in validate
    assert validate['runs-on']=='ubuntu-24.04-arm'
    commands='\n'.join(s.get('run','') for s in validate['steps'])
    assert commands.count('docker build')==1
    assert commands.index('test_container_lifecycle.py') < commands.index('docker save') < commands.index('scripts.image_manifest')
    assert '--no-lookups' in commands and 'check_heartbeat_volume.py' in commands
    job=ci['jobs']['delivery']
    assert job['needs']=='validate' and job['uses']=='./.github/workflows/infra.yml'
    assert job['with']['ci_artifact']=='${{ needs.validate.outputs.image_artifact }}'
    assert "FILINGS_DELIVERY_V2_ENABLED == 'true'" in job['if'] and "FINBOT_DELIVERY_ENABLED == 'true'" in job['if']
    assert "github.event_name == 'push'" in job['if'] and "github.ref == 'refs/heads/main'" in job['if']
    assert 'concurrency' not in ci and 'concurrency' not in all_['rollback']
    assert infra['concurrency']=={'group':'finbot-ingestion-production-delivery','cancel-in-progress':'false'}
    assert 'workflow_call' in infra['on'] and 'workflow_dispatch' in infra['on']
    assert infra['jobs']['prepare']['environment']=='production-plan'
    assert infra['jobs']['apply']['environment']=='${{ needs.prepare.outputs.environment }}'
    assert 'needs.prepare.outputs.route' in infra['jobs']['apply']['if']
    for workflow in all_.values():
        assert 'pull_request_target' not in workflow['on'] and 'workflow_run' not in workflow['on']
        for job in workflow['jobs'].values():
            assert 'concurrency' not in job
            for step in job.get('steps',[]):
                if 'uses' in step:
                    assert re.fullmatch(r'[\w-]+/[\w-]+@[0-9a-f]{40}',step['uses'])
                assert 'cdk deploy' not in step.get('run','') and 'docker build' not in step.get('run','') if job!=validate else True
                assert not step.get('uses','').startswith('actions/upload-artifact@') or job==validate
    publish=infra['jobs']['publish']
    downloaded=next(s for s in publish['steps'] if s.get('uses','').startswith('actions/download-artifact@'))
    assert 'steps.select.outputs.run_id' in downloaded['with']['name'] and 'steps.select.outputs.run_attempt' in downloaded['with']['name']
    assert downloaded['with']['path']=='${{ runner.temp }}/tested-image'
    assert all('FINBOT_BASELINE_TASK_DEFINITION' not in json.dumps(w) for w in all_.values())
    assert all('image_digest' not in w.get('on',{}).get('workflow_dispatch',{}).get('inputs',{}) for w in all_.values())
    assert all('secrets.' not in json.dumps(step) for step in validate['steps'])


def test_production_retains_main_and_no_admin_bypass():
    environment=json.loads((ROOT/'infra/github/production-environment.json').read_text())
    assert environment['reviewers']==[] and environment['can_admins_bypass'] is False
    assert environment['deployment_branch_policy']=={'protected_branches':False,'custom_branch_policies':True}
    assert json.loads((ROOT/'infra/github/production-branch-policy.json').read_text())=={'name':'main','type':'branch'}
    assert 'BASELINE_TASK_DEFINITION' not in (ROOT/'infra/github/production-variables.env').read_text()

def test_workflow_gates_and_secret_context():
    from pathlib import Path
    import yaml
    path = ROOT/'.github/workflows/qualify-application.yml'
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    assert set(workflow['on']) == {'workflow_dispatch'}
    assert workflow['concurrency'] == {'group':'finbot-ingestion-production-delivery', 'cancel-in-progress':'false'}
    assert workflow['jobs']['owner-review']['environment'] == 'production-infrastructure'
    job = workflow['jobs']['qualify']
    assert job['needs'] == 'owner-review' and job['environment'] == 'production'
    assert job['steps'][-1]['env'] == {'GH_TOKEN':'${{ github.token }}', 'FILINGS_BINDINGS_JSON':'${{ secrets.FILINGS_BINDINGS_JSON }}'}
