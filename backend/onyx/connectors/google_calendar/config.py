from typing import Annotated

from onyx.connectors.connector_config import ConnectorConfig
from onyx.connectors.field_policy import (
    FieldClass,
    FieldPolicy,
    ScopeInclude,
    ScopeOrdered,
    ScopeToggle,
)

DEFAULT_LOOKBACK_DAYS = 30
DEFAULT_LOOKAHEAD_DAYS = 365

_WINDOW_DAYS = FieldPolicy(
    FieldClass.SCOPE, scope=ScopeOrdered(widens_when_larger=True)
)
_BEHAVIOR = FieldPolicy(FieldClass.BEHAVIOR)


class GoogleCalendarConnectorConfig(ConnectorConfig):
    # Comma-separated calendar ids; empty reads every calendar the account lists.
    calendar_ids: Annotated[
        str | None,
        FieldPolicy(FieldClass.SCOPE, scope=ScopeInclude(empty_means_all=True)),
    ] = None
    lookback_days: Annotated[int, _WINDOW_DAYS] = DEFAULT_LOOKBACK_DAYS
    lookahead_days: Annotated[int, _WINDOW_DAYS] = DEFAULT_LOOKAHEAD_DAYS
    include_declined_events: Annotated[
        bool, FieldPolicy(FieldClass.SCOPE, scope=ScopeToggle(widens_when=True))
    ] = True
    # These two change the text and metadata of each event document.
    include_event_descriptions: Annotated[bool, _BEHAVIOR] = True
    include_attendees: Annotated[bool, _BEHAVIOR] = True
