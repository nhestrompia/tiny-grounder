# explore128 complete error replay

Every logged grounder error call is replayed through the current server with zero agent quota. `act` rows use the round-4 controlled same-identity target adapter. Other rows use a static broad-column fixture because the historical WebArena DOM was not persisted; those rows prove input normalization and envelope shape, not historical page-data correctness. `open` rows are classified as interpreted once view parsing succeeds, even though fixture navigation has no real destination.

- Rows replayed: **141**
- Classification totals: **{'now-interpreted': 125, 'now-succeeds': 6, 'helpful-error-with-copyable-fix': 6, 'helpful-error-with-options': 4}**

| original error | now-succeeds | now-interpreted | helpful-copyable | helpful-options | still-dead-end |
|---|---:|---:|---:|---:|---:|
| act browser_error | 0 | 6 | 0 | 0 | 0 |
| act call_budget_exceeded | 0 | 0 | 0 | 1 | 0 |
| act invalid_argument | 0 | 30 | 0 | 0 | 0 |
| act modal_blocked | 0 | 1 | 0 | 0 | 0 |
| act stale_ref | 0 | 1 | 0 | 0 | 0 |
| act stale_revision | 2 | 31 | 0 | 0 | 0 |
| act unsupported | 0 | 5 | 0 | 1 | 0 |
| act wrong_role | 0 | 3 | 0 | 0 | 0 |
| done invalid_result | 0 | 4 | 6 | 0 | 0 |
| open invalid_argument | 0 | 3 | 0 | 0 | 0 |
| read_rows invalid_argument | 0 | 3 | 0 | 0 | 0 |
| read_rows invalid_query | 0 | 3 | 0 | 2 | 0 |
| read_rows not_actionable | 0 | 3 | 0 | 0 | 0 |
| read_rows unknown_collection | 0 | 18 | 0 | 0 | 0 |
| read_rows unknown_column | 1 | 14 | 0 | 0 | 0 |
| snapshot unknown_root | 3 | 0 | 0 | 0 | 0 |

