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


STATIC_COLLECTIONS_CORE_JS = r"""  const flat = (s) => (s || "").replace(/\s+/g, " ").trim();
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

  function linkDetails(root, baseUrl) {
    if (!root || !root.querySelectorAll) return [];
    const nodes = [];
    if (root.matches && root.matches("a[href]")) nodes.push(root);
    nodes.push(...root.querySelectorAll("a[href]"));
    const out = [];
    const seen = new Set();
    for (const node of nodes) {
      if (staticHidden(node)) continue;
      const href = staticHref(node, baseUrl);
      if (!href || seen.has(href)) continue;
      seen.add(href);
      const label = textOf(node) || flat(node.getAttribute("aria-label")) || flat(node.getAttribute("title"));
      out.push({ href, text: cut(label, 80) });
      if (out.length >= 6) break;
    }
    return out;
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
      const label = node.querySelector(":scope > .block-title, :scope > .order-title, :scope > .admin__page-section-title .title, :scope > legend, :scope > .legend");
      if (label && textOf(label) && textOf(label) !== textOf(node)) return cut(textOf(label), 80);
    }
    const headings = [...table.ownerDocument.querySelectorAll("h1,h2,h3,h4,h5,h6,[role=heading]")];
    const before = headings.filter((h) => !!(h.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING));
    return before.length ? cut(textOf(before[before.length - 1]), 80) : "";
  }


  function currencyCodeForSymbol(symbol) {
    if (symbol === "€") return "EUR";
    if (symbol === "£") return "GBP";
    if (symbol === "₹") return "INR";
    if (symbol === "₩") return "KRW";
    if (symbol === "₽") return "RUB";
    const documentLocale = flat(document.documentElement.getAttribute("lang"));
    const locale = documentLocale.includes("-") ? documentLocale : (flat(navigator.language) || documentLocale);
    const region = (locale.split("-")[1] || "").toUpperCase();
    if (symbol === "$") return { US: "USD", CA: "CAD", AU: "AUD", NZ: "NZD", HK: "HKD", SG: "SGD" }[region] || "";
    if (symbol === "¥") {
      if (region === "JP") return "JPY";
      if (region === "CN") return "CNY";
    }
    return "";
  }

  function makeCell(column, node, baseUrl) {
    const text = textOf(node);
    const money = text.match(/([$€£¥₹₩₽])\s*-?\d/) || text.match(/-?\d[\d,]*(?:\.\d+)?\s*([$€£¥₹₩₽])/);
    const currency = money ? currencyCodeForSymbol(money[1]) : "";
    const links = linkDetails(node, baseUrl);
    const state = currency ? { currency } : {};
    if (links.length) state.links = links;
    return {
      column,
      text,
      value: null,
      unit: money ? money[1] : "",
      state,
      ref: null,
      href: links.length ? links[0].href : hrefOf(node, baseUrl),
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


  function staticHidden(node) {
    for (let n = node; n && n.nodeType === 1; n = n.parentElement) {
      if (n.hidden || n.getAttribute("aria-hidden") === "true") return true;
      const style = (n.getAttribute("style") || "").toLowerCase();
      if (/display\s*:\s*none|visibility\s*:\s*hidden/.test(style)) return true;
    }
    return false;
  }

  function parseNumberUnit(text) {
    const s = flat(text);
    let m = s.match(/([$€£¥₹₩₽])\s*(-?\d[\d,]*(?:\.\d+)?)/) || s.match(/(-?\d[\d,]*(?:\.\d+)?)\s*([$€£¥₹₩₽])/);
    if (m) {
      const currency = m[1].match(/[$€£¥₹₩₽]/) ? m[1] : m[2];
      const number = m[1].match(/[$€£¥₹₩₽]/) ? m[2] : m[1];
      return { value: parseFloat(number.replace(/,/g, "")), unit: currency };
    }
    m = s.match(/^(-?\d[\d,]*(?:\.\d+)?)\s*(mm|cm|m|km|in|inch|inches|ft|foot|feet|oz|lb|lbs|g|kg|ml|l)\b\.?$/i);
    if (m) return { value: parseFloat(m[1].replace(/,/g, "")), unit: m[2].toLowerCase() };
    if (/^-?\d[\d,]*(?:\.\d+)?$/.test(s)) return { value: parseFloat(s.replace(/,/g, "")), unit: "" };
    return { value: null, unit: "" };
  }

  function percentOfRating(node) {
    const title = flat(node.getAttribute("title"));
    let m = title.match(/(\d+(?:\.\d+)?)\s*%/) || textOf(node).match(/(\d+(?:\.\d+)?)\s*%/);
    if (m) return parseFloat(m[1]);
    const bar = node.querySelector("span[style*=width]");
    m = bar && (bar.getAttribute("style") || "").match(/width\s*:\s*(\d+(?:\.\d+)?)%/i);
    return m ? parseFloat(m[1]) : null;
  }

  function staticReviewCount(item) {
    const node = [...item.querySelectorAll('.reviews-actions a,a[href*="#reviews"],a[href*="/review/"]')]
      .find((candidate) => !staticHidden(candidate) && /(\d+)\s+reviews?\b/i.test(textOf(candidate)));
    if (!node) return null;
    const text = textOf(node).replace(/\s+/g, " ");
    const count = text.match(/(\d+)\s+reviews?\b/i);
    return count ? { text, value: parseInt(count[1], 10) } : null;
  }

  function staticHref(node, baseUrl) {
    if (!node) return "";
    try { return new URL(node.getAttribute("href"), baseUrl).href; }
    catch (e) { return node.getAttribute("href") || ""; }
  }

  function staticCardFields(item, baseUrl) {
    const fields = [];
    const add = (id, label, text, extra = {}) => {
      text = flat(text);
      if (!text && (extra.value === null || extra.value === undefined)) return;
      fields.push({ id, label, text, value: null, unit: "", state: {}, href: "", ...extra });
    };
    const links = [...item.querySelectorAll("a[href]")].filter((a) => !staticHidden(a) && textOf(a));
    const titleLink = links.find((a) => /product-item-link|title|name|review/i.test(`${a.className} ${a.id}`)) || links[0];
    const titleNode = titleLink || item.querySelector('h1,h2,h3,h4,h5,strong,[class*="title"],[class*="name"]');
    if (titleNode && textOf(titleNode)) {
      const titleLinks = linkDetails(item, baseUrl).slice(0, 6);
      add("title", "Title", textOf(titleNode), {
        href: staticHref(titleLink, baseUrl),
        state: titleLinks.length ? { links: titleLinks } : {},
      });
    }
    const priceNode = [...item.querySelectorAll('.price,[data-price-amount],[class*="price"]')].find((node) => {
      const raw = textOf(node) || node.getAttribute("data-price-amount") || "";
      return !staticHidden(node) && parseNumberUnit(raw).value !== null;
    });
    if (priceNode) {
      const raw = textOf(priceNode) || priceNode.getAttribute("data-price-amount") || "";
      const parsed = parseNumberUnit(raw);
      const currency = currencyCodeForSymbol(parsed.unit);
      add("price", "Price", raw, { value: parsed.value, unit: parsed.unit, state: currency ? { currency } : {} });
    }
    const ratingNode = item.querySelector(".rating-result");
    const percent = ratingNode ? percentOfRating(ratingNode) : null;
    if (ratingNode && percent !== null) {
      add("rating", "Rating", `${percent}%`, {
        value: Math.round((percent * 5) / 100 * 100) / 100,
        unit: "stars",
        state: { percent, of: 5 },
      });
    }
    const reviewCount = staticReviewCount(item);
    if (reviewCount) add("review_count", "Review Count", reviewCount.text, { value: reviewCount.value, unit: "reviews" });
    const author = item.querySelector('[class*="author"],[itemprop="author"]');
    if (author && textOf(author)) add("author", "Author", textOf(author).replace(/^(reviewed?\s+by|by|author)\s*:?\s*/i, ""));
    const date = item.querySelector("time,[class*='date']");
    if (date && textOf(date)) add("date", "Date", date.getAttribute("datetime") || textOf(date).replace(/^(posted\s+on|date)\s*:?\s*/i, ""));
    const content = item.querySelector('.review-content,[itemprop="reviewBody"],[class*="review-body"]');
    if (content && textOf(content)) add("content", "Content", textOf(content));
    return fields;
  }

  function staticRowKey(item, index, href, used) {
    const source = flat(item.getAttribute("id")) || flat(item.getAttribute("data-id")) || flat(item.getAttribute("data-product-id")) ||
      flat((item.querySelector("[data-product-id],[data-id]") || {}).dataset && (item.querySelector("[data-product-id]") || item.querySelector("[data-id]")).getAttribute("data-product-id"));
    let key = source || href || `row-${index}`;
    let quality = source ? "source_id" : href ? "href" : "position";
    if (!used.has(key)) { used.add(key); return [key, quality]; }
    let n = 2;
    while (used.has(`${key}#${n}`)) n++;
    key = `${key}#${n}`;
    used.add(key);
    return [key, quality];
  }

  function staticCollectionLabel(container) {
    const headings = [...container.ownerDocument.querySelectorAll("h1,h2,h3,h4,h5,h6,[role=heading]")];
    const before = headings.filter((h) => !!(h.compareDocumentPosition(container) & Node.DOCUMENT_POSITION_FOLLOWING));
    return before.length ? cut(textOf(before[before.length - 1]), 80) : cut(flat(container.getAttribute("aria-label")), 80);
  }

  function extractCards(doc, indexStart, baseUrl, maxRows) {
    const out = [];
    const used = [];
    const containers = [...doc.querySelectorAll('ol,ul,div,section,main,[role="list"]')];
    for (const container of containers) {
      const groups = new Map();
      for (const child of [...container.children]) {
        if (staticHidden(child) || child.matches("script,style,template")) continue;
        const cls = [...child.classList].sort().join(".");
        const shape = [...child.children].slice(0, 5).map((node) => node.tagName).join("|");
        const sig = cls ? `${child.tagName}.${cls}` : `${child.tagName}/${shape}`;
        if (!groups.has(sig)) groups.set(sig, []);
        groups.get(sig).push(child);
      }
      const matches = [...groups.values()].filter((items) => items.length >= 2).sort((a, b) => b.length - a.length);
      for (const items of matches) {
        if (items.some((item) => used.some((seen) => seen === item || seen.contains(item)))) continue;
        if (items.some((item) => item.closest("table") || item.querySelector(":scope > table"))) continue;
        const rows = [];
        const links = {};
        const columnIds = [];
        const usedKeys = new Set();
        for (const [index, item] of items.entries()) {
          if (rows.length >= maxRows) break;
          const fields = staticCardFields(item, baseUrl);
          if (!fields.length) continue;
          for (const field of fields) if (!columnIds.includes(field.id)) columnIds.push(field.id);
          const firstLink = item.querySelector("a[href]");
          const href = staticHref(firstLink, baseUrl);
          const [key, quality] = staticRowKey(item, rows.length, href, usedKeys);
          if (href) links[key] = href;
          rows.push({
            key,
            key_quality: quality,
            cells: fields.map((field) => ({
              column: field.id, text: field.text, value: field.value, unit: field.unit,
              state: field.state, ref: null, href: field.href || "",
            })),
            actions: [],
          });
        }
        const structured = rows.some((row) => row.cells.some((cell) => cell.column !== "title" && cell.column !== "text"));
        if (rows.length < 2 || !structured) continue;
        const amount = textOf(container.parentElement || container).match(/Items\s+\d[\d,]*\s*[-–]\s*\d[\d,]*\s+of\s+(\d[\d,]*)/i) ||
          textOf(doc.body).match(/(\d[\d,]*)\s+records\s+found/i);
        const total = amount ? parseInt(amount[1].replace(/,/g, ""), 10) : rows.length;
        out.push({
          id: `cards-${indexStart + out.length}`,
          kind: "cards",
          label: staticCollectionLabel(container),
          columns: columnIds.map((id) => ({ id, label: id.replace(/[-_]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()) })),
          rows,
          links,
          coverage: { seen: rows.length, total, complete: rows.length >= total, state: "loaded" },
          pager: null,
          sort: "",
          filter: "",
        });
        used.push(...items);
        break;
      }
    }
    return out;
  }

  function staticPagination(doc, baseUrl) {
    const controls = [...doc.querySelectorAll("a[href],button")];
    const next = controls.find((node) => {
      const label = flat(node.textContent).toLowerCase();
      const meta = `${flat(node.getAttribute("aria-label"))} ${flat(node.getAttribute("title"))}`.toLowerCase();
      return /^(?:go to\s+)?(?:page\s+)?next(?:\s+page)?$/.test(label) || /^(?:go to\s+)?(?:page\s+)?next(?:\s+page)?$/.test(meta) || ["›", "»", ">"].includes(label);
    });
    const body = textOf(doc.body);
    const amount = body.match(/Items\s+\d[\d,]*\s*[-–]\s*\d[\d,]*\s+of\s+(\d[\d,]*)/i) || body.match(/(\d[\d,]*)\s+records\s+found/i);
    return {
      next_url: next && next.getAttribute("href") ? staticHref(next, baseUrl) : "",
      total: amount ? parseInt(amount[1].replace(/,/g, ""), 10) : null,
    };
  }

  function extractCollections(html, url) {
    const doc = new DOMParser().parseFromString(html, "text/html");
    const tables = [...doc.querySelectorAll('table,[role="table"],[role="grid"],[role="treegrid"]')];
    const collections = tables.map((table, index) => extractTable(table, index + 1, url)).filter(Boolean);
    collections.push(...extractCards(doc, collections.length + 1, url, maxRows));
    return {
      title: doc.title || "",
      collections,
      pagination: staticPagination(doc, url),
    };
  }

"""


