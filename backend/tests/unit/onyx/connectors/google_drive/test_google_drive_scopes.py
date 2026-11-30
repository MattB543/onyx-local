from onyx.configs.constants import DocumentSource
from onyx.connectors.google_utils.shared_constants import (
    GOOGLE_FAMILY_SCOPES,
    GOOGLE_SCOPES,
)


def test_google_drive_scopes_include_read_and_write_permissions() -> None:
    drive_scopes = GOOGLE_SCOPES[DocumentSource.GOOGLE_DRIVE]

    assert "https://www.googleapis.com/auth/drive.readonly" in drive_scopes
    assert "https://www.googleapis.com/auth/drive.metadata.readonly" in drive_scopes
    assert "https://www.googleapis.com/auth/drive.file" in drive_scopes
    assert "https://www.googleapis.com/auth/documents" in drive_scopes


def test_google_family_scopes_cover_gmail_and_drive_but_not_calendar() -> None:
    """A credential shared by Gmail and Drive asks for both sources' scopes.
    Google Calendar (fork) is not in that family, so its scope stays out."""
    family_scopes = set(GOOGLE_FAMILY_SCOPES)

    assert set(GOOGLE_SCOPES[DocumentSource.GMAIL]) <= family_scopes
    assert set(GOOGLE_SCOPES[DocumentSource.GOOGLE_DRIVE]) <= family_scopes
    assert family_scopes.isdisjoint(GOOGLE_SCOPES[DocumentSource.GOOGLE_CALENDAR])
