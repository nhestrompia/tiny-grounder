"""Browser-side JavaScript probes used by the Playwright web adapter."""

NODE_STATE_JS = r"""(uid) => {
  const find = window.__grounderFindNode;
  const el = typeof find === "function" ? find(uid) : null;
  if (!el) return null;
  const up = (n) => n.parentElement || (n.getRootNode() && n.getRootNode().host) || null;
  const flat = (s) => (s || "").replace(/\s+/g, " ").trim();
  const visible = (node) => {
    if (!node || node.nodeType !== 1) return false;
    if (typeof node.checkVisibility === "function") {
      try { return node.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }); } catch (e) {}
    }
    const r = node.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const type = (el.getAttribute("type") || "").toLowerCase();
  const autocomplete = (el.getAttribute("autocomplete") || "").toLowerCase();
  const secure = type === "password" || /password|cc-|one-time-code/.test(autocomplete);
  const labels = el.labels ? [...el.labels].map((label) => flat(label.innerText || label.textContent)).filter(Boolean).join(" ") : "";
  const own = flat(el.innerText !== undefined ? el.innerText : el.textContent);
  const label = flat(el.getAttribute("aria-label")) || labels || flat(el.getAttribute("placeholder")) ||
    flat(el.getAttribute("title")) || own || flat(el.getAttribute("value"));
  const dialogs = [...document.querySelectorAll('dialog[open],[role="dialog"],[aria-modal="true"]')].filter(visible);
  const owner = dialogs.length ? dialogs.some((dialog) => dialog === el || dialog.contains(el)) : true;
  const r = el.getBoundingClientRect();
  const submitsForm = el.matches("input[type=submit],input[type=image]") ||
    (el.tagName === "BUTTON" && !!el.form && el.type === "submit");
  const value = !secure && ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName) ? el.value : null;
  const ariaChecked = el.getAttribute("aria-checked");
  const ariaSelected = el.getAttribute("aria-selected");
  const optionLike = el.tagName === "OPTION" || flat(el.getAttribute("role")).split(" ")[0] === "option";
  const classSelected = optionLike && el.classList && el.classList.contains("selected");
  return {
    exists: true,
    tag: el.tagName.toLowerCase(),
    type,
    role: flat(el.getAttribute("role")).split(" ")[0] || "",
    text: label.slice(0, 160),
    enabled: !el.matches(":disabled") && !el.closest('[aria-disabled="true"],[disabled]'),
    checked: "checked" in el ? !!el.checked : ariaChecked === "true" ? true : ariaChecked === "false" ? false : null,
    selected: "selected" in el ? !!el.selected : ariaSelected === "true" || classSelected ? true : ariaSelected === "false" ? false : null,
    expanded: el.getAttribute("aria-expanded") === "true" ? true : el.getAttribute("aria-expanded") === "false" ? false : null,
    value,
    selected_option: el.tagName === "SELECT" && el.selectedOptions && el.selectedOptions.length ? flat(el.selectedOptions[0].innerText || el.selectedOptions[0].textContent) : null,
    options: el.tagName === "SELECT" ? [...el.options].slice(0, 80).map((option) => ({
      value: option.value,
      label: flat(option.innerText || option.textContent),
      selected: !!option.selected,
      disabled: !!option.disabled,
    })) : null,
    href: el.href || el.getAttribute("href") || "",
    password: secure,
    is_select: el.tagName === "SELECT",
    submits_form: submitsForm,
    is_text: el.tagName === "TEXTAREA" || el.isContentEditable ||
      (el.tagName === "INPUT" && !["button", "submit", "reset", "image", "file", "color", "checkbox", "radio", "range", "hidden"].includes(type)),
    box: [r.left, r.top, r.width, r.height],
    document_box: [r.left + scrollX, r.top + scrollY, r.width, r.height],
    modal_owner: owner,
    visible: visible(el),
  };
}"""

