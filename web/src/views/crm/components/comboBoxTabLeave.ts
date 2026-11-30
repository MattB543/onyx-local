import { useEffect, useRef } from "react";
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

/**
 * FORK-LOCAL (onyx-local). Calls `onEscape` when Escape is pressed with focus
 * inside `containerRef`.
 *
 * Since upstream #15525 an open Opal dropdown takes Escape in a capture-phase
 * listener on the window and stops the key there, so a React `onKeyDown` or
 * `onKeyDownCapture` on a wrapper never sees it. A capture listener on the
 * window itself still does (stopping propagation does not skip the other
 * listeners of the same target), with the list open or closed.
 */
export function useEscapeInside(
  containerRef: React.RefObject<HTMLElement | null>,
  onEscape: () => void
): void {
  const onEscapeRef = useRef(onEscape);
  useEffect(() => {
    onEscapeRef.current = onEscape;
  });

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      const target = event.target;
      if (target instanceof Node && containerRef.current?.contains(target)) {
        onEscapeRef.current();
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [containerRef]);
}
