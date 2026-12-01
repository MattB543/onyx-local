"use client";

import { Text } from "@opal/components";
import { useTranslations } from "next-intl";
import { useSettings } from "@/lib/settings/hooks";
import { DEFAULT_LOGO_SIZE_PX } from "@/lib/constants";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { SvgOnyxLogo, SvgOnyxLogoWordmark, SvgOnyxWordmark } from "@opal/logos";
import { IconProps } from "@opal/types";

export interface LogoProps extends IconProps {
  // Always render the real Onyx mark, ignoring the enterprise custom logo.
  // Used by Onyx-branded surfaces like Craft.
  onyxBranded?: boolean;
}

/**
 * The app mark alone: the uploaded custom logo when one is set, the Onyx
 * mark otherwise. Shaped like an Opal icon, so it fits any `icon` slot and
 * honours the size or style the slot passes.
 */
export function Logo({ size, className, style, onyxBranded }: LogoProps) {
  const t = useTranslations("common");
  const resolvedSize = size ?? DEFAULT_LOGO_SIZE_PX;
  const { logoUrl, whitelabel_name: whitelabelName } = useSettings();

  // Whitelabel override (fork): the mark is the name's initial, never the
  // Onyx icon. Checked before `onyxBranded`, as it was before the mark and the
  // brand block were split.
  if (whitelabelName) {
    return (
      <div
        className={cn(
          "flex items-center justify-center font-bold text-lg flex-shrink-0",
          className
        )}
        style={{ width: resolvedSize, height: resolvedSize, ...style }}
      >
        {whitelabelName.charAt(0)}
      </div>
    );
  }

  if (onyxBranded || !logoUrl) {
    return (
      <SvgOnyxLogo
        size={resolvedSize}
        className={cn("shrink-0", className)}
        style={style}
      />
    );
  }

  return (
    <div
      className={cn(
        "aspect-square rounded-full overflow-hidden relative shrink-0",
        className
      )}
      style={{ height: resolvedSize, ...style }}
    >
      <img
        alt={t("logo.image.alt")}
        src={logoUrl}
        className="object-cover object-center w-full h-full"
      />
    </div>
  );
}

export interface FoldableLogoProps extends LogoProps {
  folded?: boolean;
}

/**
 * The sidebar's brand block: the mark, and when unfolded the application
 * name and the "powered by" line beside it, per the enterprise display style.
 */
export function FoldableLogo({
  folded,
  size,
  className,
  onyxBranded,
}: FoldableLogoProps) {
  const t = useTranslations("common");
  const resolvedSize = size ?? DEFAULT_LOGO_SIZE_PX;
  const {
    enterprise,
    logoUrl,
    hide_onyx_branding,
    isLoading,
    whitelabel_name: whitelabelName,
  } = useSettings();
  const logoDisplayStyle = enterprise?.logo_display_style;
  const applicationName = enterprise?.application_name;

  // Whitelabel override (fork): show just the name text (its initial when
  // folded), no Onyx icon, application name or "powered by" line.
  if (whitelabelName) {
    return folded ? (
      <Logo size={resolvedSize} className={className} />
    ) : (
      <div className={cn("flex items-center", className)}>
        <Text
          maxLines={1}
          overflowTooltip
          as="p"
          textPosition="text-start"
          font="heading-section"
          color="text-05"
        >
          {whitelabelName}
        </Text>
      </div>
    );
  }

  if (onyxBranded) {
    return folded ? (
      <Logo onyxBranded size={resolvedSize} className={className} />
    ) : (
      <SvgOnyxLogoWordmark size={resolvedSize} className={className} />
    );
  }

  const logo = <Logo size={resolvedSize} className={className} />;

  const renderNameAndPoweredBy = (opts: {
    includeLogo: boolean;
    includeName: boolean;
  }) => {
    return (
      <div className="flex min-w-0 gap-2">
        {opts.includeLogo && logo}
        {!folded && (
          /* H3 text is 4px larger (28px) than the Logo icon (24px), so negative margin hack. */
          <div className="flex flex-1 flex-col -mt-0.5">
            {opts.includeName && (
              <Text
                maxLines={1}
                overflowTooltip
                as="p"
                textPosition="text-start"
                font="heading-section"
                color="text-05"
              >
                {applicationName ?? ""}
              </Text>
            )}
            {/* Wait for settings so a hidden tagline never flashes. */}
            {!isLoading && !hide_onyx_branding && (
              <Text font="secondary-body" color="text-03" maxLines={1}>
                {t("logo.poweredBy.label")}
              </Text>
            )}
          </div>
        )}
      </div>
    );
  };

  // No custom name: the Onyx wordmark beside the mark, which a custom logo
  // overrides.
  if (!applicationName) {
    if (folded) return <Logo size={resolvedSize} className={className} />;
    if (!logoUrl) {
      return <SvgOnyxLogoWordmark size={resolvedSize} className={className} />;
    }
    return (
      <Section
        flexDirection="row"
        alignItems="center"
        justifyContent="start"
        gap={2}
        width="fit"
        height="fit"
      >
        <Logo size={resolvedSize} className={className} />
        <SvgOnyxWordmark size={resolvedSize} />
      </Section>
    );
  }

  // A custom name, with the custom logo or the Onyx mark. The display style
  // can leave out either one.
  return renderNameAndPoweredBy({
    includeLogo: logoDisplayStyle !== "name_only",
    includeName: logoDisplayStyle !== "logo_only",
  });
}