STATIC_PARSE_COLLECTIONS_JS = (
    r"""({items, maxRows}) => {
"""
    + STATIC_COLLECTIONS_CORE_JS
    + r"""
  return items.map((item) => {
    if (!item || item.ok !== true || typeof item.html !== "string") return item;
    const { html, ...meta } = item;
    try {
      return { ...meta, ...extractCollections(html, meta.finalUrl || meta.url) };
    } catch (error) {
      return { ...meta, ok: false, error: `static extraction failed: ${(error && error.message) || error}` };
    }
  });
}"""
)


STATIC_COLLECTIONS_JS = (
    r"""async ({urls, concurrency, maxBytes, maxRows}) => {
"""
    + STATIC_COLLECTIONS_CORE_JS
    + r"""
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
)

STATIC_LINKED_TEXT_JS = (
    r"""({items, terms}) => {
"""
    + STATIC_COLLECTIONS_CORE_JS
    + r"""
  function linkedMainText(doc) {
    const root = doc.querySelector('main,[role="main"],article,[role="article"]') || doc.body;
    if (!root) return "";
    const noise = [
      "script", "style", "noscript", "template", "svg", "canvas", "select", "button", "form",
      "nav", "header", "footer",
      '[class*="breadcrumb" i]', '[id*="breadcrumb" i]',
      '[class*="related" i]', '[id*="related" i]', '[data-testid*="related" i]',
      '[class*="recommend" i]', '[id*="recommend" i]', '[data-testid*="recommend" i]',
      '[class*="upsell" i]', '[id*="upsell" i]', "[hidden]", '[aria-hidden="true"]',
    ].join(",");
    const walker = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        const parent = node.parentElement;
        if (!parent || parent.closest(noise) || staticHidden(parent)) return NodeFilter.FILTER_REJECT;
        return flat(node.nodeValue) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
      },
    });
    const parts = [];
    let chars = 0;
    for (let node = walker.nextNode(); node && chars < 40000; node = walker.nextNode()) {
      const text = flat(node.nodeValue);
      if (!text) continue;
      parts.push(text);
      chars += text.length + 1;
    }
    return flat(parts.join(" "));
  }

  function escapeLiteral(text) {
    return String(text).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function linkedSnippets(text, terms) {
    const wanted = [...new Set((terms || []).map((term) => flat(term)).filter(Boolean))];
    const hits = [];
    for (const term of wanted) {
      const re = new RegExp(`(^|[^\\p{L}\\p{N}_])${escapeLiteral(term)}`, "giu");
      for (let match = re.exec(text); match && hits.length < 24; match = re.exec(text)) {
        const start = match.index + match[1].length;
        const end = start + term.length;
        hits.push({ start, end });
        if (match.index === re.lastIndex) re.lastIndex += 1;
      }
    }
    hits.sort((a, b) => a.start - b.start || a.end - b.end);
    const chosen = [];
    for (const hit of hits) {
      if (chosen.some((existing) => hit.start < existing.end && hit.end > existing.start)) continue;
      chosen.push(hit);
    }
    const snippets = [];
    for (const hit of chosen) {
      const room = Math.max(40, 120 - (hit.end - hit.start));
      const before = Math.floor(room / 2);
      const start = Math.max(0, hit.start - before);
      const end = Math.min(text.length, hit.end + (room - (hit.start - start)));
      const prefix = start > 0 ? "…" : "";
      const suffix = end < text.length ? "…" : "";
      const snippet = `${prefix}${flat(text.slice(start, end))}${suffix}`;
      if (!snippets.includes(snippet)) snippets.push(snippet);
      if (snippets.length >= 2) break;
    }
    return snippets;
  }

  return items.map((item) => {
    if (!item || item.ok !== true || typeof item.html !== "string") return item;
    const { html, ...meta } = item;
    try {
      const doc = new DOMParser().parseFromString(html, "text/html");
      const text = linkedMainText(doc);
      return { ...meta, matches: linkedSnippets(text, terms) };
    } catch (error) {
      return { ...meta, ok: false, error: `static extraction failed: ${(error && error.message) || error}` };
    }
  });
}"""
)
