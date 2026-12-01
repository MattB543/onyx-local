"""Fork: a Google Calendar service account typed into the connector form.

Upstream moved Gmail and Drive service accounts from an upload endpoint to a
typed account (`google_service_account_key` holds the key file's JSON text).
Calendar uses the same account spec but is outside the Google credential
family, so the key check has to name it.
"""

import json

import pytest

from onyx.configs.constants import DocumentSource
from onyx.connectors.credential_families import credential_family_for_source
from onyx.connectors.credential_family_base import CredentialFamily
from onyx.server.documents.draft_credentials import (
    validate_google_service_account_key,
)

_KEY: dict[str, str] = {
    "type": "service_account",
    "project_id": "project",
    "private_key_id": "key-id",
    "private_key": "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n",
    "client_email": "indexer@project.iam.gserviceaccount.com",
    "client_id": "123",
    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
    "token_uri": "https://oauth2.googleapis.com/token",
    "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
    "client_x509_cert_url": "https://www.googleapis.com/robot/v1/metadata/x509/x",
    "universe_domain": "googleapis.com",
}


def _credential_json(key: object) -> dict[str, object]:
    return {
        "google_primary_admin": "admin@example.com",
        "google_service_account_key": key,
        "authentication_method": "uploaded",
    }


def test_calendar_stays_outside_the_google_credential_family() -> None:
    assert (
        credential_family_for_source(DocumentSource.GOOGLE_CALENDAR)
        != CredentialFamily.GOOGLE
    )


def test_calendar_accepts_a_service_account_key() -> None:
    validate_google_service_account_key(
        DocumentSource.GOOGLE_CALENDAR, _credential_json(json.dumps(_KEY))
    )


def test_calendar_ignores_an_oauth_account() -> None:
    validate_google_service_account_key(
        DocumentSource.GOOGLE_CALENDAR, {"google_tokens": "{}"}
    )


@pytest.mark.parametrize(
    "key",
    [
        "not json",
        json.dumps({**_KEY, "type": "authorized_user"}),
        {"type": "service_account"},
    ],
)
def test_calendar_rejects_anything_else(key: object) -> None:
    with pytest.raises(ValueError):
        validate_google_service_account_key(
            DocumentSource.GOOGLE_CALENDAR, _credential_json(key)
        )