NODE_PROBE_JS = r"""(uid) => {
  const find = window.__grounderFindNode;
  const el = typeof find === "function" ? find(uid) : null;
  if (!el) return { ok: false, reason: "the backing DOM node is gone" };
  try { el.scrollIntoView({ block: "center", inline: "center", behavior: "instant" }); }
  catch (e) { el.scrollIntoView({ block: "center", inline: "center" }); }
  let clickTarget = el;
  if (el.tagName === "INPUT" && ["checkbox", "radio"].includes((el.type || "").toLowerCase()) && el.labels && el.labels.length) {
    const label = el.labels[0];
    const inputRect = el.getBoundingClientRect();
    const labelRect = label.getBoundingClientRect();
    if ((inputRect.width < 2 || inputRect.height < 2) && labelRect.width >= 2 && labelRect.height >= 2) clickTarget = label;
  }
  const r = clickTarget.getBoundingClientRect();
  const x = r.left + r.width / 2;
  const y = r.top + r.height / 2;
  if (!r.width || !r.height || x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) {
    return { ok: false, reason: "the element is outside the viewport", x, y };
  }
  let hit = document.elementFromPoint(x, y);
  const labelHit = hit && hit.closest && hit.closest("label") && hit.closest("label").control === el;
  const same = hit && (hit === clickTarget || clickTarget.contains(hit) || hit.contains(clickTarget) || labelHit);
  if (!same) {
    return { ok: false, reason: "another element covers the target", x, y, hit: hit && hit.tagName };
  }
  return { ok: true, x, y };
}"""

META_JS = r"""() => {
  const flat = (s) => (s || "").replace(/\s+/g, " ").trim();
  const visible = (node) => {
    if (!node) return false;
    if (typeof node.checkVisibility === "function") {
      try { return node.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }); } catch (e) {}
    }
    const r = node.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const active = document.activeElement;
  const dialogs = [...document.querySelectorAll('dialog[open],[role="dialog"],[aria-modal="true"]')].filter(visible);
  const alerts = [...document.querySelectorAll('[role="alert"],[aria-live="assertive"],.alert,.message.notice,.message.error')].filter(visible)
    .map((node) => flat(node.innerText || node.textContent).slice(0, 160)).filter(Boolean);
  return {
    url: location.href,
    title: document.title,
    focus: active && active !== document.body ? {
      tag: active.tagName ? active.tagName.toLowerCase() : "",
      text: flat(active.getAttribute && (active.getAttribute("aria-label") || active.getAttribute("placeholder") || active.innerText)).slice(0, 80),
    } : null,
    dialog_count: dialogs.length,
    dialog_text: dialogs.length ? flat(dialogs[dialogs.length - 1].innerText).slice(0, 160) : "",
    alerts,
    scroll: [scrollX, scrollY],
    viewport: [innerWidth, innerHeight],
    device_pixel_ratio: devicePixelRatio || 1,
  };
}"""


