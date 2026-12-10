"""crm_search tells the model who a contact works for: title, organization and
principal (with the linked official's name), loaded in one batch, with empty
values and the rank left out."""

import json
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from onyx.db.crm import (
    CrmContactAffiliation,
    get_contact_affiliations,
    search_crm_entities,
)
from onyx.server.query_and_chat.streaming_models import CrmSearchToolDelta
from onyx.tools.tool_implementations.crm.crm_search_tool import CrmSearchTool
from tests.external_dependency_unit.crm.conftest import CrmRecords
from tests.unit.tools.payload_tool_harness import result_packet, run_tool

AFFILIATION_KEYS = {
    "title",
    "organization_name",
    "principal",
    "principal_contact_id",
    "principal_contact_name",
}


def test_get_contact_affiliations_loads_each_contact(
    db_session: Session, crm: CrmRecords
) -> None:
    org = crm.org()
    official = crm.contact(first_name="Sara", last_name="Official")
    staffer = crm.contact(
        title="Chief of Staff",
        organization_id=org.id,
        principal="Sara Official",
        principal_contact_id=official.id,
    )
    unlinked = crm.contact(principal="Rep. Someone Else")
    bare = crm.contact()

    affiliations = get_contact_affiliations(
        {staffer.id, unlinked.id, bare.id, uuid4()}, db_session
    )

    assert affiliations == {
        staffer.id: CrmContactAffiliation(
            title="Chief of Staff",
            organization_name=org.name,
            principal="Sara Official",
            principal_contact_id=official.id,
            principal_contact_name="Sara Official",
        ),
        unlinked.id: CrmContactAffiliation(
            title=None,
            organization_name=None,
            principal="Rep. Someone Else",
            principal_contact_id=None,
            principal_contact_name=None,
        ),
        bare.id: CrmContactAffiliation(
            title=None,
            organization_name=None,
            principal=None,
            principal_contact_id=None,
            principal_contact_name=None,
        ),
    }
    assert get_contact_affiliations(set(), db_session) == {}


def test_search_contacts_include_affiliation_without_rank(
    db_session: Session, crm: CrmRecords
) -> None:
    token = f"affil{uuid4().hex[:10]}"
    org = crm.org()
    official = crm.contact(first_name="Sara", last_name="Official")
    staffer = crm.contact(
        first_name=token,
        last_name="Staffer",
        title="Legislative Director",
        organization_id=org.id,
        principal="Sara Official",
        principal_contact_id=official.id,
    )
    bare = crm.contact(first_name=token, last_name="Bare", title="  ")
    interaction = crm.interaction(title=f"Meeting {token}")

    tool = CrmSearchTool(1, db_session)
    response = run_tool(tool, query=token)
    model_view: dict[str, Any] = json.loads(response.text)
    # The full payload is no longer stored separately: the UI shows, and the
    # chat saves, the payload that the renderer reads from the result text.
    shown_packet = result_packet(tool, response).obj
    assert isinstance(shown_packet, CrmSearchToolDelta)
    stored: dict[str, Any] = shown_packet.payload

    by_id = {row["entity_id"]: row for row in model_view["results"]}
    assert set(by_id) == {str(staffer.id), str(bare.id), str(interaction.id)}
    assert by_id[str(staffer.id)] | {"sort_at": None} == {
        "entity_type": "contact",
        "entity_id": str(staffer.id),
        "primary_text": f"{token} Staffer",
        "secondary_text": None,
        "sort_at": None,
        "title": "Legislative Director",
        "organization_name": org.name,
        "principal": "Sara Official",
        "principal_contact_id": str(official.id),
        "principal_contact_name": "Sara Official",
    }
    assert not AFFILIATION_KEYS & by_id[str(bare.id)].keys()
    assert not AFFILIATION_KEYS & by_id[str(interaction.id)].keys()
    for view in (model_view, stored):
        assert all("rank" not in row for row in view["results"])


def test_search_matches_contact_on_name_plus_organization(
    db_session: Session, crm: CrmRecords
) -> None:
    surname = f"Raman{uuid4().hex[:8]}"
    org_word = f"Northwind{uuid4().hex[:8]}"
    org = crm.org(name=f"{org_word} Analytics")
    at_org = crm.contact(first_name="Priya", last_name=surname, organization_id=org.id)
    no_org = crm.contact(first_name="Priya", last_name=surname)

    def contact_ids(query: str) -> set[str]:
        hits, total = search_crm_entities(
            db_session,
            query=query,
            entity_types=["contact"],
            page_num=0,
            page_size=25,
        )
        assert total == len(hits)
        return {hit.entity_id for hit in hits}

    # The email-to-CRM run searches with the name and the company together.
    # Before, this found nothing and the contact was created a second time.
    assert contact_ids(f"Priya {surname} {org_word} Analytics") == {str(at_org.id)}
    # The name alone still finds both. Another company's name finds neither.
    assert contact_ids(f"Priya {surname}") == {str(at_org.id), str(no_org.id)}
    assert contact_ids(f"Priya {surname} Otherco{uuid4().hex[:8]}") == set()
