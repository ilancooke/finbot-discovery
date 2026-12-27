"""Fail closed on missing permission denials and post-activation qualification."""
from types import SimpleNamespace

from botocore.exceptions import ClientError
import pytest

from scripts.delivery_core import Blocked
from scripts.qualify_application import denied, qualify


@pytest.mark.parametrize('code', ['AccessDenied', 'AccessDeniedException', 'UnauthorizedOperation'])
def test_actual_access_denial_is_required(code):
    def request(**kwargs):
        raise ClientError({'Error': {'Code': code, 'Message': 'synthetic'}}, 'UpdateStack')
    denied(request, StackName='synthetic')


@pytest.mark.parametrize('code', ['ResourceNotFoundException', 'ValidationError', None])
def test_missing_resource_or_success_does_not_prove_denial(code):
    def request(**kwargs):
        if code:
            raise ClientError({'Error': {'Code': code, 'Message': 'synthetic'}}, 'UpdateStack')
    with pytest.raises((Blocked, ValueError)):
        denied(request, StackName='synthetic')


def test_qualification_cannot_run_after_activation(tmp_path):
    # No client access or production mutation may precede this guard.
    aws = SimpleNamespace(settings={'automatic_application_enabled': True})
    with pytest.raises(Blocked, match='qualification_after_activation'):
        qualify(aws, commit='a'*40, identifier='a'*40+'-123-1', directory=tmp_path)

