"""Sandboxed JavaScript code mode for the revisioned server.

The interpreter is QuickJS: it ships no host filesystem/network/process capabilities, and this module exposes only
whitelisted server operations through one string-valued host callback. Scripts are async function bodies. Host calls
are synchronous inside the interpreter, so normal ``await`` loops work without any browser/event-loop dependency.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import parse_qsl, urlparse

from grounder_tool.server.errors import ServerError
from grounder_tool.server.static_fetch import fetch_rows
from grounder_tool.server.static_population import DEFAULT_POPULATION_TIME_BUDGET_SECONDS

MAX_SCRIPT_CHARS = 20_000
MAX_OPERATIONS = 100
MAX_OUTPUT_CHARS = 64_000
MAX_RUNTIME_SECONDS = 100.0
MEMORY_LIMIT_BYTES = 32 * 1024 * 1024
STACK_LIMIT_BYTES = 1024 * 1024
WRITE_OPS = {"fill"}
PAGE_READ_ONLY_DENY = re.compile(
    r"\b(fetch|XMLHttpRequest|sendBeacon|WebSocket|EventSource|submit|click|eval|Function|import|open|postMessage)\b"
    r"|\b(location|localStorage|sessionStorage|indexedDB|document\.cookie|history)\b"
    r"|\.(innerHTML|outerHTML|insertAdjacentHTML|append|appendChild|insertBefore|remove|removeChild|replaceWith|setAttribute|srcdoc)\b",
    re.IGNORECASE,
)

WRAPPER_PREFIX = "let __result,__error; (async()=>{try{__result=await (async()=>{\n"
WRAPPER_SUFFIX = "\n})()}catch(e){__error={message:String((e&&e.message)||e),stack:String((e&&e.stack)||''),op:String((e&&e.op)||''),operationError:(e&&e.envelope&&e.envelope.error)||null}}})();"

API_BOOTSTRAP = r'''
function __grounderCheck(envelope, op) {
  if (envelope && envelope.error) {
    const err = new Error(envelope.error.code + ': ' + envelope.error.detail);
    err.envelope = envelope;
    err.op = op;
    throw err;
  }
  if (envelope && Object.prototype.hasOwnProperty.call(envelope, 'data')) {
    const data = envelope.data;
    if (data && typeof data === 'object' && envelope.next) data.next = envelope.next;
    return data;
  }
  return envelope;
}
function __grounderCall(op, args) {
  return __grounderCheck(JSON.parse(__grounderHost(op, JSON.stringify(args || []))), op);
}
const open = (destination, options) => __grounderCall('open', options ? [destination, options] : [destination]);
const snapshot = (options) => __grounderCall('snapshot', [options || {}]);
const act = (action) => __grounderCall('act', [action]);
const rows = (collection, options) => __grounderCall('rows', options ? [collection, options] : [collection]);
async function openRows(url, collection, options) {
  const fail = (code, detail, arrival) => {
    const error = new Error(code + ': ' + detail);
    error.op = 'openRows';
    error.envelope = {error: {code, detail, ...(arrival ? {open: arrival} : {})}};
    throw error;
  };
  if (typeof url !== 'string' || !/^https?:\/\/(?:[^@\s/?#\\]+@)?(?:\[[0-9a-f:.]+\]|[^:@/?#\s\\]+)(?::\d+)?(?:[/?#][^\s\\]*)?$/i.test(url))
    fail('invalid_argument', 'openRows requires an explicit absolute HTTP(S) URL');
  if (typeof collection !== 'string' || !collection.trim())
    fail('invalid_argument', 'openRows requires a collection name or handle');
  if (options !== undefined && (!options || typeof options !== 'object' || Array.isArray(options)))
    fail('invalid_argument', 'openRows options must be an object');
  const plan = Object.assign({}, options || {});
  const rowKeys = ['columns', 'where', 'group_by', 'measures', 'sort', 'limit', 'scope',
    'max_pages', 'population_time_budget_seconds', 'detail', 'linked'];
  for (const key of Object.keys(plan)) {
    if (!rowKeys.includes(key) && !['view', 'disposition', 'stability'].includes(key))
      fail('invalid_argument', 'openRows does not accept option ' + key);
  }
  if (plan.stability !== undefined && plan.stability !== 'standard')
    fail('invalid_argument', 'openRows requires standard stability');
  if (plan.disposition !== undefined && !['current', 'new'].includes(plan.disposition))
    fail('invalid_argument', 'openRows disposition must be current or new');
  const arrival = JSON.parse(__grounderHost('open', JSON.stringify([url, {
    view: plan.view, disposition: plan.disposition || 'current', stability: 'standard'
  }])));
  __grounderCheck(arrival, 'open');
  const data = arrival.data || {};
  if (typeof arrival.surface !== 'string' || !arrival.surface.trim() ||
      data.status !== 'arrived' || data.error || data.http_status >= 400 ||
      (data.collection && (data.collection.ready === false ||
        ['pending', 'loading', 'not_ready'].includes(data.collection.state))) ||
      (data.requested_predicates || []).some(predicate => predicate.satisfied === false) ||
      (data.filter_results || []).some(filter => filter.satisfied === false))
    fail('open_not_ready', 'openRows requires a successful, ready arrival before reading rows', arrival);
  const rowPlan = {};
  for (const key of rowKeys) if (Object.prototype.hasOwnProperty.call(plan, key)) rowPlan[key] = plan[key];
  rowPlan.surface = arrival.surface;
  let result;
  try { result = await rows(collection, rowPlan); }
  catch (error) {
    if (error.envelope && error.envelope.error) error.envelope.error.open = arrival;
    throw error;
  }
  // A successful row read supersedes the page preview and its suggested
  // read. Keep origin, applied view and predicate evidence with the rows.
  if (plan.detail !== 'full') {
    const pick = (obj, keys) => Object.fromEntries(keys.filter(k =>
      obj[k] != null && (!Array.isArray(obj[k]) || obj[k].length)).map(k => [k, obj[k]]));
    const evidence = pick(data, ['status', 'identity', 'http_status', 'reused', 'active_filters',
      'active_sort', 'requested_predicates', 'filter_results', 'side_effects', 'warnings']);
    if (data.collection) evidence.collection = pick(data.collection, ['name','handle','ready','state']);
    if (data.identity) evidence.identity = pick(data.identity, ['url','title']);
    if (evidence.requested_predicates) {
      // Do not echo the same absolute URL three times. Redirects and
      // nontrivial view predicates retain the requested and observed values.
      const retained = evidence.requested_predicates.filter(p =>
        !(p.type === 'destination' && p.satisfied === true && p.requested === url &&
          p.observed?.url === url && evidence.identity?.url === url &&
          p.observed.title === evidence.identity.title));
      if (retained.length) evidence.requested_predicates = retained;
      else delete evidence.requested_predicates;
    }
    return Object.assign({}, result, {open: {surface: arrival.surface, revision: arrival.revision,
      kind: arrival.kind, data: evidence}});
  }
  return Object.assign({}, result, {open: arrival});
}
const fetchRows = (target, collection, options) => __grounderCall('fetchRows', options ? [target, collection, options] : [target, collection]);
function __grounderLinkedLiterals(value) {
  const out = [];
  const add = (item) => {
    if (typeof item === 'string' && item.trim()) out.push(item.trim());
    else if (typeof item === 'number' && Number.isFinite(item)) out.push(String(item));
  };
  const walk = (node) => {
    if (node === null || node === undefined) return;
    if (typeof node === 'string' || typeof node === 'number') { add(node); return; }
    if (Array.isArray(node)) {
      if (node.length >= 3 && typeof node[0] === 'string' && typeof node[1] === 'string') {
        walk(node.slice(2));
        return;
      }
      node.forEach(walk);
      return;
    }
    if (typeof node !== 'object') return;
    if (typeof node.linked === 'string') add(node.linked);
    if (node.where !== undefined) walk(node.where);
    for (const key of Object.keys(node)) {
      if (['linked', 'where', 'op', 'operator', 'column', 'columns', 'field', 'limit'].includes(key)) continue;
      const item = node[key];
      if (['value', 'values', 'text', 'contains', 'eq', 'equals', 'is'].includes(key) || typeof item === 'object') walk(item);
      else add(item);
    }
  };
  walk(value);
  const seen = new Set();
  const terms = [];
  let chars = 0;
  for (const term of out) {
    if (seen.has(term)) continue;
    seen.add(term);
    const added = chars ? chars + term.length + 1 : term.length;
    if (added > 100) break;
    chars = added;
    terms.push(term);
  }
  return terms.join('|');
}
async function lookupRows(parentCollection, parentOptions, detailCollection, detailOptions, lookupOptions) {
  if (parentCollection && typeof parentCollection === 'object') {
    parentCollection = parentCollection.collection || parentCollection.name || parentCollection.handle || parentCollection.id;
  }
  const parentPlan = Object.assign({scope: 'traverse'}, parentOptions || {});
  const detailPlan = Object.assign({}, detailOptions || {});
  const lookup = Object.assign({}, lookupOptions || {});
  const explicit = [parentPlan.linked, detailPlan.linked, lookup.linked].find((item) => typeof item === 'string' && item.trim());
  const linked = explicit || __grounderLinkedLiterals(detailPlan.where);
  if (!linked) {
    throw new Error("lookupRows requires linked text: lookupRows('Orders', {scope: 'traverse', linked: 'item'})");
  }
  parentPlan.linked = linked;
  if (parentPlan.population_time_budget_seconds === undefined && lookup.budget !== undefined) {
    const budget = Number(lookup.budget);
    if (Number.isFinite(budget) && budget > 0) parentPlan.population_time_budget_seconds = Math.min(20, budget);
  }
  return await rows(parentCollection, parentPlan);
}
const checkpoint = (value, continuation) => __grounderCall('checkpoint', continuation === undefined ? [value] : [value, continuation]);
const __grounderStartedAt = Date.now();
const timeLeft = () => Math.max(0, Number(globalThis.__grounderRuntimeMs || 0) - (Date.now() - __grounderStartedAt));
const page = { evaluate: async (js, arg) => { const source = typeof js === 'function' ? js.toString() : String(js); const r = __grounderCall('page.evaluate', arg === undefined ? [source] : [source, arg]); return r && Object.prototype.hasOwnProperty.call(r, 'value') ? r.value : r; } };
async function mapSeries(items, fn) {
  const out = [];
  let index = 0;
  for (const item of items) { out.push(await fn(item, index++)); }
  return out;
}
const helpers = { mapSeries };
'''


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        return json.loads(json.dumps(value, default=str))


def _parse_location(text: str, script: str) -> dict[str, Any]:
    match = re.search(r"<input>:(\d+)", text)
    line = max(1, int(match.group(1)) - 1) if match else None
    column = None
    if line and "unexpected token in expression" in text:
        token = re.search(r"unexpected token in expression: '(.+?)'", text)
        lines = script.splitlines()
        if token and 0 < line <= len(lines):
            found = lines[line - 1].find(token.group(1))
            column = found + 1 if found >= 0 else None
    return {"line": line, "column": column}


API_SIGNATURES = {
    "open": "open(destination, options?)",
    "snapshot": "snapshot(options?)",
    "rows": "rows(collection, options?)",
    "openRows": "openRows(url, collection, options?)",
    "fetchRows": "fetchRows(urlOrUrls, collection, options?)",
    "lookupRows": "lookupRows(collection, optionsWithLinked)",
    "act": "act({op: 'fill', fields: [...]})",
    "page.evaluate": "page.evaluate(functionOrString, arg?)",
    "checkpoint": "checkpoint(value, continuation?)",
}

API_CORRECTIONS = {
    "read_rows": ("rows", "return await rows('Products', {limit: 5})"),
    "fetch_rows": ("fetchRows", "return await fetchRows(url, 'Products', {limit: 5})"),
    "lookup_rows": ("lookupRows", "return await lookupRows('Orders', {scope: 'traverse', linked: 'item'})"),
    "browser_evaluate": ("page.evaluate", "return await page.evaluate(() => document.title)"),
    "evaluate": ("page.evaluate", "return await page.evaluate(() => document.title)"),
}
# One line naming every function a run script can call, for any "<name> is not defined" error.
AVAILABLE_FUNCTIONS = (
    "available: open, openRows, snapshot, act, rows, fetchRows, lookupRows, page.evaluate, checkpoint, timeLeft, helpers.mapSeries"
)


def _balanced_call_text(text: str) -> bool:
    depth = 0
    quote = ""
    escaped = False
    for char in text:
        if escaped:
            escaped = False
        elif char == "\\" and quote:
            escaped = True
        elif quote:
            if char == quote:
                quote = ""
        elif char in {"'", '"', "`"}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
    return depth == 0 and not quote


def _specific_api_correction(wrong: str, right: str, fallback: str, line: str) -> str:
    corrected, count = re.subn(rf"\b{re.escape(wrong)}\s*\(", f"{right}(", line, count=1)
    if count and corrected.strip() and _balanced_call_text(corrected):
        return corrected
    return fallback


def _script_error(detail: str, script: str) -> dict[str, Any]:
    location = _parse_location(detail, script)
    first = detail.splitlines()[0] if detail.splitlines() else "script failed"
    lines = script.splitlines()
    line = location.get("line")
    out = {"message": first, **location}
    failing_line = ""
    if isinstance(line, int) and 0 < line <= len(lines):
        failing_line = lines[line - 1].strip()
        out["failing_line"] = failing_line
    if re.search(r"\b(document|window)\b.*is not defined", first):
        out["no_page_dom"] = True
        out["message"] = (
            f"{first}. The sandbox has no browser page DOM: document and window do not exist. "
            "Use rows() for rows on the current page or fetchRows() for static same-origin HTML."
        )
        out["corrected_example"] = "return await rows('Products', {scope: 'traverse', limit: 100})"
        out["fetch_rows_example"] = "return await fetchRows(url, 'Products', {limit: 100})"
        out["api_signature"] = API_SIGNATURES["rows"]
    undefined = re.search(r"\b[\"']?([A-Za-z_$][\w$]*)[\"']?\s+is not defined\b", first)
    if undefined and undefined.group(1) not in {"document", "window"}:
        out["message"] = f"{first}; {AVAILABLE_FUNCTIONS}"
        out["available_functions"] = AVAILABLE_FUNCTIONS
    for wrong, (right, example) in API_CORRECTIONS.items():
        if re.search(rf"\b[\"']?{re.escape(wrong)}[\"']?\s+is not defined\b", first):
            out["corrected_example"] = _specific_api_correction(wrong, right, example, failing_line)
            out["api_signature"] = API_SIGNATURES[right]
            break
    return out


def _operation_error_context(error: dict[str, Any]) -> dict[str, Any]:
    operation_error = error.get("operationError")
    out: dict[str, Any] = {}
    if isinstance(operation_error, dict) and operation_error:
        out["operation_error"] = operation_error
    op = str(error.get("op") or "")
    if op in API_SIGNATURES:
        out["api_signature"] = API_SIGNATURES[op]
    return out


def _url_identity(url: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    parsed = urlparse(str(url or ""))
    path = parsed.path.rstrip("/") or "/"
    return path, tuple(sorted(parse_qsl(parsed.query, keep_blank_values=True)))


def _url_template(url: str) -> tuple[str, tuple[str, ...]]:
    parsed = urlparse(str(url or ""))
    segments = [part for part in parsed.path.split("/") if part]
    if segments:
        segments[-1] = "*"
    segments = ["*" if any(char.isdigit() for char in part) else part for part in segments]
    query_keys = tuple(sorted(name for name, _value in parse_qsl(parsed.query, keep_blank_values=True)))
    return "/".join(segments), query_keys


def _operation_summary(envelope: dict[str, Any]) -> dict[str, Any]:
    error = envelope.get("error") or {}
    raw_data = envelope.get("data")
    data = raw_data if isinstance(raw_data, dict) else {}
    open_failed = envelope.get("kind") == "open" and data.get("status") not in {None, "arrived"}
    return {
        "kind": envelope.get("kind") or data.get("kind") or "operation",
        "ok": not error and not open_failed,
        **({"error": error.get("code")} if error else {}),
        **({"surface": envelope.get("surface")} if envelope.get("surface") else {}),
        **({"rows": len(data.get("rows") or [])} if data.get("rows") is not None else {}),
        **({key: data[key] for key in ("status", "reused", "http_status", "next_call")
            if key in data and (key != "next_call" or open_failed)}
           if envelope.get("kind") == "open" else {}),
    }


class _HostBridge:
    """Small mutable bridge; one instance is used by exactly one sandbox run."""

    def __init__(self, core: Any) -> None:
        self.core = core
        self.operations: list[dict[str, Any]] = []
        self.collections: set[str] = set()
        self.surfaces_seen: set[str] = set()
        self.effects: dict[str, int] = {"navigations": 0, "fills": 0, "page_evaluate": 0, "reads": 0, "fetch_rows": 0, "checkpoints": 0}
        self.checkpoint: dict[str, Any] | None = None
        self.errors: list[dict[str, Any]] = []
        self.known_native_surfaces: set[str] = set()
        self.listing_link_read: dict[str, Any] | None = None
        self.opened_urls: list[str] = []
        self._seed_native_surfaces()

    def _seed_native_surfaces(self) -> None:
        for adapter in getattr(self.core, "adapters", {}).values():
            if getattr(adapter, "name", "") == "web":
                continue
            try:
                self.known_native_surfaces.update(str(item.get("id")) for item in adapter.list_surfaces())
            except Exception:
                pass

    def _check_operation_budget(self) -> None:
        if len(self.operations) >= MAX_OPERATIONS:
            raise ServerError("operation_limit", f"scripts may perform at most {MAX_OPERATIONS} server operations")

    def _check_desktop_identity(self, surface: str) -> None:
        state = self.core.states.get(surface)
        if state is None or state.adapter == "web":
            return
        adapter = self.core.adapters[state.adapter]
        try:
            current = adapter.list_surfaces()
        except Exception as exc:
            raise ServerError("unexpected_surface", f"could not verify the native window before scripted input: {exc}") from exc
        ids = {str(item.get("id")) for item in current}
        if surface not in ids:
            raise ServerError("unexpected_surface", "the target native window disappeared before scripted input; script stopped")
        unexpected = sorted(ids - self.known_native_surfaces)
        if unexpected:
            raise ServerError(
                "unexpected_modal",
                f"a new native window/modal appeared before scripted input ({unexpected[0]}); script stopped",
                {"surface": unexpected[0], "dispatched": False},
            )
        active = next((str(item.get("id")) for item in current if item.get("active")), "")
        if active and active != surface:
            raise ServerError(
                "unexpected_focus",
                f"native focus moved to {active!r} before scripted input on {surface!r}; script stopped",
                {"surface": active, "dispatched": False},
            )

    def _refresh_native_surfaces(self) -> None:
        for adapter in getattr(self.core, "adapters", {}).values():
            if getattr(adapter, "name", "") == "web":
                continue
            try:
                self.known_native_surfaces.update(str(item.get("id")) for item in adapter.list_surfaces())
            except Exception:
                pass

    def _finish_operation(self, op: str, envelope: dict[str, Any], elapsed_ms: float | None = None) -> dict[str, Any]:
        summary = {"op": op, **_operation_summary(envelope)}
        if elapsed_ms is not None:
            summary["duration_ms"] = round(elapsed_ms, 1)
        self.operations.append(summary)
        error = envelope.get("error")
        if error:
            self.errors.append({"op": op, "code": error.get("code"), "detail": str(error.get("detail", ""))[:300]})
        elif op == "open" and isinstance(envelope.get("data"), dict):
            data = envelope["data"]
            if data.get("status") not in {None, "arrived"}:
                self.errors.append({"op": op, "code": data["status"], "detail": str(data.get("error") or data["status"])[:300]})
        if envelope.get("surface"):
            self.surfaces_seen.add(str(envelope["surface"]))
        if not error:
            raw_data = envelope.get("data")
            data = raw_data if isinstance(raw_data, dict) else {}
            if op == "open":
                if not data.get("reused"):
                    self.effects["navigations"] += 1
                opened_url = data.get("url") or (data.get("identity") or {}).get("url")
                if opened_url:
                    self.opened_urls.append(str(opened_url))
                self._refresh_native_surfaces()
            elif op == "act":
                self.effects["fills"] += 1
            elif op == "rows":
                self.effects["reads"] += 1
                rows = data.get("rows")
                if rows is not None:
                    self.collections.add(str(data.get("collection") or "collection"))
            elif op == "fetchRows":
                self.effects["fetch_rows"] += 1
                if isinstance(data, dict) and data.get("collection"):
                    self.collections.add(str(data.get("collection")))
        return envelope

    def _checkpoint_operation(self, args: list[Any]) -> dict[str, Any]:
        value = args[0] if args else None
        continuation = args[1] if len(args) > 1 else None
        encoded = json.dumps(_jsonable(value), ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > MAX_OUTPUT_CHARS:
            raise ServerError("output_limit", f"checkpoint values must be at most {MAX_OUTPUT_CHARS} characters when JSON-encoded")
        continuation_encoded = json.dumps(_jsonable(continuation), ensure_ascii=False, separators=(",", ":"))
        if len(continuation_encoded) > 8_000:
            raise ServerError("output_limit", "checkpoint continuation hints must be at most 8000 characters when JSON-encoded")
        self.checkpoint = {"value": _jsonable(value), "continuation": _jsonable(continuation), "after_operations": len(self.operations)}
        self.effects["checkpoints"] += 1
        return {"surface": "", "revision": 0, "kind": "checkpoint", "data": {"checkpointed": True}}

    def _web_platform(self) -> str | None:
        return "web" if self.core._multi_platform() else None

    def _open_operation(self, args: list[Any]) -> dict[str, Any]:
        destination = args[0] if args else None
        options = args[1] if len(args) > 1 and isinstance(args[1], dict) else {}
        return self.core.open(
            destination,
            view=options.get("view"),
            disposition=options.get("disposition", "current"),
            stability=options.get("stability", "quick"),
            platform=self._web_platform(),
        )

    def _snapshot_operation(self, args: list[Any]) -> dict[str, Any]:
        options = args[0] if args and isinstance(args[0], dict) else {}
        return self.core.snapshot(
            surface=options.get("surface"), text=options.get("text"), root=options.get("root"),
            budget=int(options["budget"]) if options.get("budget") is not None else None,
            platform=self._web_platform(),
        )

    def _normalized_fill(self, action: dict[str, Any]) -> dict[str, Any]:
        normalized = {key: value for key, value in action.items() if key in {"op", "type", "fields", "ref", "surface", "revision"}}
        operation = normalized.get("op") or normalized.get("type")
        if operation in WRITE_OPS:
            return normalized
        raise ServerError(
            "unsupported",
            "code mode first release allows scripts to use act only for verified batch form fills ({'op':'fill','fields':[...]}); use open for navigation and rows/snapshot for reads",
            {"valid_options": {"act_operations": ["fill"]}, "dispatched": False},
        )

    def _fill_operation(self, args: list[Any]) -> dict[str, Any]:
        action = args[0] if args and isinstance(args[0], dict) else {}
        return self.core.act(self._normalized_fill(action), platform=self._web_platform())

    def _fetch_rows_operation(self, args: list[Any]) -> dict[str, Any]:
        target = args[0] if args else None
        collection = args[1] if len(args) > 1 else None
        options = args[2] if len(args) > 2 and isinstance(args[2], dict) else {}
        return fetch_rows(self.core, target, collection, options)

    def _rows_operation(self, args: list[Any]) -> dict[str, Any]:
        collection = args[0] if args else None
        options = args[1] if len(args) > 1 and isinstance(args[1], dict) else {}
        envelope = self.core.read_rows(
            collection,
            surface=options.get("surface"),
            columns=options.get("columns"),
            where=options.get("where"),
            group_by=options.get("group_by"),
            measures=options.get("measures"),
            sort=options.get("sort"),
            limit=options.get("limit"),
            scope=options.get("scope"),
            cursor=options.get("cursor"),
            max_pages=options.get("max_pages"),
            population_time_budget_seconds=float(options.get("population_time_budget_seconds", DEFAULT_POPULATION_TIME_BUDGET_SECONDS)),
            detail=str(options.get("detail") or "compact"),
            linked=options.get("linked"),
            platform=self._web_platform(),
        )
        data = envelope.get("data") if isinstance(envelope, dict) else {}
        raw_links = data.get("links") if isinstance(data, dict) else []
        if isinstance(raw_links, dict):
            link_values = list(raw_links.values())
        else:
            link_values = list(raw_links or [])
        links = [item for item in link_values if isinstance(item, str) and item]
        if not envelope.get("error") and self.listing_link_read is None and links:
            self.listing_link_read = {"collection": str(collection), "links": links}
        return envelope

    def _operation_surface(self, op: str, args: list[Any]) -> str | None:
        if op == "fetchRows" and len(args) > 2 and isinstance(args[2], dict):
            options = args[2]
        else:
            options = args[1] if op in {"open", "rows"} and len(args) > 1 and isinstance(args[1], dict) else args[0] if args and isinstance(args[0], dict) else {}
        if op == "act":
            return options.get("surface")
        if op in {"snapshot", "rows", "fetchRows"}:
            return options.get("surface")
        return None

    def _check_scripted_surface(self, op: str, args: list[Any]) -> None:
        if op == "page.evaluate":
            return
        try:
            state = self.core._resolve_surface(self._operation_surface(op, args), platform=self._web_platform())
        except ServerError as exc:
            if op == "open" and self._operation_surface(op, args) is None and exc.code == "unknown_surface":
                return
            # Explicit web URLs need no active tab. Never waive a desktop identity
            # failure or ambiguity among native windows for this exception.
            destination = args[0] if args else None
            url = destination.get("url") if isinstance(destination, dict) else destination
            explicit_url = isinstance(url, str) and urlparse(url).scheme in {"http", "https"} and bool(urlparse(url).netloc)
            web_only = self._web_platform() == "web" or all(
                getattr(adapter, "name", "") == "web" for adapter in self.core.adapters.values()
            )
            if op == "open" and explicit_url and web_only and exc.code == "ambiguous_surface":
                return
            raise
        self._check_desktop_identity(state.id)

    def _call_core(self, op: str, args: list[Any]) -> dict[str, Any]:
        handlers = {
            "open": self._open_operation,
            "snapshot": self._snapshot_operation,
            "act": self._fill_operation,
            "rows": self._rows_operation,
            "fetchRows": self._fetch_rows_operation,
        }
        started = time.monotonic()
        if op == "page.evaluate":
            envelope = self._page_evaluate(str(args[0] if args else ""), args[1] if len(args) > 1 else None)
        elif op in handlers:
            self._check_scripted_surface(op, args)
            envelope = handlers[op](args)
        else:
            raise ServerError("unsupported", f"unknown code-mode operation {op!r}")
        return self._finish_operation(op, envelope, (time.monotonic() - started) * 1000)

    def _page_evaluate(self, script: str, arg: Any = None) -> dict[str, Any]:
        state = self.core._resolve_surface(None, platform=self._web_platform())
        adapter = self.core._adapter(state)
        if getattr(adapter, "name", "") != "web" or not hasattr(adapter, "evaluate_readonly"):
            return self.core._error_envelope(state.id, ServerError("unsupported", "page.evaluate is available only on web surfaces"), tool="run")
        denied = PAGE_READ_ONLY_DENY.search(script)
        if denied:
            return self.core._error_envelope(
                state.id,
                ServerError(
                    "unsupported",
                    f"page.evaluate is read-only in code mode; matched forbidden browser capability {denied.group(0)!r}",
                    {"valid_options": {"read_examples": ["return document.title", "return Array.from(document.querySelectorAll('a')).map(a => a.textContent)"]}},
                ),
                tool="run",
            )
        self.effects["page_evaluate"] += 1
        try:
            value = adapter.evaluate_readonly(state.id, script, arg)
        except Exception as exc:
            return self.core._error_envelope(state.id, ServerError("browser_error", f"page.evaluate failed: {exc}"), tool="run")
        return self.core._envelope(state.id, state.revision, "page_evaluate", {"value": _jsonable(value)})

    def __call__(self, op: str, payload: str) -> str:
        try:
            self._check_operation_budget()
            args = json.loads(payload or "[]")
            if not isinstance(args, list):
                raise ServerError("invalid_argument", "internal host payload must be an argument list")
            if str(op) == "checkpoint":
                envelope = self._checkpoint_operation(args)
            else:
                envelope = self._call_core(str(op), args)
        except ServerError as exc:
            envelope = self.core._error_envelope("", exc, tool="run")
        except Exception as exc:
            envelope = self.core._error_envelope("", ServerError("internal_error", f"{type(exc).__name__}: {exc}"), tool="run")
        return json.dumps(_jsonable(envelope), ensure_ascii=False, separators=(",", ":"))

    def _detail_loop_hint(self) -> dict[str, Any] | None:
        listing = self.listing_link_read
        if listing is None:
            return None
        wanted = {_url_identity(item) for item in listing.get("links") or []}
        matched = [url for url in self.opened_urls if _url_identity(url) in wanted]
        if len(set(matched)) < 3:
            return None
        groups: dict[tuple[str, tuple[str, ...]], set[str]] = {}
        for url in matched:
            groups.setdefault(_url_template(url), set()).add(url)
        if not any(len(urls) >= 3 for urls in groups.values()):
            return None
        return {
            "tool": "read_rows",
            "arguments": {"collection": listing["collection"], "scope": "traverse", "linked": "<text>"},
        }

    def receipt(self, runtime_seconds: float = MAX_RUNTIME_SECONDS) -> dict[str, Any]:
        hint = self._detail_loop_hint()
        return {
            "operations": self.operations,
            **({"link_hint": hint} if hint is not None else {}),
            "operation_count": len(self.operations),
            "coverage": {"surfaces": sorted(self.surfaces_seen), "collections": sorted(self.collections)},
            "effects": self.effects,
            "errors": self.errors[-10:],
            "checkpoint": self.checkpoint,
            "limits": {
                "max_operations": MAX_OPERATIONS,
                "max_output_chars": MAX_OUTPUT_CHARS,
                "max_runtime_seconds": runtime_seconds,
                "memory_limit_bytes": MEMORY_LIMIT_BYTES,
            },
        }


def _child_host(connection: Any):
    def host(op: str, payload: str) -> str:
        connection.send(("call", op, payload))
        tag, response = connection.recv()
        if tag != "response":
            raise RuntimeError("invalid host bridge response")
        return str(response)

    return host


def _evaluate_child_script(context: Any, script: str, started: float) -> dict[str, Any]:
    context.eval(API_BOOTSTRAP)
    context.eval(WRAPPER_PREFIX + script + WRAPPER_SUFFIX)
    jobs = 0
    while jobs < 1000 and context.execute_pending_job():
        jobs += 1
    error_json = context.eval("__error ? JSON.stringify(__error) : ''")
    if error_json:
        return {"status": "script_error", "script_error": json.loads(error_json)}
    value = context.eval("JSON.stringify(__result === undefined ? null : __result)")
    return {
        "status": "ok",
        "result_json": "null" if value is None else str(value),
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


def _sandbox_child(connection: Any, script: str, runtime_seconds: float) -> None:
    """Run the interpreter in a short-lived process so pure-JS infinite loops are terminable."""
    try:
        import quickjs

        context = quickjs.Context()
        context.set_memory_limit(MEMORY_LIMIT_BYTES)
        context.set_max_stack_size(STACK_LIMIT_BYTES)
        context.add_callable("__grounderHost", _child_host(connection))
        context.eval(f"globalThis.__grounderRuntimeMs = {int(runtime_seconds * 1000)}")
        result = _evaluate_child_script(context, script, time.monotonic())
        try:
            context.gc()
        except Exception:
            pass
    except quickjs.JSException as exc:
        result = {"status": "js_exception", "detail": str(exc)}
    except Exception as exc:
        result = {"status": "runner_error", "detail": f"{type(exc).__name__}: {exc}"}
    try:
        connection.send(("final", result))
        connection.close()
    except Exception:
        pass


def _sandbox_process_context() -> Any:
    """Use spawn even where fork exists: adapters own browser/UI threads, so forked children could inherit deadlocked locks."""
    import multiprocessing

    return multiprocessing.get_context("spawn")


def _partial_data(receipt: dict[str, Any]) -> dict[str, Any] | None:
    checkpoint = receipt.get("checkpoint")
    if not isinstance(checkpoint, dict):
        return None
    continuation = checkpoint.get("continuation")
    if continuation is None:
        continuation = {
            "hint": "resume from the checkpoint value; inspect its remaining items or cursor before rerunning",
            "after_operations": checkpoint.get("after_operations", 0),
        }
    return {"partial": True, "checkpoint": checkpoint.get("value"), "continuation": continuation}


def _with_partial(result: dict[str, Any], receipt: dict[str, Any]) -> dict[str, Any]:
    partial = _partial_data(receipt)
    if partial is not None:
        result["data"] = partial
    return result


def _error_result(code: str, detail: str, script: str, receipt: dict[str, Any]) -> dict[str, Any]:
    return _with_partial({
        "surface": "",
        "revision": 0,
        "error": {"code": code, "detail": detail.splitlines()[0], **_script_error(detail, script)},
        "receipt": receipt,
    }, receipt)


def _start_sandbox(script: str, runtime_seconds: float) -> tuple[Any, Any, Any]:
    context = _sandbox_process_context()
    parent_connection, child_connection = context.Pipe()
    process = context.Process(target=_sandbox_child, args=(child_connection, script, runtime_seconds), daemon=True)
    process.start()
    child_connection.close()
    return process, parent_connection, context


def _answer_child_call(parent_connection: Any, message: tuple[Any, ...], bridge: _HostBridge) -> bool:
    _tag, op, payload = message
    response = bridge(str(op), str(payload))
    try:
        parent_connection.send(("response", response))
        return True
    except (BrokenPipeError, OSError):
        return False


def _stop_sandbox(process: Any, timed_out: bool) -> None:
    if timed_out and process.is_alive():
        process.terminate()
    process.join(timeout=1.0)
    if process.is_alive():
        process.kill()
        process.join(timeout=1.0)


def _drive_sandbox(process: Any, parent_connection: Any, bridge: _HostBridge, runtime_seconds: float) -> tuple[dict[str, Any] | None, bool]:
    final = None
    deadline = time.monotonic() + runtime_seconds
    while time.monotonic() < deadline:
        if parent_connection.poll(0.05):
            try:
                message = parent_connection.recv()
            except (EOFError, OSError):
                break
            tag = message[0] if isinstance(message, tuple) and message else ""
            if tag == "call" and not _answer_child_call(parent_connection, message, bridge):
                break
            if tag == "final":
                final = dict(message[1])
                break
        if not process.is_alive() and not parent_connection.poll():
            break
    timed_out = final is None and process.is_alive()
    _stop_sandbox(process, timed_out)
    return final, timed_out


def _output_limit_result(receipt: dict[str, Any]) -> dict[str, Any]:
    return _with_partial({
        "surface": "",
        "revision": 0,
        "error": {
            "code": "output_limit",
            "detail": f"the script return value exceeds the {MAX_OUTPUT_CHARS} character output limit; return a smaller aggregate or selected fields",
        },
        "receipt": receipt,
    }, receipt)


def _success_result(final: dict[str, Any], script: str, receipt: dict[str, Any], fallback_ms: int) -> dict[str, Any]:
    result_json = str(final.get("result_json") or "null")
    if len(result_json) > MAX_OUTPUT_CHARS:
        return _output_limit_result(receipt)
    try:
        result = json.loads(result_json)
    except json.JSONDecodeError as exc:
        return _error_result("script_error", f"script return value is not JSON-serializable: {exc}", script, receipt)
    return {
        "surface": "",
        "revision": 0,
        "kind": "run",
        "data": {"returned": result, "elapsed_ms": final.get("elapsed_ms", fallback_ms)},
        "receipt": receipt,
    }


def _final_script_error(final: dict[str, Any], script: str, receipt: dict[str, Any]) -> dict[str, Any]:
    if final.get("status") == "script_error":
        error = dict(final.get("script_error") or {})
        detail = f"{error.get('message', 'script failed')}\n{error.get('stack', '')}"
        return _with_partial({
            "surface": "",
            "revision": 0,
            "error": {
                "code": "script_error",
                "detail": error.get("message", "script failed"),
                **_script_error(detail, script),
                **_operation_error_context(error),
            },
            "receipt": receipt,
        }, receipt)
    return _error_result("script_error", str(final.get("detail") or "script failed"), script, receipt)


def _invalid_script_result(core: Any, script: str) -> dict[str, Any] | None:
    if not isinstance(script, str) or not script.strip():
        return core._error_envelope("", ServerError("invalid_argument", "script must be a non-empty JavaScript async function body"), tool="run")
    if len(script) > MAX_SCRIPT_CHARS:
        return core._error_envelope("", ServerError("invalid_argument", f"script is over the {MAX_SCRIPT_CHARS} character limit"), tool="run")
    return None


def run_script(core: Any, script: str) -> dict[str, Any]:
    """Run one JavaScript async function body in a capabilityless QuickJS sandbox process."""
    invalid = _invalid_script_result(core, script)
    if invalid is not None:
        return invalid
    bridge = _HostBridge(core)
    started = time.monotonic()
    configured_timeout = getattr(core, "code_timeout_seconds", None)
    runtime_seconds = float(configured_timeout if configured_timeout is not None else MAX_RUNTIME_SECONDS)
    process, parent_connection, _context = _start_sandbox(script, runtime_seconds)
    try:
        final, timed_out = _drive_sandbox(process, parent_connection, bridge, runtime_seconds)
    finally:
        try:
            parent_connection.close()
        except Exception:
            pass
    receipt = bridge.receipt(runtime_seconds)
    if timed_out:
        return _error_result("timeout", f"script exceeded the {runtime_seconds:g} second sandbox time limit and was terminated", script, receipt)
    if final is None:
        result = core._error_envelope("", ServerError("internal_error", "code-mode sandbox exited before returning a result"), tool="run")
        result["receipt"] = receipt
        return _with_partial(result, receipt)
    if final.get("status") == "ok":
        return _success_result(final, script, receipt, int((time.monotonic() - started) * 1000))
    return _final_script_error(final, script, receipt)
