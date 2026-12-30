# Reduce tool calls without skipping checks

## Open a web table and read it in one turn

When both the absolute URL and the collection are known, the full web profile accepts this script in `run`.

```js
return await openRows('https://example.test/items', 'Products', {
  columns: ['Name', 'Price'],
  scope: 'traverse'
})
```

This uses two operations from the script budget. It opens the URL with standard settling and reads only the returned surface. A failed or partial arrival, a pending collection or a failed view predicate stops the script before the read. The error preserves the open receipt. Use separate calls when the destination or table needs discovery.

The result includes the usual row data and coverage. Its `open` field identifies the arrival. Set `detail: 'full'` to include the full arrival and row diagnostics. Sorting changes order. Use explicit row predicates for required properties. Traversal is bounded. When complete coverage is needed, follow the returned continuation rather than starting the scan over.

Use the same options as `rows`, except for `surface` and `cursor`. The open may also specify `view` or `disposition: 'new'`. An existing cursor belongs to a prior scan and should be used with `rows` on that surface.

## Gate a batch on a visible condition

When a later step depends on text appearing, insert a text wait into the `actions` list.

```json
[
  {"op": "wait", "text": "Ready to export", "timeout_ms": 3000},
  {"op": "key", "chord": "ENTER"}
]
```

The wait samples the pinned surface and matches a case-sensitive substring within an extracted control's text, value or context. It does not check the focused control or change focus. Use a current ref when an operation must target a particular control. Set `gone: true` to wait for text to disappear from the extracted controls. A fixed delay such as `{"op":"wait","ms":200}` checks no condition.

A timeout stops the batch. Inspect `stopped_at` and the step error before continuing. Earlier actions may already have taken effect. Never replay a completed write to retry a read.

## Click a known desktop control

When the exact label is known, a batch can wait for and click a newly visible control without a separate discovery call.

```json
[
  {"op": "wait", "text": "Show details", "timeout_ms": 3000},
  {"op": "click", "exact_label": "Show details"}
]
```

The click takes a fresh observation of the same desktop window. The label must match exactly, including case, and identify one visible, enabled control. The shortcut excludes file rows, editors and window chrome. A known partial tree, a duplicate label or a changed target stops the step. On Windows, a popup without a confirmed owner also blocks this shortcut. Inspect the returned recovery call and use a current ref if necessary. Normal action safety checks still apply.

## Select Explorer files

Use full filenames, including extensions. A hidden extension requires a unique match in the folder listing or explicit row identity. If the selection reports missing files, check the folder and the exact names before retrying. An unresolved row may be ambiguous or outside the bounded scan.

For `copy_files` and `move_files`, give a subfolder in the current folder on a fixed local drive. Existing destination names, ambiguous Explorer views and unverifiable paths stop the transfer. After paste, `transferred` lists newly observed paths. A move also requires the source path to disappear. This check does not compare contents. If `unverified` lists files, inspect both locations before taking further action. A batch stops before dependent input.
