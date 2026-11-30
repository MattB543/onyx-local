"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { ChangeEvent, useCallback, useEffect, useMemo, useState } from "react";

import {
  CrmContactStage,
  CrmTag,
  exportCrmContacts,
  listCrmTags,
} from "@/app/app/crm/crmService";
import useShareableUsers from "@/hooks/useShareableUsers";
import { SettingsLayouts } from "@opal/layouts";
import { useCrmContactPrincipals } from "@/lib/hooks/useCrmContactPrincipals";
import { useCrmContacts } from "@/lib/hooks/useCrmContacts";
import { useCrmOrganization } from "@/lib/hooks/useCrmOrganization";
import { useCrmOrganizations } from "@/lib/hooks/useCrmOrganizations";
import { useCrmSettings } from "@/lib/hooks/useCrmSettings";
import { useUser } from "@/providers/UserProvider";
import {
  Button,
  EmptyMessageCard,
  InputSingleComboBox,
  InputTypeIn,
  Popover,
  type SelectOption,
} from "@opal/components";
import Card from "@/refresh-components/cards/Card";
import InputMultiSelect, {
  MultiSelectChips,
} from "@/refresh-components/inputs/InputMultiSelect";
import InputSelect from "@/refresh-components/inputs/InputSelect";
import { PageSelector } from "@/components/PageSelector";
import Text from "@/refresh-components/texts/Text";
import ContactAvatar from "@/views/crm/components/ContactAvatar";
import ContactRoleLine from "@/views/crm/components/ContactRoleLine";
import CreateContactModal from "@/views/crm/components/CreateContactModal";
import ImportCsvModal from "@/views/crm/components/ImportCsvModal";
import OfficeActivitySummary from "@/views/crm/components/OfficeActivitySummary";
import { formatRelativeDate } from "@/views/crm/components/crmDateUtils";
import StatusBadge from "@/views/crm/components/StatusBadge";
import CrmDateRangeFilter, {
  CrmDateRangeValue,
  dateRangeToParams,
} from "@/views/crm/components/CrmDateRangeFilter";
import CrmNav from "@/views/crm/CrmNav";
import {
  CRM_SORT_OPTIONS,
  CrmSortValue,
  DEFAULT_CRM_CATEGORY_SUGGESTIONS,
  DEFAULT_CRM_SORT_VALUE,
  DEFAULT_CRM_STAGE_OPTIONS,
  formatCrmLabel,
  sortValueToParams,
} from "@/views/crm/crmOptions";

import {
  SvgDownload,
  SvgMoreHorizontal,
  SvgPlusCircle,
  SvgUploadCloud,
  SvgUser,
} from "@opal/icons";
import { cn } from "@opal/utils";
import CopyEmailButton from "@/views/crm/components/CopyEmailButton";
import { Section } from "@/layouts/general-layouts";

const PAGE_SIZE = 25;

