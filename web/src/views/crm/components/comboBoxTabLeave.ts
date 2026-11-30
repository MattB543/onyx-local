import type React from "react";

/**
 * FORK-LOCAL (onyx-local). Since upstream #15115, Tab inside an open Opal
 * dropdown walks its rows instead of leaving the field. The CRM draft pickers
 * (`CrmCategoryField`, `PrincipalPicker`) are form fields whose contract is
 * "leaving the field commits the typed draft", so for them Tab keeps its form
 * meaning.
 *
 * Call this from the wrapper's `onKeyDownCapture`. When it returns true, the
 * Tab was kept from the dropdown: focus moves on as in any form, and the
 * caller's blur handler must close the list (the dropdown only closes itself
 * on a pick, Escape or an outside click) as well as commit the draft.
 */
export function releaseTabFromOpenList(
  event: React.KeyboardEvent<HTMLElement>
): boolean {
  if (event.key !== "Tab" || event.altKey || event.ctrlKey || event.metaKey) {
    return false;
  }
  const target = event.target;
  if (
    !(target instanceof HTMLInputElement) ||
    target.getAttribute("aria-expanded") !== "true"
  ) {
    return false;
  }
  event.stopPropagation();
  return true;
}
