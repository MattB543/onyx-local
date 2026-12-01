"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import type { Route } from "next";
import { setupGoogleCalendarOAuth } from "@/lib/googleCalendar";
import { DOCS_ADMINS_PATH } from "@/lib/constants";
import { Button, InputSingleUpload, Text } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { markdown } from "@opal/utils";
import { parseOauthAppCredentialJson } from "@/lib/credentials/utils";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";

/**
 * Fork: the OAuth tab of a Google Calendar account, the counterpart of
 * upstream's `form/google/GoogleOAuthSetup` for Gmail and Drive. Upload the
 * OAuth app JSON, then sign in with Google; the sign-in saves the account
 * itself and returns to the page. Only a global connector manager can do it,
 * as every endpoint behind it enforces. Copy is English-only like the rest of
 * the fork UI (see the fork override in web/.oxlintrc.json).
 */
export function GoogleCalendarOAuthSetup() {
  const router = useRouter();
  const { isGlobalHolder } = usePermissionAuthority(
    Permission.MANAGE_CONNECTORS
  );
  const [isAuthenticating, setIsAuthenticating] = useState(false);
  const [oauthAppCredential, setOauthAppCredential] = useState<Record<
    string,
    unknown
  > | null>(null);

  if (!isGlobalHolder) return null;

  async function authenticate() {
    if (!oauthAppCredential) return;
    setIsAuthenticating(true);
    try {
      const [authUrl, errorMsg] = await setupGoogleCalendarOAuth({
        isAdmin: true,
        name: "OAuth (uploaded)",
        appCredential: oauthAppCredential,
      });
      if (authUrl) {
        router.push(authUrl as Route);
      } else {
        toast.error(errorMsg);
        setIsAuthenticating(false);
      }
    } catch (error) {
      toast.error(`Failed to authenticate with Google Calendar - ${error}`);
      setIsAuthenticating(false);
    }
  }

  return (
    <Section alignItems="stretch" gap={4}>
      <Text as="p" font="secondary-body" color="text-03">
        {markdown(
          `Upload the OAuth app JSON from Google Cloud Console ([setup instructions](${DOCS_ADMINS_PATH}/connectors/official/google_calendar/overview)), then authenticate with the Google account whose Calendar you want to index.`
        )}
      </Text>
      <InputSingleUpload
        accept="application/json,.json"
        placeholder="Upload or paste your OAuth app JSON"
        setValue={(value) => {
          setOauthAppCredential(
            value ? parseOauthAppCredentialJson(value) : null
          );
        }}
      />
      <Section flexDirection="row" justifyContent="end">
        <Button
          disabled={!oauthAppCredential || isAuthenticating}
          onClick={() => void authenticate()}
        >
          {isAuthenticating
            ? "Authenticating..."
            : "Authenticate with Google Calendar"}
        </Button>
      </Section>
    </Section>
  );
}