STATIC_COLLECTIONS_JS = r"""async ({urls, concurrency, maxBytes, maxRows}) => {
  const flat = (s) => (s || "").replace(/\s+/g, " ").trim();
  const cut = (s, n) => flat(s).slice(0, n);
  const textOf = (node) => flat(node && node.textContent);

  function concatChunks(chunks, total) {
    const out = new Uint8Array(total);
    let offset = 0;
    for (const chunk of chunks) { out.set(chunk, offset); offset += chunk.length; }
    return out;
  }

  async function readLimited(response) {
    if (!response.body) {
      const text = await response.text();
      if (new TextEncoder().encode(text).length > maxBytes) throw new Error(`response exceeds ${maxBytes} bytes`);
      return text;
    }
    const reader = response.body.getReader();
    const chunks = [];
    let total = 0;
    for (;;) {
      const part = await reader.read();
      if (part.done) break;
      total += part.value.length;
      if (total > maxBytes) {
        try { await reader.cancel(); } catch (e) {}
        throw new Error(`response exceeds ${maxBytes} bytes`);
      }
      chunks.push(part.value);
    }
    return new TextDecoder().decode(concatChunks(chunks, total));
  }

  function tableRows(table, aria) {
    if (aria) {
      return [...table.querySelectorAll('[role="row"]')].filter((row) =>
        row.closest('[role="table"],[role="grid"],[role="treegrid"]') === table);
    }
    return [...table.querySelectorAll("tr")].filter((row) => row.closest("table") === table && !row.closest("tfoot"));
  }

  function rowCells(row, aria) {
    if (aria) {
      return [...row.querySelectorAll('[role="columnheader"],[role="rowheader"],[role="gridcell"],[role="cell"]')]
        .filter((cell) => cell.closest('[role="row"]') === row);
    }
    return [...row.children].filter((cell) => cell.tagName === "TH" || cell.tagName === "TD");
  }

  function buildGrid(table, aria) {
    const rows = tableRows(table, aria);
    const grid = [];
    const carry = new Map();
    let maxCols = 0;
    for (const row of rows) {
      const arr = [];
      for (const [col, span] of carry) arr[col] = span.obj;
      let col = 0;
      for (const cell of rowCells(row, aria)) {
        while (arr[col]) col++;
        const colspan = Math.max(1, parseInt(cell.getAttribute("colspan") || cell.getAttribute("aria-colspan") || "1", 10) || 1);
        const rowspan = Math.max(1, parseInt(cell.getAttribute("rowspan") || cell.getAttribute("aria-rowspan") || "1", 10) || 1);
        const role = (cell.getAttribute("role") || "").toLowerCase();
        const obj = { node: cell, header: cell.tagName === "TH" || role === "columnheader" || role === "rowheader" };
        for (let i = 0; i < colspan; i++) {
          arr[col + i] = obj;
          if (rowspan > 1) carry.set(col + i, { obj, remaining: rowspan });
        }
        col += colspan;
      }
      maxCols = Math.max(maxCols, arr.length);
      grid.push(arr);
      for (const [c, span] of [...carry]) {
        span.remaining -= 1;
        if (span.remaining <= 0) carry.delete(c);
      }
    }
    return { rows, grid, maxCols };
  }

  function headerRows(rows, grid) {
    let count = 0;
    while (count < Math.min(3, grid.length)) {
      const distinct = [...new Set((grid[count] || []).filter(Boolean))];
      if (!distinct.length) break;
      if (distinct.filter((obj) => obj.header).length / distinct.length < 0.5) break;
      count++;
    }
    return count;
  }

  function columnIds(labels) {
    const used = new Map();
    return labels.map((label, index) => {
      const base = (label.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || `c${index + 1}`);
      const count = used.get(base) || 0;
      used.set(base, count + 1);
      return count ? `${base}-${count + 1}` : base;
    });
  }

  function hrefOf(root, baseUrl) {
    const a = root && root.querySelector ? root.querySelector("a[href]") : null;
    if (!a) return "";
    try { return new URL(a.getAttribute("href"), baseUrl).href; }
    catch (e) { return a.getAttribute("href") || ""; }
  }

  function rowKey(row, index, used, baseUrl) {
    const source = flat(row.getAttribute("id")) || flat(row.getAttribute("data-id")) ||
      flat(row.getAttribute("data-row-id")) || flat(row.getAttribute("data-entity-id"));
    const control = row.querySelector('input[type="checkbox"][value],input[type="radio"][value],[data-product-id]');
    const controlId = control ? flat(control.getAttribute("value") || control.getAttribute("data-product-id")) : "";
    const href = hrefOf(row, baseUrl);
    let key = source || controlId || href || `row-${index}`;
    const quality = source || controlId ? "source_id" : href ? "href" : "position";
    if (!used.has(key)) { used.add(key); return [key, quality]; }
    let n = 2;
    while (used.has(`${key}#${n}`)) n++;
    key = `${key}#${n}`;
    used.add(key);
    return [key, quality];
  }

  function labelFor(table) {
    const aria = flat(table.getAttribute("aria-label")) || flat(table.getAttribute("summary"));
    if (aria) return cut(aria, 80);
    const caption = table.querySelector("caption");
    if (caption && textOf(caption)) return cut(textOf(caption), 80);
    for (let node = table.parentElement, depth = 0; node && depth < 4; node = node.parentElement, depth++) {
      const label = node.querySelector(":scope > .block-title, :scope > .order-title, :scope > legend, :scope > .legend");
      if (label && textOf(label) && textOf(label) !== textOf(node)) return cut(textOf(label), 80);
    }
    const headings = [...table.ownerDocument.querySelectorAll("h1,h2,h3,h4,h5,h6,[role=heading]")];
    const before = headings.filter((h) => !!(h.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING));
    return before.length ? cut(textOf(before[before.length - 1]), 80) : "";
  }

  function makeCell(column, node, baseUrl) {
    return {
      column,
      text: cut(textOf(node), 160),
      value: null,
      unit: "",
      state: {},
      ref: null,
      href: hrefOf(node, baseUrl),
    };
  }

  function extractTable(table, index, baseUrl) {
    const role = (table.getAttribute("role") || "").toLowerCase();
    const aria = ["table", "grid", "treegrid"].includes(role);
    const { rows, grid, maxCols } = buildGrid(table, aria);
    if (!rows.length || !maxCols) return null;
    const headers = headerRows(rows, grid);
    if (headers >= rows.length) return null;
    const labels = [];
    for (let col = 0; col < maxCols; col++) {
      let label = "";
      for (let r = headers - 1; r >= 0; r--) {
        const obj = grid[r] && grid[r][col];
        if (!obj || (col > 0 && grid[r][col - 1] === obj)) continue;
        label = textOf(obj.node) || label;
        if (label) break;
      }
      labels.push(cut(label, 80));
    }
    const ids = columnIds(labels);
    const used = new Set();
    const outRows = [];
    const links = {};
    for (let r = headers; r < rows.length && outRows.length < maxRows; r++) {
      if (rows[r].closest("thead")) continue;
      const arr = grid[r] || [];
      const cells = [];
      for (let col = 0; col < maxCols; col++) {
        const obj = arr[col];
        cells.push(obj && !(col > 0 && arr[col - 1] === obj) ? makeCell(ids[col], obj.node, baseUrl) : {
          column: ids[col], text: "", value: null, unit: "", state: {}, ref: null, href: "",
        });
      }
      const [key, quality] = rowKey(rows[r], outRows.length, used, baseUrl);
      const href = hrefOf(rows[r], baseUrl);
      if (href) links[key] = href;
      outRows.push({ key, key_quality: quality, cells, actions: [] });
    }
    if (!outRows.length) return null;
    return {
      id: `table-${index}`,
      kind: role === "grid" || role === "treegrid" || table.classList.contains("data-grid") ? "grid" : "table",
      label: labelFor(table),
      columns: ids.map((id, i) => ({ id, label: labels[i] })),
      rows: outRows,
      links,
      coverage: { seen: outRows.length, total: outRows.length, complete: rows.length - headers <= maxRows, state: "loaded" },
      pager: null,
      sort: "",
      filter: "",
    };
  }

  function extractCollections(html, url) {
    const doc = new DOMParser().parseFromString(html, "text/html");
    const tables = [...doc.querySelectorAll('table,[role="table"],[role="grid"],[role="treegrid"]')];
    return {
      title: doc.title || "",
      collections: tables.map((table, index) => extractTable(table, index + 1, url)).filter(Boolean),
    };
  }

  async function fetchOne(url) {
    try {
      const response = await fetch(url, {
        method: "GET",
        credentials: "same-origin",
        redirect: "follow",
        headers: { "accept": "text/html,application/xhtml+xml" },
      });
      const finalUrl = response.url || url;
      if (new URL(finalUrl).origin !== location.origin) {
        return { url, ok: false, error: `redirect left the same origin: ${finalUrl}` };
      }
      const type = response.headers.get("content-type") || "";
      if (!response.ok) return { url, finalUrl, ok: false, status: response.status, error: `HTTP ${response.status}` };
      if (!/html|xml|^$/.test(type)) return { url, finalUrl, ok: false, status: response.status, error: `unsupported content-type ${type}` };
      const html = await readLimited(response);
      return { url, finalUrl, ok: true, status: response.status, bytes: html.length, ...extractCollections(html, finalUrl) };
    } catch (error) {
      return { url, ok: false, error: String((error && error.message) || error) };
    }
  }

  async function runPool() {
    const out = new Array(urls.length);
    let next = 0;
    async function worker() {
      while (next < urls.length) {
        const index = next++;
        out[index] = await fetchOne(urls[index]);
      }
    }
    const workers = Math.max(1, Math.min(concurrency, urls.length));
    await Promise.all(Array.from({ length: workers }, worker));
    return out;
  }

  return await runPool();
}"""
