"use client";

import { ValidSources } from "@/lib/connectors/types/source";
import { GoogleCalendarOAuthSetup } from "@/views/admin/connectors/AddConnectorPage/form/gcalendar/GoogleCalendarOAuthSetup";
import { GoogleOAuthSetup } from "@/views/admin/connectors/AddConnectorPage/form/google/GoogleOAuthSetup";

interface OwnAccountSetupProps {
  source: ValidSources;
}

/**
 * The tab of an auth method that sets the account up on its own (`ownSetup`
 * in the source's credential spec).
 */
export default function OwnAccountSetup({ source }: OwnAccountSetupProps) {
  // Fork: Google Calendar signs in like Gmail and Drive, with its own copy.
  if (source === ValidSources.GoogleCalendar) {
    return <GoogleCalendarOAuthSetup />;
  }
  return source === ValidSources.GoogleDrive ||
    source === ValidSources.Gmail ? (
    <GoogleOAuthSetup source={source} />
  ) : null;
}
