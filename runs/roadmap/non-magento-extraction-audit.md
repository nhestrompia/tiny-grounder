# Non-Magento extraction audit

2026-12-08. This measures `dom.js` and `read_rows` at `18a5a1d`. No extractor changes or model runs are part of the audit.

## Sample and method

- `docker ps` showed no running GitLab, Postmill, or Map container. The local sample is zero. No container state changed.
- The repo's headless Playwright Chromium opened 15 public URLs, once per URL, in sequence. It waited at least three seconds between pages. All returned HTTP 200. No account was used. The viewport was 1280 by 800; images, video, and fonts were blocked.
- A separate DOM check counted rendered rows in the target, including rows below the fold. It excluded hidden rows and table headings, and counted only module entries in the Python module index. Where noted, the selector tested a supporting table or list, not the main listing. Three table selectors found no target; those pages are inconclusive.
- The check aligned source rows to collections using distinct, normalized row identities. It preferred exact cells, then whole-token phrases. For the best aligned collection, it compared critical field values and ran `read_rows(collection=<id>, scope="visible")` on the captured `Page`. It did not follow links, paginate, or use a query to hide unstructured rows.
- Tokens are estimates from `est_tokens`: compact JSON characters divided by 3.5, rounded up. DOM tokens describe the entire normalized `Page.elements` and `Page.collections`, including record defaults; they are not model input tokens. `read_rows` tokens describe the full compact tool reply for the target only.

## Results by page

| Public page and target | Segmented? | Rendered / aligned / returned rows | Critical field gaps and notes | DOM / `read_rows` tokens |
|---|---|---:|---|---:|
| [Solar System objects](https://en.wikipedia.org/wiki/List_of_gravitationally_rounded_objects_of_the_Solar_System), first table | Partial | 21 / 18 / 20 | Two unlabeled columns (`c1`, `c2`); a one-cell title occupies the other column label. Three source identities did not align. | 284,786 / 1,075 |
| [Natural satellites](https://en.wikipedia.org/wiki/List_of_natural_satellites), first summary table | Yes | 1 / 1 / 1 | Planet and count columns retained. This does not test the main satellite list. | 589,723 / 720 |
| [Chemical elements](https://en.wikipedia.org/wiki/List_of_chemical_elements), main table | Yes | 118 / 118 / 118 | Element, symbol, and atomic weight retained. A melting-point value and an electronegativity value did not align; no whole column was lost. | 146,904 / 6,101 |
| [Islands by area](https://en.wikipedia.org/wiki/List_of_islands_by_area), continental comparison | Yes | 4 / 4 / 4 | Area values retained under unit-only labels instead of the parent heading plus unit. This does not test the main island list. | 284,016 / 1,073 |
| [Python built-in types](https://docs.python.org/3.13/library/stdtypes.html), first operation table | Yes | 3 / 3 / 3 | Operation, result, and notes retained. | 149,111 / 566 |
| [Python OS](https://docs.python.org/3.13/library/os.html) | Inconclusive | - | No table matched the preselected selector. The audit did not sample an alternate list. | 185,113 / - |
| [Python argparse](https://docs.python.org/3.13/library/argparse.html) | Inconclusive | - | No table matched the preselected selector. The audit did not sample an alternate list. | 49,810 / - |
| [Python module index](https://docs.python.org/3.13/py-modindex.html), module table | Partial | 210 / 210 / 262 | Module and description retained as `c2` and `c3`; 52 extra rows were not module entries. | 67,069 / 8,691 |
| [SQLite datatypes](https://sqlite.org/datatype3.html), affinity table | Yes | 5 / 5 / 5 | Declared type, affinity, and rule retained. | 5,018 / 746 |
| [SQLite date functions](https://sqlite.org/lang_datefunc.html), first examples table | Yes | 3 / 3 / 3 | Both example columns retained as `c1` and `c2`. The source table has no column headings. | 8,903 / 624 |
| [MDN ARIA roles](https://developer.mozilla.org/en-US/docs/Web/Accessibility/ARIA/Reference/Roles), definitions | No | 90 / 0 / - | No collection for term and description pairs. | 45,994 / - |
| [MDN CSS reference](https://developer.mozilla.org/en-US/docs/Web/CSS/Reference), first main-content link list | No | 7 / 0 / - | No collection for the property links. This does not test all CSS reference sections. | 126,855 / - |
| [Population by country](https://en.wikipedia.org/wiki/List_of_countries_and_dependencies_by_population), largest table | Yes | 240 / 240 / 240 | Location, population, date, and source retained. | 289,052 / 7,251 |
| [Messier objects](https://en.wikipedia.org/wiki/List_of_Messier_objects), largest table | Yes | 110 / 110 / 110 | Object type, distance, and magnitude retained. Soft hyphens split several column IDs. Two catalog-number values did not align; images were outside the check. | 193,924 / 5,801 |
| [SQLite result codes](https://sqlite.org/rescode.html) | Inconclusive | - | No table matched the preselected selector. The audit did not sample an alternate list. | 39,197 / - |

## Failure categories

- **No collection for a simple list.** The two MDN targets had 97 rendered entries that could not be read as rows. Card detection does not scan `dl` containers, and its structure checks can reject lists of links.
- **Rows are present, but the schema is weak.** Three targets returned unnamed `cN` fields. One two-level table kept units without the parent heading. One table retained soft hyphens in generated field IDs. This sample did not produce `field-N` or generic `text` columns for those targets.
- **Table scaffolding and data are not always distinct.** The module index returned 52 non-entry rows. The Solar System table lost alignment for three source rows and used a title as a column header. Here, an alignment miss means the identity comparison did not find a row, not necessarily that all row text was lost.
- **The scope was static and small.** Ten of twelve measured targets had a collection, including two partial matches. Three selectors were inconclusive. These results do not establish coverage for authenticated pages, SPAs with virtualized lists, or local WebArena services.

## Top three deterministic fixes

1. Add semantic collection paths for `dl` term/description pairs and labeled `ul`, `ol`, and ARIA lists in main content. Filter navigation landmarks out. This gives both unsegmented targets a `read_rows` entry point.
2. Separate title, section, and spacer rows from data before table segmentation. Prefer `thead`, `scope`, and span geometry to the fraction of `th` cells. This addresses the 52 extra rows in the module index and the mixed title/data layout in the Solar System table.
3. Build field labels from full header paths and normalize Unicode format characters before generating IDs. Keep explicit unit labels with their parent heading. Where the source provides no name, mark the fallback as unlabeled instead of guessing. This makes column projection less dependent on `cN` and broken aliases.