export default function CrmContactsPage() {
  const searchParams = useSearchParams();
  const organizationIdFilter = searchParams.get("organization_id") ?? undefined;
  const principalContactIdFilter =
    searchParams.get("principal_contact_id") ?? undefined;
  const { user, isAdmin } = useUser();
  const { crmSettings } = useCrmSettings();
  const { data: usersData } = useShareableUsers({ includeApiKeys: false });
  const stageOptions = useMemo(
    () =>
      crmSettings?.contact_stage_options?.length
        ? crmSettings.contact_stage_options
        : DEFAULT_CRM_STAGE_OPTIONS,
    [crmSettings?.contact_stage_options]
  );
  const categoryOptions = useMemo(
    () =>
      crmSettings?.contact_category_suggestions?.length
        ? crmSettings.contact_category_suggestions
        : DEFAULT_CRM_CATEGORY_SUGGESTIONS,
    [crmSettings?.contact_category_suggestions]
  );

  const [searchText, setSearchText] = useState("");
  const [statusFilter, setStatusFilter] = useState<CrmContactStage | "all">(
    "all"
  );
  const [categoryFilter, setCategoryFilter] = useState<string>("all");
  const [ownerFilter, setOwnerFilter] = useState<string>("all");
  const [orgFilterId, setOrgFilterId] = useState<string | undefined>(undefined);
  // Seeded from ?principal= so contact detail pages can link to the filter.
  const [principalFilter, setPrincipalFilter] = useState<string | undefined>(
    () => searchParams.get("principal") || undefined
  );
  const [tagFilterIds, setTagFilterIds] = useState<string[]>([]);
  const [dateRange, setDateRange] = useState<CrmDateRangeValue>({
    field: "created",
    from: null,
    to: null,
  });
  const [sortValue, setSortValue] = useState<CrmSortValue>(
    DEFAULT_CRM_SORT_VALUE
  );
  const [allTags, setAllTags] = useState<CrmTag[]>([]);
  const [pageNum, setPageNum] = useState(0);
  const [createModalOpen, setCreateModalOpen] = useState(false);
  const [importModalOpen, setImportModalOpen] = useState(false);
  const [morePopoverOpen, setMorePopoverOpen] = useState(false);
  const [exporting, setExporting] = useState(false);

  const handleExport = useCallback(async () => {
    setExporting(true);
    try {
      await exportCrmContacts();
    } catch (err) {
      console.error("Failed to export contacts:", err);
    } finally {
      setExporting(false);
    }
  }, []);

  useEffect(() => {
    void listCrmTags({ page_size: 100 })
      .then((r) => setAllTags(r.items))
      .catch(() => {});
  }, []);

  const tagOptions = useMemo(
    () => allTags.map((t) => ({ value: t.id, label: t.name })),
    [allTags]
  );

  const { organizations: orgLookup } = useCrmOrganizations({
    pageNum: 0,
    pageSize: 150,
  });
  const selectedOrganizationId = organizationIdFilter ?? orgFilterId;
  const { organization: selectedOrganization } = useCrmOrganization(
    selectedOrganizationId ?? null
  );
  const orgNameById = useMemo(
    () => new Map(orgLookup.map((o) => [o.id, o.name])),
    [orgLookup]
  );
  const orgOptions = useMemo<SelectOption[]>(
    () => orgLookup.map((o) => ({ value: o.id, title: o.name })),
    [orgLookup]
  );

  const { principalOptions } = useCrmContactPrincipals();

  const ownerOptions = useMemo(
    () =>
      (usersData || [])
        .filter((candidate) => candidate.id !== user?.id)
        .map((candidate) => ({
          value: candidate.id,
          label: candidate.email,
        })),
    [usersData, user?.id]
  );
  const ownerFilterId =
    ownerFilter === "all"
      ? undefined
      : ownerFilter === "me"
        ? user?.id
        : ownerFilter;

  const { sortBy, sortDir } = sortValueToParams(sortValue);
  const dateParams = dateRangeToParams(dateRange);

  const { contacts, totalItems, isLoading, error, refreshContacts } =
    useCrmContacts({
      q: searchText || undefined,
      status: statusFilter === "all" ? undefined : statusFilter,
      category: categoryFilter === "all" ? undefined : categoryFilter,
      organizationId: organizationIdFilter ?? orgFilterId,
      principal: principalFilter,
      principalContactId: principalContactIdFilter,
      ownerIds: ownerFilterId ? [ownerFilterId] : undefined,
      tagIds: tagFilterIds.length ? tagFilterIds : undefined,
      createdAfter: dateParams.created_after,
      createdBefore: dateParams.created_before,
      updatedAfter: dateParams.updated_after,
      updatedBefore: dateParams.updated_before,
      sortBy,
      sortDir,
      pageNum,
      pageSize: PAGE_SIZE,
    });

  const totalPages = useMemo(
    () => Math.max(1, Math.ceil(totalItems / PAGE_SIZE)),
    [totalItems]
  );

  // The filters that "Clear filters" resets. The URL-driven filters have
  // their own banner link, so they do not enable the button.
  const hasClearableFilters = useMemo(
    () =>
      Boolean(searchText) ||
      statusFilter !== "all" ||
      categoryFilter !== "all" ||
      ownerFilter !== "all" ||
      (Boolean(orgFilterId) && !organizationIdFilter) ||
      Boolean(principalFilter) ||
      tagFilterIds.length > 0 ||
      Boolean(dateRange.from) ||
      Boolean(dateRange.to),
    [
      searchText,
      statusFilter,
      categoryFilter,
      ownerFilter,
      orgFilterId,
      organizationIdFilter,
      principalFilter,
      tagFilterIds,
      dateRange,
    ]
  );

  const hasActiveFilters =
    hasClearableFilters ||
    Boolean(orgFilterId) ||
    Boolean(organizationIdFilter) ||
    Boolean(principalContactIdFilter);

  const handleClearFilters = useCallback(() => {
    setSearchText("");
    setStatusFilter("all");
    setCategoryFilter("all");
    setOwnerFilter("all");
    // Do NOT clear organizationIdFilter (URL-driven, has its own banner link).
    if (!organizationIdFilter) {
      setOrgFilterId(undefined);
    }
    setPrincipalFilter(undefined);
    setTagFilterIds([]);
    setDateRange({ field: "created", from: null, to: null });
    setSortValue(DEFAULT_CRM_SORT_VALUE);
    setPageNum(0);
  }, [organizationIdFilter]);

  const emptyDescription = hasActiveFilters
    ? "Try adjusting filters or search terms."
    : "Create your first contact to get started.";

  return (
    <>
      <SettingsLayouts.Root width="lg">
        <SettingsLayouts.Header
          icon={SvgUser}
          title="CRM"
          description="Manage contacts and organizations."
        >
          <CrmNav
            rightContent={
              <div className="flex items-center gap-2">
                <Popover
                  open={morePopoverOpen}
                  onOpenChange={setMorePopoverOpen}
                >
                  <Popover.Trigger asChild>
                    <Button
                      prominence="secondary"
                      icon={({ className, style }) => (
                        // Opal's iconWrapper supplies the sizing/colour through
                        // className+style; only the 90 degree rotation is ours.
                        <SvgMoreHorizontal
                          className={cn(className, "rotate-90")}
                          style={style}
                        />
                      )}
                    />
                  </Popover.Trigger>
                  <Popover.Content align="end">
                    <Section gap={2} alignItems="stretch">
                      <Button
                        prominence="tertiary"
                        size="md"
                        icon={SvgDownload}
                        onClick={() => {
                          setMorePopoverOpen(false);
                          handleExport();
                        }}
                        disabled={exporting}
                      >
                        {exporting ? "Exporting..." : "Export Contacts"}
                      </Button>
                      {isAdmin && (
                        <Button
                          prominence="tertiary"
                          size="md"
                          icon={SvgUploadCloud}
                          onClick={() => {
                            setMorePopoverOpen(false);
                            setImportModalOpen(true);
                          }}
                        >
                          Import CSV
                        </Button>
                      )}
                    </Section>
                  </Popover.Content>
                </Popover>
                <Button
                  variant="action"
                  icon={SvgPlusCircle}
                  onClick={() => setCreateModalOpen(true)}
                >
                  New Contact
                </Button>
              </div>
            }
          />
        </SettingsLayouts.Header>

        <SettingsLayouts.Body>
          {(organizationIdFilter || principalContactIdFilter) && (
            <Card variant="secondary">
              <div className="flex items-center justify-between gap-2">
                <Text as="p" secondaryBody text03 className="text-sm">
                  {principalContactIdFilter
                    ? "Showing the staff linked to the selected official."
                    : "Showing contacts linked to the selected organization."}
                </Text>
                <Button
                  variant="action"
                  prominence="tertiary"
                  size="md"
                  href="/app/crm/contacts"
                >
                  Clear Filter
                </Button>
              </div>
            </Card>
          )}

          {/* One container for every filter row, so the rows share one gap
              (the Body's gap-8 is for page sections). The container's width,
              not the viewport's, picks the layout because the docked sidebar
              narrows the page: stacked below @xl (a phone), rows from @xl,
              fixed column widths from @3xl. */}
          <div className="@container/crmfilters flex flex-col gap-2">
            <div className="grid grid-cols-1 gap-2 @xl/crmfilters:grid-cols-3 @3xl/crmfilters:grid-cols-[minmax(0,1fr)_240px_240px]">
              <InputTypeIn
                value={searchText}
                onChange={(event: ChangeEvent<HTMLInputElement>) => {
                  setSearchText(event.target.value);
                  setPageNum(0);
                }}
                placeholder="Search contacts"
                searchIcon
              />

              <InputSingleComboBox
                value={orgFilterId ?? ""}
                onChange={(e) => {
                  // Emptying the text clears the filter; re-picking the
                  // selected org in the dropdown also toggles it off ("").
                  if (!e.target.value && orgFilterId) {
                    setOrgFilterId(undefined);
                    setPageNum(0);
                  }
                }}
                onValueChange={(value) => {
                  setOrgFilterId(value || undefined);
                  setPageNum(0);
                }}
                options={orgOptions}
                placeholder="Filter by org"
                searchIcon
                isError={false}
                disabled={!!organizationIdFilter}
              />

              <InputSingleComboBox
                value={principalFilter ?? ""}
                onChange={(e) => {
                  // Emptying the text clears the filter; re-picking the
                  // selected principal also toggles it off ("").
                  if (!e.target.value && principalFilter) {
                    setPrincipalFilter(undefined);
                    setPageNum(0);
                  }
                }}
                onValueChange={(value) => {
                  setPrincipalFilter(value || undefined);
                  setPageNum(0);
                }}
                options={principalOptions}
                placeholder="Filter by principal"
                searchIcon
                // A ?principal= value can precede the option list (or match
                // no current contact); keep it without a closed-set error.
                isError={false}
              />
            </div>

            <div className="grid grid-cols-1 gap-2 @xl/crmfilters:grid-cols-2 @3xl/crmfilters:grid-cols-[180px_180px_180px_200px]">
              <div>
                <InputSelect
                  value={statusFilter}
                  onValueChange={(value) => {
                    setStatusFilter(value as CrmContactStage | "all");
                    setPageNum(0);
                  }}
                >
                  <InputSelect.Trigger placeholder="Filter by status" />
                  <InputSelect.Content>
                    <InputSelect.Item value="all">
                      All statuses
                    </InputSelect.Item>
                    {stageOptions.map((status) => (
                      <InputSelect.Item key={status} value={status}>
                        {formatCrmLabel(status)}
                      </InputSelect.Item>
                    ))}
                  </InputSelect.Content>
                </InputSelect>
              </div>

              <div>
                <InputSelect
                  value={categoryFilter}
                  onValueChange={(value) => {
                    setCategoryFilter(value);
                    setPageNum(0);
                  }}
                >
                  <InputSelect.Trigger placeholder="Filter by category" />
                  <InputSelect.Content>
                    <InputSelect.Item value="all">
                      All categories
                    </InputSelect.Item>
                    {categoryOptions.map((category) => (
                      <InputSelect.Item key={category} value={category}>
                        {formatCrmLabel(category)}
                      </InputSelect.Item>
                    ))}
                  </InputSelect.Content>
                </InputSelect>
              </div>

              <div>
                <InputSelect
                  value={ownerFilter}
                  onValueChange={(value) => {
                    setOwnerFilter(value);
                    setPageNum(0);
                  }}
                >
                  <InputSelect.Trigger placeholder="Filter by owner" />
                  <InputSelect.Content>
                    <InputSelect.Item value="all">All owners</InputSelect.Item>
                    <InputSelect.Item value="me">Me</InputSelect.Item>
                    {ownerOptions.map((owner) => (
                      <InputSelect.Item key={owner.value} value={owner.value}>
                        {owner.label}
                      </InputSelect.Item>
                    ))}
                  </InputSelect.Content>
                </InputSelect>
              </div>

              <div>
                <InputMultiSelect
                  value={tagFilterIds}
                  onChange={(ids) => {
                    setTagFilterIds(ids);
                    setPageNum(0);
                  }}
                  options={tagOptions}
                  placeholder="Filter by tags"
                  showChips={false}
                />
              </div>
            </div>

            <div className="flex flex-col gap-2 @xl/crmfilters:flex-row @xl/crmfilters:flex-wrap @xl/crmfilters:items-center">
              <div className="w-full @xl/crmfilters:w-[240px]">
                <CrmDateRangeFilter
                  value={dateRange}
                  onChange={(v) => {
                    setDateRange(v);
                    setPageNum(0);
                  }}
                />
              </div>

              <div className="w-full @xl/crmfilters:w-[180px]">
                <InputSelect
                  value={sortValue}
                  onValueChange={(value) => {
                    setSortValue(value as CrmSortValue);
                    setPageNum(0);
                  }}
                >
                  <InputSelect.Trigger placeholder="Sort" />
                  <InputSelect.Content>
                    {CRM_SORT_OPTIONS.map((option) => (
                      <InputSelect.Item key={option.value} value={option.value}>
                        {option.label}
                      </InputSelect.Item>
                    ))}
                  </InputSelect.Content>
                </InputSelect>
              </div>

              {/* Always rendered so the row does not shift when filters change. */}
              <Button
                variant="action"
                prominence="tertiary"
                size="md"
                onClick={handleClearFilters}
                disabled={!hasClearableFilters}
              >
                Clear filters
              </Button>

              <Text
                as="p"
                secondaryAction
                text03
                className="text-sm @xl/crmfilters:ms-auto"
              >
                {totalItems} total
              </Text>
            </div>

            <MultiSelectChips
              values={tagFilterIds}
              options={tagOptions}
              onRemove={(id) => {
                setTagFilterIds((ids) => ids.filter((tagId) => tagId !== id));
                setPageNum(0);
              }}
            />

            {/* Under the filters, not between the rows, so it does not
                split the filter bar. */}
            {principalFilter && (
              <OfficeActivitySummary principal={principalFilter} />
            )}
          </div>

          {error && (
            <Text as="p" secondaryBody className="text-sm text-status-error-03">
              Failed to load contacts.
            </Text>
          )}

          {isLoading ? (
            <Text as="p" secondaryBody text03 className="text-sm">
              Loading contacts...
            </Text>
          ) : contacts.length === 0 ? (
            <EmptyMessageCard
              sizePreset="main-ui"
              icon={SvgUser}
              title="No contacts found"
              description={emptyDescription}
            />
          ) : (
            <div className="flex flex-col gap-2">
              {contacts.map((contact) => {
                const orgName = contact.organization_id
                  ? contact.organization_name ||
                    orgNameById.get(contact.organization_id) ||
                    "Linked organization"
                  : null;

                return (
                  <Link
                    key={contact.id}
                    href={`/app/crm/contacts/${contact.id}`}
                    className="block"
                  >
                    <Card
                      variant="secondary"
                      className="[&>div]:items-stretch transition-colors hover:bg-background-tint-02"
                    >
                      <div className="flex w-full items-start gap-3">
                        <div className="self-center">
                          <ContactAvatar
                            firstName={contact.first_name}
                            lastName={contact.last_name}
                            size="lg"
                            profilePictureUrl={contact.profile_picture_url}
                          />
                        </div>
                        <div className="flex min-w-0 flex-1 flex-col gap-1">
                          <span className="text-base font-semibold text-text-05">
                            {contact.full_name || contact.email || "Contact"}
                          </span>
                          {contact.email ? (
                            <div className="flex items-center gap-1">
                              <span className="truncate text-sm text-text-04">
                                {contact.email}
                              </span>
                              <CopyEmailButton email={contact.email!} />
                            </div>
                          ) : (
                            <span className="text-sm text-text-03">
                              No email
                            </span>
                          )}
                          <ContactRoleLine
                            title={contact.title}
                            organizationName={orgName}
                            principal={contact.principal}
                          />
                        </div>
                        <div className="flex shrink-0 flex-col items-end gap-1">
                          <StatusBadge status={contact.status} />
                          <div className="flex flex-col items-end gap-0.5 text-sm text-text-03">
                            <span>
                              Created {formatRelativeDate(contact.created_at)}
                            </span>
                            <span>
                              Updated {formatRelativeDate(contact.updated_at)}
                            </span>
                          </div>
                        </div>
                      </div>
                    </Card>
                  </Link>
                );
              })}
            </div>
          )}

          {!isLoading && contacts.length > 0 && totalPages > 1 && (
            <PageSelector
              currentPage={pageNum + 1}
              totalPages={totalPages}
              onPageChange={(nextPage) => setPageNum(nextPage - 1)}
            />
          )}
        </SettingsLayouts.Body>
      </SettingsLayouts.Root>

      <CreateContactModal
        open={createModalOpen}
        onOpenChange={setCreateModalOpen}
        organizationId={selectedOrganizationId}
        organizationName={
          selectedOrganizationId
            ? orgNameById.get(selectedOrganizationId) ||
              selectedOrganization?.name
            : undefined
        }
        onSuccess={() => {
          setPageNum(0);
          void refreshContacts();
        }}
      />

      <ImportCsvModal
        open={importModalOpen}
        onOpenChange={setImportModalOpen}
        defaultEntityType="contacts"
        onSuccess={() => {
          setPageNum(0);
          void refreshContacts();
        }}
      />
    </>
  );
}
