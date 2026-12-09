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
