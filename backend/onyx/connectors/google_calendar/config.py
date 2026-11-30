from onyx.connectors.connector_config import ConnectorConfig

DEFAULT_LOOKBACK_DAYS = 30
DEFAULT_LOOKAHEAD_DAYS = 365


class GoogleCalendarConnectorConfig(ConnectorConfig):
    calendar_ids: str | None = None
    lookback_days: int = DEFAULT_LOOKBACK_DAYS
    lookahead_days: int = DEFAULT_LOOKAHEAD_DAYS
    include_declined_events: bool = True
    include_event_descriptions: bool = True
    include_attendees: bool = True
