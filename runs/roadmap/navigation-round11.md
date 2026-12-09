# Navigation round 11

## What changed

- Extraction now records bounded hidden navigation-menu metadata for collapsed, hover, and mega menus. `snapshot` and `find` expose those entries as non-dispatchable hierarchy evidence with `Parent > Child > Leaf` open paths and copyable `open` next calls; visible sidebar/top-nav links win duplicates.
- Destination navigation uses hidden hierarchy only as a guide to the deepest visible parent trigger. Parent links with hidden descendants are hovered first, with a click fallback for click-driven menus, so canonical leaves are reached through the site's own menu rather than guessed URLs.
- Extraction retains selected option text. Compact post-state receipts report combined sort dropdown state and grouped checked filter controls; compact open/act receipts include a small canonical navigation hint only when an observed nav link independently matches the current page.
- `done(check=true)` now blocks once when a search/non-canonical route has a matching canonical nav path, and validates claimed sort/filter state against the reported view state. Default done responses are unchanged.

## Verification

- `uv run --with pytest-xdist pytest -q -k "not live and not latency" -n 4`: 1687 passed, 72 skipped.
- `uv run pytest -q tests/test_relevance_latency.py`: 1 passed.
- New fixture coverage includes CSS hover menus, mega menus, duplicate sidebar/top-nav links, combined sort dropdowns, checked filters, canonical receipts, done-check blocking, and an end-to-end hover-menu navigation to a canonical leaf.

## Remaining risks

- Hidden-menu structure inference is heuristic for deeply nested or unusual markup, especially mega-menu columns that do not use nested lists or ARIA relationships.
- Canonical hints are conservative but can still identify an alternate nav route as canonical when a site intentionally exposes multiple equivalent category routes.

## Round 12 corrective update

- Nested-list hierarchy is now derived only from list/menu containers (`ul`/`ol`/`menu`, semantic menu panels, or ARIA-controlled panels). Item wrappers are never treated as levels; triggers come from the containing item or controlled-owner relationship, with tightly scoped column sibling lookup only for mega-menu heading links. This prevents sibling entries such as dental floss from being nested under toothbrushes.
- Hidden navigation collection is breadth-first by menu depth and retains up to 400 compact server-side entries, so large real catalogs do not exhaust the budget inside the first top-level category. Agent-visible output remains bounded by `find` top-k and snapshot budgets.
- Canonical hints are suppressed for ancestor routes, non-terminal breadcrumb matches, refined canonical routes with added query or path filter segments, and inexact heading suffixes. `done(check=true)` blocks canonical-navigation mismatches only for search-like URLs.
- `find` now marks hidden navigation matches with `hidden: true` while keeping the copyable open call compact.

## Round 12 verification

- Live read-only localhost:7770 check: `find("Headphones")` returned hidden path `Electronics > Headphones`; destination navigation landed on `/electronics/headphones.html`; that canonical page receipt had no canonical hint; `/catalogsearch/result/?q=headphones` did receive the Headphones canonical hint.
- Live nested-menu check: `find("Dental Floss")` returned `Beauty & Personal Care > Oral Care > Dental Floss & Picks`, correcting the sibling-nesting failure.
- Full non-live suite: 1694 passed, 72 skipped. Latency test: 1 passed. Open/snapshot growth in the live check stayed below 10% against the supplied base measurements.
