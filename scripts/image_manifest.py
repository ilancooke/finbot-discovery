"""Record the exact image tested by credential-free hosted ARM64 CI."""
import json
import os
from pathlib import Path
import subprocess
from scripts.delivery_core import COMPATIBILITY, REPOSITORY, file_sha256, image_digest, require


def main():
    require(os.environ['GITHUB_REPOSITORY'] == REPOSITORY, 'wrong_repository')
    actual = subprocess.check_output(['docker', 'image', 'inspect', 'finbot-ingestion:ci', '--format', '{{.Id}}'], text=True).strip()
    image_digest(actual)
    require(subprocess.check_output(['docker', 'image', 'inspect', 'finbot-ingestion:ci', '--format', '{{.Architecture}}'], text=True).strip() == 'arm64', 'wrong_architecture')
    require(not subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=normal'], text=True).strip(), 'dirty_build')
    directory = Path(os.environ['IMAGE_ARTIFACT_DIR'])
    manifest = dict(schema_version=1, artifact_origin="ci-build", repository=REPOSITORY, source_commit=os.environ['GITHUB_SHA'],
        run_id=os.environ['GITHUB_RUN_ID'], run_attempt=os.environ['GITHUB_RUN_ATTEMPT'], image_id=actual,
        tar_sha256=file_sha256(directory / 'ingestion-image.tar'), platform='linux/arm64',
        compatibility=COMPATIBILITY, runtime_checks='passed')
    (directory / 'image-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')


if __name__ == '__main__':
    main()