/**
 * The sidebar's logo mark: the workspace's custom logo, or the Onyx mark.
 * Renders nothing when a workspace with a custom name shows the name only.
 */
export function SidebarLogoMark({ size }: { size: number }) {
  const { enterprise, whitelabel_name: whitelabelName } = useSettings();
  // Whitelabel override (fork): always the name's initial.
  if (whitelabelName) {
    return <Logo size={size} />;
  }
  if (
    enterprise?.application_name &&
    enterprise.logo_display_style === "name_only"
  ) {
    return null;
  }
  return <Logo size={size} />;
}

/**
 * The sidebar's wordmark, beside the mark: the custom name, which overrides
 * the Onyx wordmark, with the "Powered by" line unless Onyx branding is
 * hidden. Without a custom name, the Onyx wordmark.
 */
export function SidebarWordmark({ size }: { size: number }) {
  const t = useTranslations("common");
  const {
    enterprise,
    hide_onyx_branding,
    isLoading,
    whitelabel_name: whitelabelName,
  } = useSettings();
  const logoDisplayStyle = enterprise?.logo_display_style;
  const applicationName = enterprise?.application_name;

  // Whitelabel override (fork): the name alone, beside its initial (the mark
  // `Logo` renders); no Onyx wordmark, application name or "powered by" line.
  if (whitelabelName) {
    return (
      <Text
        maxLines={1}
        overflowTooltip
        as="p"
        textPosition="text-start"
        font="heading-section"
        color="text-05"
      >
        {whitelabelName}
      </Text>
    );
  }

  if (!applicationName) {
    return <SvgOnyxWordmark size={size} />;
  }

  return (
    /* The name's line is as tall as the 28px mark, so the two sit level; the
    "Powered by" line hangs below and never moves the name. */
    <Section
      flexDirection="column"
      alignItems="start"
      justifyContent="start"
      gap={0}
      height="fit"
      className="min-w-0 flex-1"
    >
      {logoDisplayStyle !== "logo_only" && (
        <Text
          maxLines={1}
          overflowTooltip
          as="p"
          textPosition="text-start"
          font="heading-section"
          color="text-05"
        >
          {applicationName}
        </Text>
      )}
      {/* Wait for settings so a hidden tagline never flashes. */}
      {!isLoading && !hide_onyx_branding && (
        <Text font="secondary-body" color="text-03" maxLines={1}>
          {t("logo.poweredBy.label")}
        </Text>
      )}
    </Section>
  );
}