| location | original | current classification | current code | detail |
|---|---|---|---|---|
| haiku wa-213 call 7 | done invalid_result | now-interpreted |  |  |
| haiku wa-238 call 4 | act invalid_argument | now-interpreted |  |  |
| haiku wa-238 call 6 | act stale_revision | now-interpreted |  |  |
| haiku wa-238 call 9 | read_rows unknown_column | now-interpreted |  |  |
| haiku wa-238 call 10 | read_rows unknown_collection | now-interpreted |  |  |
| haiku wa-238 call 12 | act invalid_argument | now-interpreted |  |  |
| haiku wa-238 call 14 | act stale_revision | now-interpreted |  |  |
| haiku wa-238 call 19 | act stale_revision | now-interpreted |  |  |
| haiku wa-238 call 23 | read_rows unknown_collection | now-interpreted |  |  |
| haiku wa-238 call 28 | read_rows unknown_collection | now-interpreted |  |  |
| haiku wa-238 call 29 | snapshot unknown_root | now-succeeds |  |  |
| haiku wa-238 call 35 | snapshot unknown_root | now-succeeds |  |  |
| haiku wa-238 call 39 | done invalid_result | helpful-error-with-copyable-fix | invalid_result | the typed answer does not satisfy the task schema: $.retrieved_data must be of type null |
| haiku wa-24 call 4 | read_rows unknown_column | now-interpreted |  |  |
| haiku wa-24 call 6 | read_rows not_actionable | now-interpreted |  |  |
| haiku wa-24 call 8 | done invalid_result | helpful-error-with-copyable-fix | invalid_result | the typed answer does not satisfy the task schema: $.retrieved_data must be of type null |
| haiku wa-273 call 1 | open invalid_argument | now-interpreted |  |  |
| haiku wa-273 call 12 | read_rows unknown_column | now-interpreted |  |  |
| haiku wa-273 call 14 | open invalid_argument | now-interpreted |  |  |
| haiku wa-275 call 3 | act stale_revision | now-interpreted |  |  |
| haiku wa-275 call 6 | act invalid_argument | now-interpreted |  |  |
| haiku wa-275 call 7 | act stale_revision | now-interpreted |  |  |
| haiku wa-282 call 2 | act stale_revision | now-interpreted |  |  |
| haiku wa-282 call 3 | act stale_revision | now-interpreted |  |  |
| haiku wa-284 call 4 | act invalid_argument | now-interpreted |  |  |
| haiku wa-284 call 6 | act stale_revision | now-interpreted |  |  |
| haiku wa-284 call 9 | read_rows unknown_column | now-interpreted |  |  |
| haiku wa-284 call 10 | read_rows unknown_collection | now-interpreted |  |  |
| haiku wa-284 call 15 | read_rows unknown_collection | now-interpreted |  |  |
| haiku wa-284 call 16 | read_rows unknown_collection | now-interpreted |  |  |
| haiku wa-290 call 4 | read_rows invalid_query | now-interpreted |  |  |
| haiku wa-323 call 10 | done invalid_result | now-interpreted |  |  |
| haiku wa-387 call 3 | act stale_revision | now-interpreted |  |  |
| haiku wa-387 call 6 | act invalid_argument | now-interpreted |  |  |
| haiku wa-387 call 7 | act stale_revision | now-interpreted |  |  |
| haiku wa-387 call 11 | read_rows unknown_column | now-interpreted |  |  |
| haiku wa-387 call 12 | read_rows unknown_column | now-interpreted |  |  |
| haiku wa-387 call 17 | read_rows unknown_column | now-succeeds |  |  |
| haiku wa-387 call 18 | snapshot unknown_root | now-succeeds |  |  |
| haiku wa-387 call 22 | read_rows unknown_column | now-interpreted |  |  |
| haiku wa-6 call 4 | act invalid_argument | now-interpreted |  |  |
| haiku wa-6 call 6 | act stale_revision | now-interpreted |  |  |
| haiku wa-6 call 9 | act stale_revision | now-interpreted |  |  |
| haiku wa-6 call 10 | act unsupported | now-interpreted |  |  |
| haiku wa-6 call 12 | act wrong_role | now-interpreted |  |  |
| haiku wa-6 call 18 | read_rows invalid_argument | now-interpreted |  |  |
| haiku wa-6 call 19 | read_rows unknown_column | now-interpreted |  |  |
| haiku wa-6 call 21 | act stale_revision | now-interpreted |  |  |
| haiku wa-705 call 7 | act stale_revision | now-interpreted |  |  |
| haiku wa-705 call 10 | read_rows unknown_column | now-interpreted |  |  |
| haiku wa-705 call 12 | done invalid_result | helpful-error-with-copyable-fix | invalid_result | the typed answer does not satisfy the task schema: $.task_type must be one of ['NAVIGATE']; $.retrieved_data must be of type null |
| haiku wa-793 call 5 | act stale_revision | now-interpreted |  |  |
| haiku wa-793 call 8 | read_rows invalid_query | now-interpreted |  |  |
| haiku wa-793 call 9 | read_rows unknown_collection | now-interpreted |  |  |
| haiku wa-793 call 11 | read_rows unknown_collection | now-interpreted |  |  |
| haiku wa-793 call 15 | read_rows invalid_argument | now-interpreted |  |  |
| haiku wa-793 call 16 | read_rows unknown_collection | now-interpreted |  |  |
| haiku wa-793 call 17 | read_rows unknown_collection | now-interpreted |  |  |
| haiku wa-793 call 22 | act stale_revision | now-interpreted |  |  |
| haiku wa-793 call 26 | act modal_blocked | now-interpreted |  |  |
| haiku wa-793 call 28 | read_rows unknown_column | now-interpreted |  |  |
| haiku wa-793 call 31 | act stale_revision | now-interpreted |  |  |
| haiku wa-793 call 35 | act stale_revision | now-interpreted |  |  |
| haiku wa-793 call 38 | act stale_revision | now-interpreted |  |  |
| haiku wa-793 call 39 | act stale_ref | now-interpreted |  |  |
| haiku wa-793 call 43 | act stale_revision | now-interpreted |  |  |
| haiku wa-793 call 46 | read_rows unknown_collection | now-interpreted |  |  |
| haiku wa-793 call 47 | read_rows unknown_collection | now-interpreted |  |  |
| haiku wa-793 call 49 | read_rows unknown_collection | now-interpreted |  |  |
| haiku wa-793 call 72 | done invalid_result | now-interpreted |  |  |
| luna wa-109 call 7 | read_rows invalid_query | helpful-error-with-options | invalid_query | row projection columns cannot be combined with ungrouped measures |
| luna wa-109 call 8 | read_rows invalid_query | helpful-error-with-options | invalid_query | row projection columns cannot be combined with ungrouped measures |
| luna wa-148 call 12 | act invalid_argument | now-interpreted |  |  |
| luna wa-148 call 15 | act invalid_argument | now-interpreted |  |  |
| luna wa-148 call 16 | act stale_revision | now-interpreted |  |  |
| luna wa-148 call 18 | act browser_error | now-interpreted |  |  |
| luna wa-202 call 4 | read_rows invalid_query | now-interpreted |  |  |
| luna wa-213 call 12 | read_rows unknown_column | now-interpreted |  |  |
| luna wa-213 call 15 | act stale_revision | now-interpreted |  |  |
| luna wa-213 call 21 | act stale_revision | now-interpreted |  |  |
| luna wa-213 call 24 | done invalid_result | now-interpreted |  |  |
| luna wa-238 call 2 | act invalid_argument | now-interpreted |  |  |
| luna wa-238 call 4 | act invalid_argument | now-interpreted |  |  |
| luna wa-238 call 5 | act stale_revision | now-interpreted |  |  |
| luna wa-24 call 6 | read_rows not_actionable | now-interpreted |  |  |
| luna wa-24 call 7 | act stale_revision | now-interpreted |  |  |
| luna wa-24 call 10 | read_rows not_actionable | now-interpreted |  |  |
| luna wa-24 call 11 | done invalid_result | helpful-error-with-copyable-fix | invalid_result | the typed answer does not satisfy the task schema: $.retrieved_data must be of type null |
| luna wa-273 call 2 | open invalid_argument | now-interpreted |  |  |
| luna wa-273 call 13 | act invalid_argument | now-interpreted |  |  |
| luna wa-275 call 6 | act invalid_argument | now-interpreted |  |  |
| luna wa-275 call 7 | act browser_error | now-interpreted |  |  |
| luna wa-282 call 5 | act invalid_argument | now-interpreted |  |  |
| luna wa-282 call 6 | act stale_revision | now-interpreted |  |  |
| luna wa-284 call 4 | act invalid_argument | now-interpreted |  |  |
| luna wa-284 call 6 | act invalid_argument | now-interpreted |  |  |
| luna wa-284 call 7 | act stale_revision | now-succeeds |  |  |
| luna wa-284 call 11 | read_rows unknown_collection | now-interpreted |  |  |
| luna wa-284 call 16 | act invalid_argument | now-interpreted |  |  |
| luna wa-387 call 4 | act invalid_argument | now-interpreted |  |  |
| luna wa-387 call 6 | act invalid_argument | now-interpreted |  |  |
| luna wa-387 call 7 | act stale_revision | now-succeeds |  |  |
| luna wa-43 call 11 | act stale_revision | now-interpreted |  |  |
| luna wa-6 call 9 | act invalid_argument | now-interpreted |  |  |
| luna wa-6 call 10 | act unsupported | now-interpreted |  |  |
| luna wa-6 call 11 | act invalid_argument | now-interpreted |  |  |
| luna wa-6 call 12 | act browser_error | now-interpreted |  |  |
| luna wa-6 call 13 | act browser_error | now-interpreted |  |  |
| luna wa-6 call 16 | act invalid_argument | now-interpreted |  |  |
| luna wa-6 call 23 | act invalid_argument | now-interpreted |  |  |
| luna wa-6 call 26 | read_rows invalid_argument | now-interpreted |  |  |
| luna wa-6 call 27 | read_rows unknown_column | now-interpreted |  |  |
| luna wa-705 call 6 | act invalid_argument | now-interpreted |  |  |
| luna wa-705 call 14 | read_rows unknown_column | now-interpreted |  |  |
| luna wa-705 call 17 | done invalid_result | helpful-error-with-copyable-fix | invalid_result | the typed answer does not satisfy the task schema: $.task_type must be one of ['NAVIGATE']; $.retrieved_data must be of type null |
| luna wa-793 call 2 | read_rows unknown_column | now-interpreted |  |  |
| luna wa-793 call 15 | act stale_revision | now-interpreted |  |  |
| luna wa-793 call 17 | act stale_revision | now-interpreted |  |  |
| luna wa-793 call 26 | read_rows unknown_collection | now-interpreted |  |  |
| luna wa-793 call 28 | read_rows unknown_collection | now-interpreted |  |  |
| luna wa-793 call 33 | read_rows unknown_collection | now-interpreted |  |  |
| luna wa-793 call 36 | act invalid_argument | now-interpreted |  |  |
| luna wa-793 call 37 | act unsupported | now-interpreted |  |  |
| luna wa-793 call 39 | read_rows unknown_collection | now-interpreted |  |  |
| luna wa-793 call 45 | act stale_revision | now-interpreted |  |  |
| luna wa-793 call 47 | act stale_revision | now-interpreted |  |  |
| luna wa-793 call 61 | act wrong_role | now-interpreted |  |  |
| luna wa-793 call 62 | act invalid_argument | now-interpreted |  |  |
| luna wa-793 call 63 | act browser_error | now-interpreted |  |  |
| luna wa-793 call 64 | act invalid_argument | now-interpreted |  |  |
| luna wa-793 call 68 | act invalid_argument | now-interpreted |  |  |
| luna wa-793 call 69 | act invalid_argument | now-interpreted |  |  |
| luna wa-793 call 70 | act wrong_role | now-interpreted |  |  |
| luna wa-793 call 72 | act invalid_argument | now-interpreted |  |  |
| luna wa-793 call 74 | act browser_error | now-interpreted |  |  |
| luna wa-793 call 76 | act unsupported | helpful-error-with-options | unsupported | coordinate actions require the revision returned by observe(view=image) |
| luna wa-793 call 78 | act unsupported | now-interpreted |  |  |
| luna wa-793 call 79 | act invalid_argument | now-interpreted |  |  |
| luna wa-793 call 80 | act unsupported | now-interpreted |  |  |
| luna wa-793 call 80 | act call_budget_exceeded | helpful-error-with-options | unsupported | coordinate actions require the revision returned by observe(view=image) |
| luna wa-793 call 81 | done invalid_result | helpful-error-with-copyable-fix | invalid_result | the typed answer does not satisfy the task schema: $.task_type must be one of ['RETRIEVE'] |
