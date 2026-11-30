import type { GoogleCalendarConfig } from "@/lib/connectors/types";
import { ValidSources } from "@/lib/connectors/types/source";
import { useAdminCredentials } from "@/lib/credentials/hooks";
import type {
  Credential,
  GoogleCalendarCredentialJson,
  GoogleCalendarServiceAccountCredentialJson,
} from "@/lib/credentials/types";

// Moved here from app/admin/connectors/[connector]/pages/utils/hooks.ts, which
// upstream folded into lib/connectors/{hooks,utils}.ts. Kept in this fork-owned
// file so the Calendar helpers do not sit in upstream modules.
export const googleCalendarConnectorNameBuilder = (
  _values: GoogleCalendarConfig
) => "GoogleCalendarConnector";

export const useGoogleCalendarCredentials = (connector: string) => {
  // Only the Google Calendar setup reads the admin list; other sources skip it.
  const { data: credentialsData } = useAdminCredentials({
    enabled: connector === ValidSources.GoogleCalendar,
  });

  const googleCalendarPublicCredential:
    | Credential<GoogleCalendarCredentialJson>
    | undefined = credentialsData?.find(
    (credential) =>
      credential.credential_json?.google_tokens &&
      credential.admin_public &&
      credential.source === connector
  );

  const googleCalendarServiceAccountCredential:
    | Credential<GoogleCalendarServiceAccountCredentialJson>
    | undefined = credentialsData?.find(
    (credential) =>
      credential.credential_json?.google_service_account_key &&
      credential.admin_public &&
      credential.source === connector
  );

  const liveGoogleCalendarCredential =
    googleCalendarPublicCredential || googleCalendarServiceAccountCredential;

  return {
    liveGoogleCalendarCredential,
  };
};

export const setupGoogleCalendarOAuth = async ({
  isAdmin,
  name,
  appCredential,
}: {
  isAdmin: boolean;
  name: string;
  // OAuth app ({"web": {...}}) to store on the credential.
  appCredential: Record<string, unknown>;
}): Promise<[string | null, string]> => {
  const credentialCreationResponse = await fetch("/api/manage/credential", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      admin_public: isAdmin,
      credential_json: { google_app_credential: appCredential },
      source: "google_calendar",
      name: name,
    }),
  });

  if (!credentialCreationResponse.ok) {
    return [
      null,
      `Failed to create credential - ${credentialCreationResponse.status}`,
    ];
  }

  const credential =
    (await credentialCreationResponse.json()) as Credential<Record<string, never>>;

  const authorizationUrlResponse = await fetch(
    `/api/manage/connector/google-calendar/authorize/${credential.id}`
  );
  if (!authorizationUrlResponse.ok) {
    return [
      null,
      `Failed to create credential - ${authorizationUrlResponse.status}`,
    ];
  }

  const authorizationUrlJson = (await authorizationUrlResponse.json()) as {
    auth_url: string;
  };

  return [authorizationUrlJson.auth_url, ""];
};
