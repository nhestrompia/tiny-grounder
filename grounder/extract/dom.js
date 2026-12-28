() => {
  const MAX_ELEMENTS = 3000;
  const MAX_TEXT = 80;
  const MAX_CONTEXT = 120;
  const MAX_HREF = 200;
  const MAX_HEADING = 40;
  const MAX_ROW_TEXT = 300;
  const MAX_FRAME_DEPTH = 3;
  const SHOW_ELEMENT = 1;
  let unobservedRoots = 0;

  // Live node identity used by the MCP server. Numeric element ids remain per-snapshot projection
  // indices; this WeakMap identity is stable across repeated extractions of the same document and
  // disappears with it, so an old reference can never point at a different DOM node after navigation.
  const identityKey = "__grounderNodeIdentityV1";
  if (!globalThis[identityKey]) {
    Object.defineProperty(globalThis, identityKey, {
      value: { next: 1, nodes: new WeakMap() },
      configurable: false,
      enumerable: false,
      writable: false,
    });
  }
  const nodeIdentity = globalThis[identityKey];

  function formStateHash() {
    let hash = 0;
    let count = 0;
    for (const el of document.querySelectorAll("input,select,textarea")) {
      if (count >= 1000) break;
      const text = [
        el.tagName, el.getAttribute("type") || "", el.value || "",
        "checked" in el ? String(!!el.checked) : "",
        "selectedIndex" in el ? String(el.selectedIndex) : "",
      ].join("\u0001");
      for (let index = 0; index < text.length; index++) hash = (hash * 31 + text.charCodeAt(index)) | 0;
      count += 1;
    }
    return `${count}:${hash >>> 0}`;
  }

  function liveNodeId(el) {
    if (!nodeIdentity.nodes.has(el)) {
      nodeIdentity.nodes.set(el, `n${nodeIdentity.next++}`);
    }
    return nodeIdentity.nodes.get(el);
  }

  function findLiveNodeIn(root, uid, depth = 0) {
    if (!root || depth > MAX_FRAME_DEPTH) return null;
    const doc = root.ownerDocument || root;
    const walker = doc.createTreeWalker(root, SHOW_ELEMENT);
    for (let el = walker.nextNode(); el; el = walker.nextNode()) {
      if (nodeIdentity.nodes.get(el) === uid) return el;
      if (el.shadowRoot) {
        const found = findLiveNodeIn(el.shadowRoot, uid, depth);
        if (found) return found;
      }
      if ((el.tagName === "IFRAME" || el.tagName === "FRAME") && depth < MAX_FRAME_DEPTH) {
        try {
          const child = el.contentDocument;
          if (child && child.documentElement) {
            const found = findLiveNodeIn(child, uid, depth + 1);
            if (found) return found;
          }
        } catch (e) {
          // Cross-origin frames are not observable from this adapter.
        }
      }
    }
    return null;
  }

  Object.defineProperty(globalThis, "__grounderFindNode", {
    value: (uid) => findLiveNodeIn(document, uid),
    configurable: true,
    enumerable: false,
    writable: true,
  });

  const INTERACTIVE_ROLES = [
    "button", "link", "checkbox", "radio", "switch", "tab", "menuitem", "menuitemcheckbox",
    "menuitemradio", "option", "combobox", "textbox", "searchbox", "slider", "spinbutton", "treeitem",
  ];
  const CANDIDATE_SELECTOR = [
    "a[href]", "button", "input:not([type=hidden])", "select", "textarea", "summary", "[onclick]",
    "[contenteditable]:not([contenteditable=false])",
    ...INTERACTIVE_ROLES.map((r) => `[role="${r}"]`),
  ].join(",");
  const ROLE_ALIAS = {
    menuitemcheckbox: "menuitem", menuitemradio: "menuitem", spinbutton: "textbox",
    treeitem: "option", img: "image",
  };
  const VOCAB = new Set([
    "button", "link", "textbox", "searchbox", "checkbox", "radio", "switch", "combobox",
    "option", "tab", "menuitem", "slider", "image", "text", "other",
  ]);
  const BUTTON_INPUT_TYPES = new Set(["button", "submit", "reset", "image", "file", "color"]);
  const ROW_SELECTOR = "li,tr,article,[role=listitem],[role=row]";
  const SECTION_SELECTOR =
    "section,form,main,nav,aside,header,footer,[role=region],dialog";
  const HEADING_SELECTOR = "h1,h2,h3,h4,h5,h6,[role=heading]";
  const SKIP_LABEL_TAGS = new Set(["SELECT", "TEXTAREA", "SCRIPT", "STYLE"]);

  const vw = innerWidth;
  const vh = innerHeight;
  const sx = scrollX;
  const sy = scrollY;

  const flat = (s) => (s || "").replace(/\s+/g, " ").trim();
  // Cut to n UTF-16 units without leaving half of an emoji (a lone high surrogate) at the end.
  const cut = (s, n) => s.slice(0, n).replace(/[\uD800-\uDBFF]$/, "");
  const clip = (s, n) => cut(flat(s), n).trim();
  const round = (v, digits) => Math.round(v * 10 ** digits) / 10 ** digits;
  const parentOf = (n) => n.parentElement || n.getRootNode().host || null;
  const cursorOf = (el) => el.ownerDocument.defaultView.getComputedStyle(el).cursor;

  // ---- visibility ----------------------------------------------------------------------

  function isVisible(el) {
    if (typeof el.checkVisibility === "function") {
      return el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
    }
    const win = el.ownerDocument.defaultView;
    if (win.getComputedStyle(el).visibility !== "visible") return false;
    for (let n = el; n; n = parentOf(n)) {
      const cs = win.getComputedStyle(n);
      if (cs.display === "none" || parseFloat(cs.opacity) === 0) return false;
    }
    return true;
  }

  function labelTarget(hit, el) {
    const label = hit.closest && hit.closest("label");
    return !!label && label.control === el;
  }

  function hitsElement(el, x, y) {
    const hit = el.getRootNode().elementFromPoint(x, y);
    if (!hit) return false;
    return hit === el || el.contains(hit) || hit.contains(el) || labelTarget(hit, el) || underSmallBar(hit, el);
  }

  // A cookie notice or sticky header covering part of the viewport hides content that one scroll reveals (the click
  // path relocates and scrolls). Only a fixed/sticky layer smaller than half the viewport counts; a modal that covers
  // the page still hides what is behind it.
  function underSmallBar(hit, el) {
    const win = el.ownerDocument.defaultView;
    for (let n = hit; n && n.nodeType === 1; n = parentOf(n)) {
      if (n.contains(el)) return false;
      const pos = win.getComputedStyle(n).position;
      if (pos === "fixed" || pos === "sticky") {
        const r = n.getBoundingClientRect();
        return r.height * r.width < 0.5 * win.innerWidth * win.innerHeight && r.height < 0.35 * win.innerHeight;
      }
    }
    return false;
  }

  // ---- candidates ----------------------------------------------------------------------

  // 'semantic' for explicit interactive markup, 'cursor' for pointer-only leaves, else null.
  function candidateKind(el) {
    if (el.matches(CANDIDATE_SELECTOR)) return "semantic";
    const tabindex = el.getAttribute("tabindex");
    // A tabindex on a grouping container often exists only to make a form region focusable. Do not let that
    // container swallow real controls nested inside it; expose the controls instead.
    if (tabindex !== null && parseInt(tabindex, 10) >= 0 && !el.querySelector(CANDIDATE_SELECTOR)) return "semantic";
    if (isPointerLeaf(el)) return "cursor";
    return null;
  }

  function isPointerLeaf(el) {
    if (el.childElementCount > 2 || el.matches("html,body,svg,svg *")) return false;
    const parent = parentOf(el);
    if (!parent || cursorOf(el) !== "pointer" || cursorOf(parent) === "pointer") return false;
    return !el.querySelector(CANDIDATE_SELECTOR);
  }

  function hrefOf(el) {
    if (el.tagName !== "A" || !el.hasAttribute("href")) return "";
    let url;
    try {
      url = new URL(el.href);
    } catch (e) {
      return clip(el.getAttribute("href"), MAX_HREF);
    }
    const sameOrigin =
      url.origin === location.origin || (url.protocol === "file:" && location.protocol === "file:");
    return (sameOrigin ? url.pathname + url.search + url.hash : url.href).slice(0, MAX_HREF);
  }

  function visibleChoiceLabel(el) {
    if (el.tagName !== "INPUT" || !["checkbox", "radio"].includes((el.type || "").toLowerCase()) || !el.labels || !el.labels.length) return null;
    const label = el.labels[0];
    return label && isVisible(label) ? label : null;
  }

  // Returns a measured entry, or null when the element is hidden, empty or covered.
  // Native choice inputs are often visually hidden inside a large visible label; keep the input's semantic
  // identity but measure the label proxy users actually see and click.
  function measure(el, kind, ctx) {
    const proxy = visibleChoiceLabel(el);
    const measuredEl = proxy || el;
    if (!isVisible(measuredEl)) return null;
    const r = measuredEl.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return null;
    const x = r.left + ctx.ox;
    const y = r.top + ctx.oy;
    if (x + r.width + sx <= 0 || y + r.height + sy <= 0) return null; // off-screen skip links
    const win = el.ownerDocument.defaultView;
    const inFrame = r.right > 0 && r.bottom > 0 && r.left < win.innerWidth && r.top < win.innerHeight;
    const inViewport = inFrame && x + r.width > 0 && y + r.height > 0 && x < vw && y < vh;
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    const centreVisible =
      cx >= 0 && cy >= 0 && cx < win.innerWidth && cy < win.innerHeight &&
      cx + ctx.ox >= 0 && cy + ctx.oy >= 0 && cx + ctx.ox < vw && cy + ctx.oy < vh;
    if (centreVisible && !hitsElement(el, cx, cy)) return null;
    return {
      el, kind, href: hrefOf(el), inViewport,
      abs: [x + sx, y + sy, r.width, r.height],
    };
  }

  function collect(root, ctx, entries) {
    const doc = root.ownerDocument || root;
    const walker = doc.createTreeWalker(root, SHOW_ELEMENT);
    for (let el = walker.nextNode(); el && entries.length < MAX_ELEMENTS; el = walker.nextNode()) {
      try {
        const kind = candidateKind(el);
        const entry = kind && measure(el, kind, ctx);
        if (entry) entries.push(entry);
        if (el.shadowRoot) {
          unobservedRoots += 1;
          collect(el.shadowRoot, ctx, entries);
        }
        if (el.tagName === "IFRAME" || el.tagName === "FRAME") enterFrame(el, ctx, entries);
      } catch (e) {
        // A single odd element must never abort the extraction.
      }
    }
  }

  function enterFrame(frame, ctx, entries) {
    if (ctx.depth >= MAX_FRAME_DEPTH || !isVisible(frame)) return;
    let doc;
    try {
      doc = frame.contentDocument; // null (or throws) for cross-origin frames
    } catch (e) {
      return;
    }
    if (!doc || !doc.documentElement) return;
    unobservedRoots += 1;
    const r = frame.getBoundingClientRect();
    const child = {
      ox: ctx.ox + r.left + frame.clientLeft,
      oy: ctx.oy + r.top + frame.clientTop,
      depth: ctx.depth + 1,
    };
    collect(doc, child, entries);
  }

  // Keep the outermost interactive element unless the inner one links somewhere else.
  function dropNested(entries) {
    const kept = new Map();
    for (const entry of entries) {
      let outer = null;
      for (let n = parentOf(entry.el); n && !outer; n = parentOf(n)) outer = kept.get(n) || null;
      if (outer && !(entry.href && entry.href !== outer.href)) continue;
      kept.set(entry.el, entry);
    }
    return [...kept.values()];
  }

  // ---- role ----------------------------------------------------------------------------

  function roleOf(el) {
    const tag = el.tagName.toLowerCase();
    const explicit = flat(el.getAttribute("role")).split(" ")[0].toLowerCase();
    if (explicit && explicit !== "presentation" && explicit !== "none") {
      if (explicit === "search" && tag === "input") return "searchbox";
      const role = ROLE_ALIAS[explicit] || explicit;
      return VOCAB.has(role) ? role : "other";
    }
    if (tag === "a") return "link";
    if (tag === "button" || tag === "summary") return "button";
    if (tag === "select") return "combobox";
    if (tag === "textarea") return "textbox";
    if (tag === "img") return "image";
    if (tag === "input") return inputRole(el.type);
    if (el.isContentEditable) return "textbox";
    return "other";
  }

  function inputRole(type) {
    if (BUTTON_INPUT_TYPES.has(type)) return "button";
    if (type === "checkbox" || type === "radio") return type;
    if (type === "range") return "slider";
    if (type === "search") return "searchbox";
    return "textbox";
  }

  // ---- text ----------------------------------------------------------------------------

  const isFormField = (el) => ["INPUT", "SELECT", "TEXTAREA"].includes(el.tagName);

  function visibleText(el) {
    if (isFormField(el)) return "";
    return flat(el.innerText !== undefined ? el.innerText : el.textContent);
  }

  // Label text without the control itself (a wrapping label contains the control's options).
  function labelOwnText(label, control) {
    let out = "";
    const walk = (node) => {
      for (const child of node.childNodes) {
        if (child === control) continue;
        if (child.nodeType === 3) out += child.data;
        else if (child.nodeType === 1 && !SKIP_LABEL_TAGS.has(child.tagName)) {
          out += " ";
          walk(child);
        }
      }
    };
    walk(label);
    return flat(out);
  }

  function labelTextOf(el) {
    if (!isFormField(el) || BUTTON_INPUT_TYPES.has(el.type) || !el.labels) return "";
    return flat([...el.labels].map((label) => labelOwnText(label, el)).join(" "));
  }

  function labelledByText(el) {
    const ids = flat(el.getAttribute("aria-labelledby")).split(" ").filter(Boolean);
    const root = el.getRootNode();
    return flat(
      ids.map((id) => {
        const ref = root.getElementById ? root.getElementById(id) : null;
        if (!ref) return "";
        return ref.getAttribute("aria-label") || ref.innerText || ref.textContent;
      }).join(" "),
    );
  }

  // Icon-only links and buttons: alt/title of a descendant image or svg, or an svg <title>.
  function iconText(el) {
    const icon = el.querySelector("img[alt]:not([alt='']),[title]:not([title='']),svg > title");
    if (!icon) return "";
    return flat(icon.getAttribute("alt") || icon.getAttribute("title") || icon.textContent);
  }

  function buttonValue(el) {
    if (el.tagName !== "INPUT" || !["button", "submit", "reset"].includes(el.type)) return "";
    return flat(el.getAttribute("value")) || { submit: "Submit", reset: "Reset" }[el.type] || "";
  }

  function selectedOptionText(el) {
    return el.tagName === "SELECT" && el.selectedOptions[0] ? flat(el.selectedOptions[0].text) : "";
  }

  // Returns {text, own}: the label shown to the model and the element's own rendered text.
  function textOf(el) {
    const own = visibleText(el);
    const candidates = [
      flat(el.getAttribute("aria-label")),
      labelledByText(el),
      labelTextOf(el),
      flat(el.getAttribute("alt")),
      flat(el.getAttribute("placeholder")),
      buttonValue(el),
      own,
      // Tooltips are a fallback: they are often longer than, and differ from, the visible label.
      flat(el.getAttribute("title")),
      iconText(el),
      selectedOptionText(el),
    ];
    let text = candidates.find(Boolean) || "";
    // A truncated visible label ("Dell Latitude...", "A Study in Scarlet ...") whose tooltip holds the full name.
    const title = flat(el.getAttribute("title"));
    const stem = own.replace(/\s*(\.\.\.|…)$/, "");
    if (text === own && stem !== own && title && title.toLowerCase().startsWith(stem.toLowerCase())) text = title;
    // A generic aria-label ("Navigation subcategory") that shares no word with the visible label hides the name
    // users read ("Tablets"); keep both.
    const aria = flat(el.getAttribute("aria-label"));
    const linkOrButton = !isFormField(el) && (el.matches("a[href],button") || ["link", "button"].includes(el.getAttribute("role")));
    if (linkOrButton && text === aria && own && own.length >= 3 && own !== aria && !sharesWord(own, aria)) text = `${own} (${aria})`;
    return { text: clip(text, MAX_TEXT), own };
  }

  function sharesWord(a, b) {
    const words = new Set(a.toLowerCase().match(/[\p{L}\p{N}]+/gu) || []);
    return (b.toLowerCase().match(/[\p{L}\p{N}]+/gu) || []).some((w) => words.has(w));
  }

  // ---- context -------------------------------------------------------------------------

  const rowTextCache = new WeakMap();

  function rowTextOf(node) {
    if (!rowTextCache.has(node)) rowTextCache.set(node, flat(node.innerText));
    return rowTextCache.get(node);
  }

  function rowAncestor(el, own) {
    let tooBig = false;
    for (let n = parentOf(el); n && n.tagName !== "BODY" && n.tagName !== "HTML"; n = parentOf(n)) {
      if (n.matches(ROW_SELECTOR)) return n;
      if (n.tagName !== "DIV" || tooBig) continue;
      if (n.textContent.length > MAX_ROW_TEXT * 4) {
        tooBig = true;
        continue;
      }
      const text = rowTextOf(n);
      if (text.length > MAX_ROW_TEXT) tooBig = true;
      // A wrapper that adds only a number or a short token ("Rs. 1500") is not the card yet: keep climbing.
      else if (text.length > own.length && text !== own && describes(text, own)) return n;
    }
    return null;
  }

  function describes(text, own) {
    const rest = own ? text.split(own).join(" ") : text;
    return /\p{L}{3,}/u.test(rest);
  }

  const headingCache = new WeakMap();

  // Headings that belong directly to `scope`, not to a section nested inside it.
  function headingsIn(scope, fallback) {
    if (!headingCache.has(scope)) {
      const all = [...scope.querySelectorAll(HEADING_SELECTOR)];
      headingCache.set(scope, all.filter((h) => {
        const owner = h.closest(SECTION_SELECTOR) || fallback;
        return owner === scope || (scope === fallback && owner.tagName === "HEADER" && owner.parentElement === fallback);
      }));
    }
    return headingCache.get(scope);
  }

  const orderCache = new WeakMap();

  function treeOrder(node) {
    const root = node.getRootNode();
    let order = orderCache.get(root);
    if (!order) {
      order = new WeakMap();
      const walker = (root.ownerDocument || root).createTreeWalker(root, SHOW_ELEMENT);
      for (let current = walker.nextNode(), index = 0; current; current = walker.nextNode(), index++) {
        order.set(current, index);
      }
      orderCache.set(root, order);
    }
    return order.get(node);
  }

  function precedes(heading, el) {
    const headingOrder = treeOrder(heading);
    const elementOrder = treeOrder(el);
    if (headingOrder !== undefined && elementOrder !== undefined) return headingOrder < elementOrder;
    return !!(heading.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING);
  }

  // Nearest heading before `el` inside its closest section/form/landmark.
  function headingBefore(el) {
    const root = el.getRootNode();
    const fallback = root.body || root;
    const scope = el.closest(SECTION_SELECTOR) || fallback;
    const scopedHeadings = headingsIn(scope, fallback);
    const fallbackHeadings = scopedHeadings.length ? [] : headingsIn(fallback, fallback);
    const headings = scopedHeadings.length ? scopedHeadings : (fallbackHeadings.length ? fallbackHeadings : [...fallback.querySelectorAll("h1")]);
    let lo = 0;
    let hi = headings.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (precedes(headings[mid], el)) lo = mid + 1;
      else hi = mid;
    }
    for (let i = lo - 1; i >= 0; i--) {
      const h = headings[i];
      if (h.contains(el)) continue;
      if (!headingCache.has(h)) headingCache.set(h, flat(h.getAttribute("aria-label") || h.innerText));
      const text = headingCache.get(h);
      if (text) return text;
    }
    return "";
  }

  function legendOf(el) {
    for (let n = parentOf(el); n; n = parentOf(n)) {
      if (n.tagName === "FIELDSET") {
        const legend = n.querySelector(":scope > legend");
        return legend ? flat(legend.textContent) : "";
      }
    }
    return "";
  }

  // Remove the element's own text; trim separators (| · •) it leaves dangling at the ends.
  function without(text, own) {
    // Only the first occurrence is the label itself; later ones are content ("json · Package json implements").
    const at = own ? text.indexOf(own) : -1;
    const rest = at >= 0 ? text.slice(0, at) + " " + text.slice(at + own.length) : text;
    return flat(rest.replace(/^[\s|·•]+|[\s|·•]+$/g, ""));
  }

  function joinContext(primary, secondary) {
    const second = clip(secondary, MAX_HEADING);
    const budget = MAX_CONTEXT - (second ? second.length + 3 : 0);
    return [clip(primary, budget), second].filter(Boolean).join(" · ");
  }

  function contextOf(el, text, own) {
    if (isFormField(el)) {
      const label = labelTextOf(el);
      const fieldContext = joinContext(label === text ? "" : label, legendOf(el));
      if (fieldContext) return fieldContext;
    }
    const row = rowAncestor(el, own);
    let rowText = row ? without(rowTextOf(row), own) : "";
    if (row && text !== own) rowText = without(rowText, text);
    if (rowText === text) rowText = "";
    const heading = headingBefore(el);
    const redundant = heading === text || (heading && rowText.includes(heading));
    return joinContext(rowText, redundant ? "" : heading);
  }

  // ---- element state and collections ---------------------------------------------------

  function stateOf(el) {
    const type = (el.getAttribute("type") || "").toLowerCase();
    const ariaChecked = el.getAttribute("aria-checked");
    let checked = null;
    if (el.tagName === "INPUT" && (type === "checkbox" || type === "radio")) checked = !!el.checked;
    else if (ariaChecked === "true") checked = true;
    else if (ariaChecked === "false") checked = false;
    else if (ariaChecked === "mixed") checked = "mixed";
    const ariaSelected = el.getAttribute("aria-selected");
    let selected = null;
    if (el.tagName === "OPTION") selected = !!el.selected;
    else if (ariaSelected === "true") selected = true;
    else if (ariaSelected === "false") selected = false;
    const expandedAttr = el.getAttribute("aria-expanded");
    const expanded = expandedAttr === "true" ? true : expandedAttr === "false" ? false : null;
    const autocomplete = (el.getAttribute("autocomplete") || "").toLowerCase();
    // Never read secrets: passwords, payment card fields, one-time codes.
    const secure = type === "password" || /password|cc-|one-time-code/.test(autocomplete);
    let value = null;
    if (!secure) {
      if (el.tagName === "TEXTAREA") value = el.value || "";
      else if (el.tagName === "SELECT") value = el.value || "";
      else if (el.tagName === "INPUT" && !BUTTON_INPUT_TYPES.has(type) && !["hidden", "file"].includes(type)) {
        value = el.value || "";
      }
      if (value !== null && value.length > 200) value = value.slice(0, 200);
    }
    return {
      checked,
      selected,
      value,
      selected_option: el.tagName === "SELECT" ? selectedOptionText(el) : "",
      expanded,
      group: el.tagName === "INPUT" && type === "radio" ? flat(el.getAttribute("name")) : "",
    };
  }

  function nodeText(node) {
    return flat(node && (node.innerText !== undefined ? node.innerText : node.textContent));
  }

  let refsByContainer = new WeakMap();

  function refsIn(root, idByNode) {
    if (!root || root.nodeType !== 1) return [];
    const precomputed = refsByContainer.get(root);
    if (precomputed) return [...precomputed];
    const out = [];
    const seen = new Set();
    if (idByNode.has(root) && !seen.has(idByNode.get(root))) {
      out.push(idByNode.get(root));
      seen.add(idByNode.get(root));
    }
    const doc = root.ownerDocument;
    const walker = doc.createTreeWalker(root, SHOW_ELEMENT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const id = idByNode.get(n);
      if (id !== undefined && !seen.has(id)) {
        seen.add(id);
        out.push(id);
      }
    }
    return out;
  }

  function firstHrefIn(root) {
    const a = root && root.querySelector ? root.querySelector("a[href]") : null;
    return a ? hrefOf(a) : "";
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
    if (symbol === "$") {
      return { US: "USD", CA: "CAD", AU: "AUD", NZ: "NZD", HK: "HKD", SG: "SGD" }[region] || "";
    }
    if (symbol === "¥") {
      if (region === "JP") return "JPY";
      if (region === "CN") return "CNY";
    }
    return "";
  }

  function parseNumberUnit(text) {
    const s = flat(text);
    let m = s.match(/([$€£¥₹₩₽])\s*(-?\d[\d,]*(?:\.\d+)?)/) || s.match(/(-?\d[\d,]*(?:\.\d+)?)\s*([$€£¥₹₩₽])/);
    if (m) {
      const currency = m[1].match(/[$€£¥₹₩₽]/) ? m[1] : m[2];
      const number = m[1].match(/[$€£¥₹₩₽]/) ? m[2] : m[1];
      return { value: parseFloat(number.replace(/,/g, "")), unit: currency };
    }
    m = s.match(/(-?\d[\d,]*(?:\.\d+)?)\s*%/);
    if (m) return { value: parseFloat(m[1].replace(/,/g, "")), unit: "%" };
    m = s.match(/^(-?\d[\d,]*(?:\.\d+)?)\s*(mm|cm|m|km|in|inch|inches|ft|foot|feet|oz|lb|lbs|g|kg|ml|l)\b\.?$/i);
    if (m) return { value: parseFloat(m[1].replace(/,/g, "")), unit: m[2].toLowerCase() };
    if (/^-?\d[\d,]*(?:\.\d+)?$/.test(s)) return { value: parseFloat(s.replace(/,/g, "")), unit: "" };
    return { value: null, unit: "" };
  }

  function percentOfRating(el) {
    const title = flat(el.getAttribute("title"));
    let m = title.match(/(\d+(?:\.\d+)?)\s*%/);
    if (m) return parseFloat(m[1]);
    const own = nodeText(el);
    m = own.match(/(\d+(?:\.\d+)?)\s*%/);
    if (m) return parseFloat(m[1]);
    const bar = el.querySelector("span[style*=width]") || el.querySelector("span");
    if (bar) {
      const style = bar.getAttribute("style") || "";
      m = style.match(/width\s*:\s*(\d+(?:\.\d+)?)%/i);
      if (m) return parseFloat(m[1]);
      const br = bar.getBoundingClientRect();
      const er = el.getBoundingClientRect();
      if (br.width > 0 && er.width > 0) return Math.max(0, Math.min(100, (br.width / er.width) * 100));
    }
    return null;
  }

  function radioGroupInfo(root) {
    const radios = [...(root.querySelectorAll ? root.querySelectorAll('input[type="radio"]') : [])];
    if (!radios.length) return null;
    const groups = new Map();
    for (const radio of radios) {
      const name = flat(radio.getAttribute("name")) || "";
      if (!groups.has(name)) groups.set(name, []);
      groups.get(name).push(radio);
    }
    let best = [];
    for (const group of groups.values()) if (group.length > best.length) best = group;
    if (!best.length) return null;
    const described = best.map((radio, i) => {
      const label = radio.labels && radio.labels[0];
      const labelText = `${flat(radio.getAttribute("aria-label"))} ${flat(label && label.getAttribute("title"))} ${nodeText(label)}`;
      const star = labelText.match(/(\d+(?:\.\d+)?)\s*stars?\b/i);
      const raw = flat(radio.getAttribute("value"));
      const n = parseFloat(raw);
      return {
        star: star ? parseFloat(star[1]) : null,
        raw: Number.isFinite(n) && raw !== "" ? n : null,
        position: i + 1,
      };
    });
    const rawValues = described.map((d) => d.raw).filter((n) => n !== null);
    const rawIsOrdinal = rawValues.length === best.length && Math.min(...rawValues) === 1 && Math.max(...rawValues) <= best.length;
    const sortedRaw = [...new Set(rawValues)].sort((a, b) => a - b);
    const values = described.map((d) => {
      if (d.star !== null) return d.star;
      if (rawIsOrdinal) return d.raw;
      if (d.raw !== null && sortedRaw.includes(d.raw)) return sortedRaw.indexOf(d.raw) + 1;
      return d.position;
    });
    const checkedIndex = best.findIndex((radio) => !!radio.checked || radio.getAttribute("aria-checked") === "true");
    const max = Math.max(...values, best.length);
    if (checkedIndex < 0) return { value: null, of: max, count: best.length, radios: best };
    return { value: values[checkedIndex], of: max, count: best.length, radios: best };
  }

  function ratingInfo(root) {
    const result = root.matches && root.matches(".rating-result") ? root :
      root.querySelector ? root.querySelector(".rating-result") : null;
    if (result) {
      const percent = percentOfRating(result);
      if (percent !== null) {
        return {
          value: Math.round((percent * 5) / 100 * 100) / 100,
          text: flat(result.getAttribute("title")) || `${percent}%`,
          state: { percent, of: 5 },
        };
      }
    }
    const radios = radioGroupInfo(root);
    if (radios && radios.count >= 2) {
      return {
        value: radios.value,
        text: radios.value === null ? "" : `${radios.value}/${radios.of}`,
        state: radios.value === null ? { of: radios.of } : { checked_of: [radios.value, radios.of] },
      };
    }
    return null;
  }

  function reviewCountInfo(card) {
    const node = [...card.querySelectorAll('.reviews-actions a,a[href*="#reviews"],a[href*="/review/"]')]
      .find((candidate) => isVisible(candidate) && /(\d+)\s+reviews?\b/i.test(nodeText(candidate)));
    if (!node) return null;
    const text = nodeText(node).replace(/\s+/g, " ");
    const count = text.match(/(\d+)\s+reviews?\b/i);
    return count ? { node, text, value: parseInt(count[1], 10) } : null;
  }

  function firstControl(root, selector) {
    return root.querySelector ? root.querySelector(selector) : null;
  }

  function makeCell(column, cellNode, idByNode) {
    let text = flat(cellNode.textContent);
    let { value, unit } = parseNumberUnit(text);
    let state = {};
    const currency = currencyCodeForSymbol(unit);
    if (currency) state.currency = currency;
    if (cellNode.childElementCount === 0) {
      return { column, text, value, unit, state, ref: null, href: "", __refs: [] };
    }
    const plainRefs = refsIn(cellNode, idByNode);
    const richContent = cellNode.querySelector('.rating-result,input[type="checkbox"],input[type="radio"],select,a[href]');
    if (!richContent) {
      return {
        column, text, value, unit, state,
        ref: plainRefs.length ? plainRefs[0] : null,
        href: "",
        __refs: plainRefs,
      };
    }
    const rating = ratingInfo(cellNode);
    if (rating) {
      if (rating.text) text = rating.text;
      value = rating.value;
      unit = "stars";
      state = { ...state, ...rating.state };
    }
    const checkbox = firstControl(cellNode, 'input[type="checkbox"]');
    if (checkbox) {
      state.checked = !!checkbox.checked;
      if (!text) text = flat(checkbox.getAttribute("aria-label")) || flat(checkbox.getAttribute("title"));
    }
    const select = firstControl(cellNode, "select");
    if (select) {
      const option = select.selectedOptions && select.selectedOptions[0];
      state.selected = option ? flat(option.textContent) : "";
      if (!text) text = state.selected;
      if (select.value) value = parseNumberUnit(select.value).value;
    }
    const radio = firstControl(cellNode, 'input[type="radio"]');
    if (radio && radio.name) state.group = flat(radio.name);
    const refs = refsIn(cellNode, idByNode);
    return {
      column,
      text,
      value,
      unit,
      state,
      ref: refs.length ? refs[0] : null,
      href: firstHrefIn(cellNode),
      __refs: refs,
    };
  }

  const headerText = (text) => flat(text.normalize('NFKC').replace(/\p{Cf}/gu, ''));
  const columnSlug = (label) => headerText(label).toLowerCase().replace(/[^\p{L}\p{N}\p{M}]+/gu, '-').replace(/^-+|-+$/g, '');
  function uniqueColumnIds(labels) {
    const bases = labels.map(columnSlug);
    const used = new Set(bases.flatMap((base, i) => base ? [] : [`c${i + 1}`]));
    return bases.map((base, i) => {
      if (!base) return `c${i + 1}`;
      let id = base;
      for (let suffix = 2; used.has(id); suffix++) id = `${base}-${suffix}`;
      used.add(id);
      return id;
    });
  }

  function tableRows(table, aria) {
    if (aria) {
      return [...table.querySelectorAll('[role="row"]')].filter((row) =>
        row.closest('[role="table"],[role="grid"],[role="treegrid"]') === table,
      );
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

  function buildTableGrid(table, aria) {
    const rows = tableRows(table, aria);
    const grid = [];
    let carry = new Map();
    let maxCols = 0;
    let currentGroup = null;
    for (const row of rows) {
      const group = aria ? row.closest('[role="rowgroup"]') : row.parentElement;
      if (group !== currentGroup) {
        carry = new Map();
        currentGroup = group;
      }
      const arr = [];
      for (const [col, span] of carry) arr[col] = span.obj;
      let col = 0;
      for (const cell of rowCells(row, aria)) {
        const explicit = parseInt(cell.getAttribute("aria-colindex"), 10);
        if (Number.isFinite(explicit) && explicit > 0) col = explicit - 1;
        while (arr[col]) col++;
        const colspan = Math.max(1, parseInt(cell.getAttribute("colspan") || cell.getAttribute("aria-colspan") || "1", 10) || 1);
        const rawRowspan = cell.getAttribute("rowspan") || cell.getAttribute("aria-rowspan") || "1";
        const parsedRowspan = parseInt(rawRowspan, 10) || 1;
        const rowspan = !aria && rawRowspan === "0" ? Infinity : Math.max(1, parsedRowspan);
        const role = (cell.getAttribute("role") || "").toLowerCase();
        const scope = (cell.getAttribute("scope") || "").toLowerCase();
        const columnHeader = role === "columnheader" || scope === "col" || scope === "colgroup";
        const rowHeader = role === "rowheader" || scope === "row" || scope === "rowgroup";
        const obj = {
          node: cell,
          header: cell.tagName === "TH" || columnHeader || rowHeader,
          columnHeader,
          rowHeader,
          colSpan: colspan,
        };
        for (let i = 0; i < colspan; i++) {
          arr[col + i] = obj;
          if (rowspan > 1) carry.set(col + i, { obj, remaining: rowspan });
        }
        col += colspan;
      }
      maxCols = Math.max(maxCols, arr.length);
      grid.push(arr);
      for (const [c, span] of [...carry]) {
        if (span.remaining !== Infinity) span.remaining -= 1;
        if (span.remaining <= 0) carry.delete(c);
      }
    }
    return { rows, grid, maxCols };
  }

  function isLayoutTable(table, rows, grid, maxCols) {
    const role = (table.getAttribute("role") || "").toLowerCase();
    if (role === "presentation" || role === "none") return true;
    if (table.tagName !== "TABLE") return false;
    const thCount = rows.reduce((n, row) => n + rowCells(row, false).filter((cell) => cell.tagName === "TH").length, 0);
    if (!thCount && maxCols <= 1) return true;
    if (!thCount && table.querySelector("table")) return true;
    return false;
  }

  const POPULATED_CONTROL_SELECTOR = 'a[href],img,svg,[role="img"],button,input,select,textarea,[role="button"],[role="checkbox"]';

  function cellIsPopulated(cell) {
    if (!isVisible(cell)) return false;
    return !!nodeText(cell) || cell.matches(POPULATED_CONTROL_SELECTOR) || !!cell.querySelector(POPULATED_CONTROL_SELECTOR);
  }

  function populatedRowCells(row, aria) {
    return rowCells(row, aria).filter(cellIsPopulated);
  }

  function iconOnlyCell(cell) {
    if (nodeText(cell)) return false;
    return cell.matches('button,input,select,textarea,[role="button"],[role="checkbox"]') ||
      !!cell.querySelector('button,input,select,textarea,img,svg,[role="img"],[role="button"],[role="checkbox"]');
  }

  function cellHasControl(cell, includeLinks = true) {
    const widget = 'button,input,select,textarea,[role="button"],[role="checkbox"]';
    const selector = includeLinks ? `a[href],${widget}` : widget;
    return cell.matches(selector) || !!cell.querySelector(selector);
  }

  function boldStandalone(cell) {
    const text = nodeText(cell);
    if (!text) return false;
    const bolds = [...cell.children].filter((child) => ["STRONG", "B"].includes(child.tagName) && isVisible(child));
    return bolds.length === 1 && nodeText(bolds[0]) === text;
  }

  function rowSignature(gridRow) {
    return [...new Set(gridRow.filter(Boolean))].map((obj) => `${obj.colSpan}:${nodeText(obj.node)}`).join("\u0000");
  }

  function dividerText(arr, direct, populated, maxCols) {
    const dataPopulated = populated.filter((cell) => !iconOnlyCell(cell));
    if (dataPopulated.length !== 1) return "";
    const cell = dataPopulated[0];
    const text = nodeText(cell);
    if (!text) return "";
    const obj = arr.find((entry) => entry && entry.node === cell);
    const scope = (cell.getAttribute("scope") || "").toLowerCase();
    if (arr.length <= 1 || (obj?.rowHeader && scope !== "rowgroup") || obj?.columnHeader) return "";
    const fullWidth = obj?.colSpan >= maxCols;
    if (cellHasControl(cell, !(fullWidth && obj?.header))) return "";
    if (populated.some((other) => other !== cell && cellHasControl(other))) return "";
    const boldGroup = direct.length > 1 && boldStandalone(cell);
    return fullWidth || scope === "rowgroup" || boldGroup ? text : "";
  }

  function explicitColumnHeaderCell(cell) {
    const role = (cell.getAttribute("role") || "").toLowerCase();
    const scope = (cell.getAttribute("scope") || "").toLowerCase();
    return role === "columnheader" || scope === "col" || scope === "colgroup";
  }

  function isStructuralColumnHeaderRow(direct, populated) {
    const headerCells = direct.filter((cell) => {
      const role = (cell.getAttribute("role") || "").toLowerCase();
      const scope = (cell.getAttribute("scope") || "").toLowerCase();
      return cell.tagName === "TH" || role === "columnheader" || scope === "col" || scope === "colgroup";
    });
    if (!headerCells.length) return false;
    const rowHeader = direct.some((cell) => {
      const role = (cell.getAttribute("role") || "").toLowerCase();
      const scope = (cell.getAttribute("scope") || "").toLowerCase();
      return role === "rowheader" || scope === "row" || scope === "rowgroup";
    });
    if (rowHeader) return false;
    const ordinaryData = populated.some((cell) => !headerCells.includes(cell));
    return !ordinaryData;
  }

  function classifyTableRows(rows, grid, maxCols, aria) {
    const headerRows = [];
    const dataRows = [];
    const headerSignatures = new Set();
    let title = "";
    let hasEmptyPlaceholder = false;
    let section = "";
    let currentGroup = null;
    let seenData = false;
    let titleUsed = false;
    const table = rows[0] && (aria ? rows[0].closest('[role="table"],[role="grid"],[role="treegrid"]') : rows[0].closest("table"));
    const caption = table && table.tagName === "TABLE" ? table.querySelector(":scope > caption") : null;
    const hasCaption = !!(caption && nodeText(caption));

    for (let index = 0; index < rows.length; index++) {
      const row = rows[index];
      const group = aria ? row.closest('[role="rowgroup"]') : row.parentElement;
      if (group !== currentGroup) {
        section = "";
        currentGroup = group;
      }
      if (!isVisible(row)) continue;
      if (row.matches('.data-grid-filters,[data-role="filter-form"]')) continue;
      const arr = grid[index] || [];
      const direct = rowCells(row, aria);
      const populated = populatedRowCells(row, aria);
      const explicitThead = !aria && !!row.closest("thead");
      const structuralHeader = isStructuralColumnHeaderRow(direct, populated);
      const divider = dividerText(arr, direct, populated, maxCols);

      if (!explicitThead && populated.length === 1 && (!structuralHeader || divider) && emptyPlaceholder(row)) {
        hasEmptyPlaceholder = true;
        continue;
      }

      if (divider) {
        if (!seenData && !headerRows.length && !titleUsed && !(hasCaption && !aria && row.closest("tbody"))) {
          title = divider;
          titleUsed = true;
        } else {
          section = divider;
        }
        continue;
      }

      if (explicitThead) {
        if (!seenData) {
          headerRows.push(index);
          headerSignatures.add(rowSignature(arr));
        }
        continue;
      }

      if (structuralHeader) {
        if (!seenData && !section) {
          headerRows.push(index);
          headerSignatures.add(rowSignature(arr));
          continue;
        }
        if (direct.some(explicitColumnHeaderCell) || headerSignatures.has(rowSignature(arr))) continue;
      }

      if (seenData && headerSignatures.has(rowSignature(arr)) && populated.length && direct.every((cell) => cell.tagName === "TH" || (cell.getAttribute("role") || "").toLowerCase() === "columnheader")) {
        continue;
      }

      if (!populated.length) continue;

      dataRows.push({ index, section });
      seenData = true;
    }
    return { headerRows, dataRows, title, hasEmptyPlaceholder };
  }

  function labelForCollection(node, ownTitle = "") {
    const aria = flat(node.getAttribute("aria-label"));
    if (aria) return clip(aria, 80);
    const labelled = labelledByText(node);
    if (labelled) return clip(labelled, 80);
    const caption = node.querySelector ? node.querySelector(":scope > caption") : null;
    if (caption && nodeText(caption)) return clip(nodeText(caption), 80);
    for (let n = node, depth = 0; n && n.nodeType === 1 && depth < 4; n = parentOf(n), depth++) {
      const label = n.querySelector && n.querySelector(":scope > .block-title, :scope > .order-title, :scope > .admin__page-section-title .title, :scope > legend, :scope > .legend, :scope > caption");
      const text = label ? nodeText(label) : "";
      if (text && text !== nodeText(node)) return clip(text, 80);
    }
    if (ownTitle) return clip(ownTitle, 80);
    return clip(headingBefore(node), 80);
  }

  function uniqueRowKey(base, quality, used) {
    let key = base || "row";
    if (!used.has(key)) {
      used.add(key);
      return key;
    }
    let i = 2;
    while (used.has(`${key}#${i}`)) i++;
    key = `${key}#${i}`;
    used.add(key);
    return key;
  }

  function rowKey(row, index, used) {
    const source =
      flat(row.getAttribute("id")) || flat(row.getAttribute("data-id")) || flat(row.getAttribute("data-row-id")) ||
      flat(row.getAttribute("data-entity-id"));
    if (source) return [uniqueRowKey(source, "source_id", used), "source_id"];
    const control = row.querySelector('input[type="checkbox"][value],input[type="radio"][value],[data-product-id]');
    const controlId = control ? flat(control.getAttribute("value") || control.getAttribute("data-product-id")) : "";
    if (controlId) return [uniqueRowKey(controlId, "source_id", used), "source_id"];
    const href = firstHrefIn(row);
    if (href) return [uniqueRowKey(href, "href", used), "href"];
    return [`row-${index}`, "position"];
  }

  function totalFromText(text) {
    const number = "\\d[\\d,]*";
    let m = text.match(new RegExp(`\\b(${number})\\s*(?:[-–]|\\bto\\b)\\s*(${number})\\s+of\\s+(${number})(?:\\s+total)?`, "i"));
    if (m) {
      const first = parseInt(m[1].replace(/,/g, ""), 10);
      const last = parseInt(m[2].replace(/,/g, ""), 10);
      return {
        total: parseInt(m[3].replace(/,/g, ""), 10),
        label: m[0],
        page_size: Math.max(0, last - first + 1) || null,
      };
    }
    m = text.match(/(\d[\d,]*)\s+(?:records\s+found|total\s+(?:items|records|results|entries))/i);
    if (m) return { total: parseInt(m[1].replace(/,/g, ""), 10), label: m[0], page_size: null };
    m = text.match(/\bof\s+(\d[\d,]*)\s+(?:items|results|entries)\b/i);
    if (m) return { total: parseInt(m[1].replace(/,/g, ""), 10), label: m[0], page_size: null };
    return { total: null, label: "", page_size: null };
  }

  function limiterControl(scope, idByNode) {
    for (const select of scope.querySelectorAll ? scope.querySelectorAll("select") : []) {
      if (!isVisible(select)) continue;
      const labels = select.labels ? [...select.labels].map((label) => nodeText(label)).join(" ") : "";
      const context = `${flat(select.getAttribute("aria-label"))} ${flat(select.getAttribute("title"))} ${labels} ${nodeText(select.parentElement)}`;
      if (!/\bper\s+page\b|\bitems?\s+per\s+page\b/i.test(context)) continue;
      const option = select.selectedOptions && select.selectedOptions[0];
      const value = flat(option ? option.textContent : select.value);
      const refs = refsIn(select, idByNode);
      return {
        ref: refs.length ? refs[0] : null,
        label: "Items per page",
        name: flat(select.getAttribute("name") || ""),
        value: clip(value, 30),
        page_size: parseInt(value, 10) || null,
        options: [...select.options].slice(0, 30).map((item) => {
          const dataUrl = flat(item.getAttribute("data-url") || item.getAttribute("data-href") || "");
          const rawValue = flat(item.value);
          return {
            value: clip(rawValue, 200),
            label: clip(flat(item.textContent), 40),
            disabled: !!item.disabled,
            selected: !!item.selected,
            ...(dataUrl || /^(?:https?:)?\/|\?/.test(rawValue) ? { href: clip(dataUrl || rawValue, 300) } : {}),
          };
        }),
      };
    }
    return null;
  }

  function publicPager(pager) {
    const out = { next_ref: pager.next_ref, prev_ref: pager.prev_ref, page_label: pager.page_label };
    if (pager.page_size) out.page_size = pager.page_size;
    if (pager.limiter) out.limiter = pager.limiter;
    return out;
  }

  function pagerControl(scope, direction, idByNode) {
    const controls = [...scope.querySelectorAll('a,button,input[type="button"],input[type="submit"],[role="button"]')];
    for (const control of controls) {
      const cls = typeof control.className === "string" ? control.className : "";
      const label = flat(control.textContent).toLowerCase();
      const meta = `${flat(control.getAttribute("aria-label"))} ${flat(control.getAttribute("title"))}`.toLowerCase();
      const exactNext = /^(?:go to\s+)?(?:page\s+)?next(?:\s+page)?$/.test(label) || ["›", "»", ">"].includes(label) ||
        /^(?:go to\s+)?(?:page\s+)?next(?:\s+page)?$/.test(meta);
      const exactPrev = /^(?:go to\s+)?(?:page\s+)?(?:prev|previous)(?:\s+page)?$/.test(label) || ["‹", "«", "<"].includes(label) ||
        /^(?:go to\s+)?(?:page\s+)?(?:prev|previous)(?:\s+page)?$/.test(meta);
      const rel = (control.getAttribute("rel") || "").toLowerCase();
      const classNext = /(?:^|\s)(?:action-next|pages-next)(?:\s|$)/.test(cls);
      const classPrev = /(?:^|\s)(?:action-prev|action-previous|pages-prev|pages-previous)(?:\s|$)/.test(cls);
      const next = rel === "next" || exactNext || classNext;
      const prev = rel === "prev" || rel === "previous" || exactPrev || classPrev;
      if (!((direction === "next" && next) || (direction === "prev" && prev))) continue;
      if (!isVisible(control) || control.matches(':disabled,[aria-disabled="true"],.disabled') || control.closest('[disabled],[aria-disabled="true"],.disabled')) continue;
      const refs = refsIn(control, idByNode);
      if (refs.length) return refs[0];
      // An unindexed copy (a sticky header duplicate) must not hide the indexed control after it.
    }
    return null;
  }

  const pagerEvidenceCache = new WeakMap();

  function pagerEvidenceIn(scope, idByNode) {
    if (pagerEvidenceCache.has(scope)) return pagerEvidenceCache.get(scope);
    const total = totalFromText(nodeText(scope));
    const next = pagerControl(scope, "next", idByNode);
    const prev = pagerControl(scope, "prev", idByNode);
    let evidence = { next_ref: null, prev_ref: null, page_label: "", total: null, page_size: null, limiter: null };
    if (total.total !== null || next !== null || prev !== null) {
      const current = scope.querySelector(".current,[aria-current=page],.pages-item-current");
      const limiter = limiterControl(scope, idByNode);
      evidence = {
        next_ref: next,
        prev_ref: prev,
        page_label: clip(nodeText(current) || total.label, 80),
        total: total.total,
        page_size: total.page_size || (limiter && limiter.page_size) || null,
        limiter,
      };
    }
    pagerEvidenceCache.set(scope, evidence);
    return evidence;
  }

  function pagerFor(scope, idByNode) {
    const scopes = [];
    for (let n = scope; n && n.nodeType === 1 && scopes.length < 5; n = parentOf(n)) scopes.push(n);
    scopes.push(document.body);
    const seen = new Set();
    for (const s of scopes) {
      if (!s || seen.has(s)) continue;
      seen.add(s);
      const evidence = pagerEvidenceIn(s, idByNode);
      if (evidence.total !== null || evidence.next_ref !== null || evidence.prev_ref !== null) return evidence;
    }
    return { next_ref: null, prev_ref: null, page_label: "", total: null };
  }

  function filterAndSortFor(scope) {
    let sort = "";
    const sorted = scope.querySelector('[aria-sort],th[class*="_ascend"],th[class*="_descend"],[class*="sorter"]');
    if (sorted) {
      const direction = (sorted.getAttribute("aria-sort") || (sorted.className.includes("_descend") ? "descend" : sorted.className.includes("_ascend") ? "ascend" : "")).replace(/ing$/, "");
      const label = nodeText(sorted);
      sort = clip(direction ? `${label}:${direction}` : label, 100);
    }
    let filter = "";
    for (let n = scope; n && n.nodeType === 1; n = parentOf(n)) {
      const m = flat(n.textContent).match(/Active filters:\s*(.*?)(?:\s+Clear all\b|$)/i);
      if (m && m[1]) {
        filter = clip(m[1], 160);
        break;
      }
      if (n === document.body) break;
    }
    return { sort, filter };
  }

  function emptyPlaceholder(row) {
    return /we couldn['’]t find any records|no records found|no items found|no data available/i.test(nodeText(row));
  }

  function loadingPlaceholder(row) {
    return /^\s*(loading|please wait)[.…\s]*$/i.test(nodeText(row));
  }

  function collectionContainer(scope) {
    for (let node = parentOf(scope), depth = 0; node && node.nodeType === 1 && depth < 6; node = parentOf(node), depth++) {
      const cls = typeof node.className === "string" ? node.className : "";
      const role = node.getAttribute && (node.getAttribute("data-role") || node.getAttribute("role") || "");
      if (/data-grid|grid-wrap|grid-wrapper|collection|table-wrapper/i.test(`${cls} ${role}`)) return node;
      if (node === document.body) break;
    }
    return scope.parentElement || scope;
  }

  function loadingNear(scope) {
    for (let node = scope, depth = 0; node && node.nodeType === 1 && depth < 5; node = parentOf(node), depth++) {
      if (node.getAttribute && node.getAttribute("aria-busy") === "true") return true;
      if (node === document.body) break;
    }
    const container = collectionContainer(scope);
    const selectors = [
      ".admin__data-grid-loading-mask",
      ".loading-mask",
      '[data-role="spinner"]',
      '[role="progressbar"]',
      ".spinner",
      ".loader",
    ].join(",");
    if ([...container.querySelectorAll(selectors)].some((node) => isVisible(node))) return true;
    const scopeRect = scope.getBoundingClientRect();
    if (!scopeRect.width || !scopeRect.height) return false;
    for (const node of document.querySelectorAll(selectors)) {
      if (!isVisible(node)) continue;
      const rect = node.getBoundingClientRect();
      const x = Math.min(scopeRect.right, rect.right) - Math.max(scopeRect.left, rect.left);
      const y = Math.min(scopeRect.bottom, rect.bottom) - Math.max(scopeRect.top, rect.top);
      if (x > 4 && y > 4) return true;
    }
    return false;
  }


  function definitionListOptions(node) {
    const pairs = [];
    for (const list of node.querySelectorAll ? node.querySelectorAll("dl") : []) {
      let terms = [];
      for (const child of [...list.children]) {
        const text = flat(child.textContent).replace(/\s*:\s*$/, "");
        if (child.tagName === "DT") {
          if (text) terms.push(text);
        } else if (child.tagName === "DD" && terms.length && text) {
          for (const term of terms) pairs.push({ term, value: text });
          terms = [];
        }
      }
    }
    const seen = new Set();
    return pairs.filter(({ term, value }) => {
      const key = `${term.toLowerCase()}\u0000${value.toLowerCase()}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  }

  function optionColumnId(term) {
    const slug = flat(term).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
    return `option-${slug || "value"}`;
  }

  function appendDefinitionOptions(cellNode, cells, ids, columns) {
    for (const { term, value } of definitionListOptions(cellNode)) {
      let id = optionColumnId(term);
      let suffix = 2;
      while (ids.includes(id) && columns[ids.indexOf(id)].label !== term) {
        id = `${optionColumnId(term)}-${suffix++}`;
      }
      if (!ids.includes(id)) {
        ids.push(id);
        columns.push({ id, label: term });
      }
      const parsed = parseNumberUnit(value);
      cells.push({
        column: id,
        text: value,
        value: parsed.value,
        unit: parsed.unit,
        state: { option: term },
        ref: null,
        href: "",
      });
    }
  }

  function productStructure(cellNode, cell) {
    if (!/product/i.test(cell.column || "")) return null;
    const options = definitionListOptions(cellNode);
    const skuNode = cellNode.querySelector('.product-sku,[class*="product-sku"],[class*="product-sku-block"]');
    let sku = skuNode ? nodeText(skuNode) : "";
    if (!sku) {
      const match = flat(cellNode.textContent).match(/\bSKU\s*:\s*([^\s]+)/i);
      sku = match ? match[1] : "";
    }
    sku = flat(sku).replace(/^SKU\s*:\s*/i, "");
    const titled = cellNode.querySelector('.product-title,.product-name,[class*="product-title"],[class*="product-name"]');
    let title = titled ? nodeText(titled) : "";
    if (!title && options.length) {
      const links = [...cellNode.querySelectorAll("a[href]")].filter((node) => isVisible(node) && nodeText(node));
      if (links.length === 1) title = nodeText(links[0]);
    }
    if (!title || flat(title) === cell.text || (!options.length && !sku)) return null;
    return { title: flat(title), sku, hasOptions: options.length > 0 };
  }

  function appendProductMetadata(cellNode, cell, cells, ids, columns, tableHadSkuColumn) {
    const structured = productStructure(cellNode, cell);
    if (!structured) return;
    cell.text = structured.title;
    cell.value = null;
    cell.unit = "";
    if (!structured.sku || tableHadSkuColumn) return;
    if (!ids.includes("sku")) {
      ids.push("sku");
      columns.push({ id: "sku", label: "SKU" });
    }
    cells.push({
      column: "sku",
      text: structured.sku,
      value: null,
      unit: "",
      state: {},
      ref: null,
      href: "",
    });
  }

  function keyValueEntries(table, rows) {
    if (table.tagName !== "TABLE" || table.querySelector("table")) return [];
    if (rows.length < 2) return [];
    const singleSpan = (cell) => cell.colSpan === 1 && cell.rowSpan === 1;
    const entries = rows.map((row) => rowCells(row, false))
      .filter((cells) => cells.length === 2 && cells.every(singleSpan));
    if (entries.length < 2 || entries.length / rows.length < 0.75) return [];
    const keyed = entries.filter(([name, value]) => name.tagName === "TH" && value.tagName === "TD");
    if (keyed.length / entries.length < 0.75) return [];
    return keyed;
  }

  function footerKeyValueEntries(table, collection) {
    if (table.tagName !== "TABLE") return [];
    const rows = [...table.querySelectorAll("tfoot tr")].filter((row) => row.closest("table") === table && isVisible(row));
    if (!rows.length) return [];
    const entries = rows.map((row) => rowCells(row, false)).filter((cells) => cells.length === 2);
    const keyed = entries.filter(([name, value]) => name.tagName === "TH" && value.tagName === "TD");
    if (keyed.length >= 2 && keyed.length / rows.length >= 0.75) return keyed;
    // A label/value body (totals, summaries) often ends in a footer row such as a grand total whose cells are
    // plain TDs. Keep those rows reachable when the body itself is a two-column label/value table.
    const labelValueBody = collection && (collection.kind === "key_value" || (collection.columns || []).length === 2);
    if (!labelValueBody || entries.length !== rows.length) return [];
    const labelled = entries.filter(([name, value]) => flat(name.textContent) && flat(value.textContent) && !/^[\d\s.,$€£¥%+-]+$/.test(flat(name.textContent)));
    return labelled.length === entries.length ? labelled : [];
  }

  function keyValueCollection(table, index, entries, truncated, label = "", idSuffix = "") {
    const used = new Set();
    const rows = [];
    entries.forEach(([nameNode, valueNode], index) => {
      const name = flat(nameNode.textContent);
      const value = makeCell("value", valueNode, idByNode);
      delete value.__refs;
      rows.push({
        key: uniqueRowKey(name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || `field-${index + 1}`, "source_id", used),
        key_quality: "source_id",
        cells: [{ column: "field", text: name, value: null, unit: "", state: {}, ref: null, href: "" }, value],
        actions: [],
      });
    });
    return {
      id: `table-${index}${idSuffix}`,
      kind: "key_value",
      label: label || labelForCollection(table),
      columns: [{ id: "field", label: "Field" }, { id: "value", label: "Value" }],
      rows,
      coverage: { seen: rows.length, total: rows.length, complete: !truncated, state: "loaded" },
      pager: { next_ref: null, prev_ref: null, page_label: "" },
      sort: "",
      filter: "",
    };
  }

  function tableCollection(table, index, idByNode, truncated) {
    const role = (table.getAttribute("role") || "").toLowerCase();
    const aria = table.tagName !== "TABLE" && ["table", "grid", "treegrid"].includes(role);
    if (!isVisible(table)) return null;
    const loadingMask = loadingNear(table);
    const { rows, grid, maxCols } = buildTableGrid(table, aria);
    if (!rows.length || !maxCols || isLayoutTable(table, rows, grid, maxCols)) return null;
    const classified = classifyTableRows(rows, grid, maxCols, aria);
    const dataNodes = classified.dataRows.map(({ index }) => rows[index]);
    const loading = loadingMask || rows.some(loadingPlaceholder);
    const hasSections = classified.dataRows.some(({ section }) => !!section);
    if (!classified.headerRows.length && !hasSections) {
      const keyValues = keyValueEntries(table, dataNodes);
      if (keyValues.length) return keyValueCollection(table, index, keyValues, truncated, labelForCollection(table, classified.title));
    }
    const explicitDataGrid = table.classList.contains("data-grid") || role === "grid" || role === "treegrid";
    if (classified.headerRows.length >= rows.length && !explicitDataGrid && !loading) return null;

    const objectLabel = (obj) => {
      const visibleText = isVisible(obj.node) ? nodeText(obj.node) : "";
      let label = visibleText || flat(obj.node.getAttribute("aria-label"));
      if (!label) {
        const dataColumn = flat(obj.node.getAttribute("data-column"));
        if (dataColumn === "massaction") label = "Select";
        else if (dataColumn) label = dataColumn.replace(/[_-]+/g, " ");
      }
      return headerText(label);
    };
    const labels = [];
    for (let c = 0; c < maxCols; c++) {
      const parts = [];
      const seen = new Set();
      for (const r of classified.headerRows) {
        const obj = grid[r] && grid[r][c];
        if (!obj || seen.has(obj)) continue;
        seen.add(obj);
        const label = objectLabel(obj);
        if (label) parts.push(label);
      }
      labels.push(parts.join(" / "));
    }
    const ids = uniqueColumnIds(labels);
    const columns = ids.map((id, i) => {
      const spec = { id, label: labels[i] };
      if (labels[i] === "") spec.unnamed = true;
      return spec;
    });
    let sectionId = "";
    if (hasSections) {
      sectionId = "section";
      for (let suffix = 2; ids.includes(sectionId); suffix++) sectionId = `section-${suffix}`;
      ids.push(sectionId);
      columns.push({ id: sectionId, label: "Section" });
    }

    const usedKeys = new Set();
    const outRows = [];
    const tableHadSkuColumn = ids.includes("sku");
    for (const { index: r, section } of classified.dataRows) {
      const arr = grid[r] || [];
      const cells = [];
      if (section) {
        cells.push({ column: sectionId, text: section, value: null, unit: "", state: {}, ref: null, href: "" });
      }
      for (let c = 0; c < maxCols; c++) {
        const obj = arr[c];
        if (!obj || (c > 0 && arr[c - 1] === obj)) {
          cells.push({ column: ids[c], text: "", value: null, unit: "", state: {}, ref: null, href: "" });
        } else {
          const cell = makeCell(ids[c], obj.node, idByNode);
          cells.push(cell);
          appendProductMetadata(obj.node, cell, cells, ids, columns, tableHadSkuColumn);
          appendDefinitionOptions(obj.node, cells, ids, columns);
        }
      }
      const rowActions = [];
      const seenActions = new Set();
      const addAction = (ref) => {
        if (ref !== null && ref !== undefined && !seenActions.has(ref)) {
          seenActions.add(ref);
          rowActions.push(ref);
        }
      };
      addAction(idByNode.get(rows[r]));
      for (const cell of cells) {
        for (const ref of cell.__refs || []) addAction(ref);
        delete cell.__refs;
      }
      const [key, quality] = rowKey(rows[r], outRows.length, usedKeys);
      outRows.push({ key, key_quality: quality, cells, actions: rowActions });
    }
    const pager = pagerFor(table, idByNode);
    if (!outRows.length && !classified.hasEmptyPlaceholder && pager.total !== 0 && !loading && !explicitDataGrid) return null;
    const fs = filterAndSortFor(table);
    const empty = !loading && !outRows.length && (classified.hasEmptyPlaceholder || pager.total === null || pager.total === 0);
    const total = loading ? null : empty ? 0 : pager.total;
    return {
      id: `table-${index}`,
      kind: role === "grid" || role === "treegrid" || table.classList.contains("data-grid") ? "grid" : "table",
      label: labelForCollection(table, classified.title),
      columns,
      rows: outRows,
      coverage: {
        seen: outRows.length,
        total,
        complete: loading ? false : empty ? true : !truncated && (pager.total !== null ? outRows.length >= pager.total : pager.next_ref === null),
        state: loading ? "loading" : empty ? "empty" : "loaded",
      },
      pager: publicPager(pager),
      sort: fs.sort,
      filter: fs.filter,
    };
  }

  function semanticListBase(list) {
    if (!isVisible(list)) return false;
    if (!list.closest('main,[role="main"],article,[role="article"]')) return false;
    if (list.closest('nav,[role="navigation"],aside,[role="complementary"],footer,[role="contentinfo"],header,[role="banner"],table,[role="row"]')) return false;
    for (let node = parentOf(list); node && node.nodeType === 1; node = parentOf(node)) {
      if (node.matches('dl,ul,ol,[role="list"]')) return false;
    }
    return true;
  }

  function meaningfulDescription(node) {
    if (!isVisible(node)) return false;
    return !!nodeText(node) || [...node.querySelectorAll('a[href],button,input,select,textarea,img,svg,[role="button"],[role="checkbox"]')].some(isVisible);
  }

  function definitionItems(list) {
    const out = [];
    for (const child of [...list.children]) {
      if (!isVisible(child)) continue;
      if (child.tagName === "DIV") {
        for (const grouped of [...child.children]) {
          if (["DT", "DD"].includes(grouped.tagName) && isVisible(grouped)) out.push(grouped);
        }
      } else if (["DT", "DD"].includes(child.tagName)) {
        out.push(child);
      }
    }
    return out;
  }

  function mergeDescriptionCells(dds, idByNode) {
    const made = dds.map((dd) => makeCell("description", dd, idByNode));
    if (made.length === 1) return made[0];
    const refs = [];
    for (const cell of made) {
      for (const ref of cell.__refs || []) if (!refs.includes(ref)) refs.push(ref);
    }
    const firstRef = made.find((cell) => cell.ref !== null);
    const firstHref = made.find((cell) => cell.href);
    return {
      column: "description",
      text: made.map((cell) => cell.text).filter(Boolean).join("\n"),
      value: null,
      unit: "",
      state: {},
      ref: firstRef ? firstRef.ref : null,
      href: firstHref ? firstHref.href : "",
      __refs: refs,
    };
  }

  function definitionListCollection(list, position, idByNode, truncated) {
    const nodes = definitionItems(list);
    const rows = [];
    const usedKeys = new Set();
    let pendingTerms = [];
    for (let i = 0; i < nodes.length; i++) {
      const node = nodes[i];
      if (node.tagName === "DT") {
        if (nodeText(node) || meaningfulDescription(node)) pendingTerms.push(node);
        continue;
      }
      if (!pendingTerms.length) continue;
      const dds = [];
      while (i < nodes.length && nodes[i].tagName === "DD") {
        if (meaningfulDescription(nodes[i])) dds.push(nodes[i]);
        i++;
      }
      i--;
      if (!dds.length) {
        pendingTerms = [];
        continue;
      }
      for (const termNode of new Set(pendingTerms)) {
        const term = makeCell("term", termNode, idByNode);
        const description = mergeDescriptionCells(dds, idByNode);
        const actions = [];
        for (const cell of [term, description]) {
          for (const ref of cell.__refs || []) if (!actions.includes(ref)) actions.push(ref);
          delete cell.__refs;
        }
        const [key, quality] = rowKey(termNode, rows.length, usedKeys);
        rows.push({ key, key_quality: quality, cells: [term, description], actions });
      }
      pendingTerms = [];
    }
    if (!rows.length) return null;
    if (rows.length === 1 && !list.hasAttribute("aria-label") && !list.hasAttribute("aria-labelledby") &&
        list.querySelector("dd dl,dd pre,dd table,dd h1,dd h2,dd h3,dd h4,dd h5,dd h6")) return null;
    return {
      id: `list-${position}`,
      kind: "list",
      label: labelForCollection(list),
      columns: [{ id: "term", label: "Term" }, { id: "description", label: "Description" }],
      rows,
      coverage: { seen: rows.length, total: rows.length, complete: !truncated, state: "loaded" },
      pager: null,
      sort: "",
      filter: "",
    };
  }

  function directListItems(list) {
    return [...list.children].filter((child) =>
      isVisible(child) && (child.tagName === "LI" || (child.getAttribute("role") || "").toLowerCase() === "listitem"),
    );
  }

  function compactListLabel(label) {
    return label.length <= 60 && label.split(/\s+/).length <= 6 && !/[.!?]/.test(label);
  }

  function valueAfterLabel(text, labelText) {
    if (!labelText) return "";
    const index = text.indexOf(labelText);
    if (index < 0) return "";
    return flat(text.slice(index + labelText.length).replace(/^\s*:\s*/, ""));
  }

  function listKeyValue(item) {
    if (item.querySelector('dl,ul,ol,[role="list"]')) return null;
    if (item.querySelector('input,select,textarea,button,[role="button"],[role="checkbox"]')) return null;
    const text = nodeText(item);
    if (!text) return null;
    const direct = [...item.children].filter(isVisible);
    const labelNode = direct.find((child) => ["STRONG", "B", "LABEL"].includes(child.tagName) && /:\s*$/.test(nodeText(child)));
    if (labelNode) {
      const raw = nodeText(labelNode);
      const label = flat(raw.replace(/:\s*$/, ""));
      const value = valueAfterLabel(text, raw);
      if (label && value && compactListLabel(label)) return { label, value };
    }
    const ariaNodes = [item, ...direct];
    for (const node of ariaNodes) {
      const aria = flat(node.getAttribute && node.getAttribute("aria-label"));
      if (!/:\s*$/.test(aria)) continue;
      const label = flat(aria.replace(/:\s*$/, ""));
      const own = node === item ? "" : nodeText(node);
      const value = node === item ? text : (valueAfterLabel(text, own) || (text !== own ? flat(text.replace(own, "")) : ""));
      if (label && value && compactListLabel(label)) return { label, value };
    }
    const labeled = direct.find((child) => child.matches('.label,[class*="label"]') && nodeText(child));
    if (labeled) {
      const raw = nodeText(labeled);
      const label = flat(raw.replace(/:\s*$/, ""));
      const value = valueAfterLabel(text, raw);
      if (label && value && compactListLabel(label)) return { label, value };
    }
    const match = text.match(/^([^:]{1,60}):\s+(\S[\s\S]*)$/);
    if (match && compactListLabel(flat(match[1]))) return { label: flat(match[1]), value: flat(match[2]) };
    return null;
  }

  function simpleListCollection(list, position, idByNode, truncated) {
    const items = directListItems(list);
    if (items.length < 2) return null;
    if (items.some((item) => item.querySelector('dl,ul,ol,[role="list"]'))) return null;
    const keyed = items.map(listKeyValue);
    const allKeyed = keyed.every(Boolean);
    const links = items.map((item) => {
      const anchors = [...item.querySelectorAll("a[href]")].filter(isVisible);
      return anchors.length === 1 && nodeText(anchors[0]) === nodeText(item) ? anchors[0] : null;
    });
    const allLinks = links.every(Boolean);
    if (!allKeyed && !allLinks) return null;
    const usedKeys = new Set();
    const rows = items.map((item, index) => {
      const cells = [];
      if (allKeyed) {
        const value = makeCell("value", item, idByNode);
        const parsed = parseNumberUnit(keyed[index].value);
        value.text = keyed[index].value;
        value.value = parsed.value;
        value.unit = parsed.unit;
        cells.push({ column: "label", text: keyed[index].label, value: null, unit: "", state: {}, ref: null, href: "" }, value);
      } else {
        const link = makeCell("link", links[index], idByNode);
        link.href = hrefOf(links[index]);
        cells.push(link);
      }
      const actions = [];
      for (const ref of refsIn(item, idByNode)) if (!actions.includes(ref)) actions.push(ref);
      for (const cell of cells) {
        for (const ref of cell.__refs || []) if (!actions.includes(ref)) actions.push(ref);
        delete cell.__refs;
      }
      const [key, quality] = rowKey(item, index, usedKeys);
      return { key, key_quality: quality, cells, actions };
    });
    return {
      id: `list-${position}`,
      kind: "list",
      label: labelForCollection(list),
      columns: allKeyed ? [{ id: "label", label: "Label" }, { id: "value", label: "Value" }] : [{ id: "link", label: "Link" }],
      rows,
      coverage: { seen: rows.length, total: rows.length, complete: !truncated, state: "loaded" },
      pager: null,
      sort: "",
      filter: "",
    };
  }

  function detectSemanticLists(idByNode, truncated) {
    const collections = [];
    const claimed = new Set();
    let position = 0;
    for (const list of document.querySelectorAll('dl,ul,ol,[role="list"]')) {
      if (!semanticListBase(list)) continue;
      position++;
      const collection = list.tagName === "DL" ?
        definitionListCollection(list, position, idByNode, truncated) :
        simpleListCollection(list, position, idByNode, truncated);
      if (collection) {
        collections.push(collection);
        claimed.add(list);
      }
    }
    return { collections, claimed };
  }

  function itemSignature(el) {
    const cls = [...el.classList].sort().join(".");
    if (cls) return `${el.tagName}.${cls}`;
    const shape = [...el.children].slice(0, 5).map((child) => child.tagName).join("|");
    return `${el.tagName}/${shape}`;
  }

  function actionish(text) {
    return /^(add to cart|add to wish list|add to compare|compare|wishlist|reviews?|view|edit|delete|buy now)\b/i.test(flat(text));
  }

  function bestTitleLink(card) {
    let best = null;
    let bestScore = -100;
    for (const a of card.querySelectorAll("a[href]")) {
      if (!isVisible(a)) continue;
      const text = nodeText(a);
      if (!text) continue;
      const cls = `${a.className} ${a.id}`.toLowerCase();
      let score = 0;
      if (/product-item-link|title|name|review/.test(cls)) score += 8;
      if (text.length > 8) score += 2;
      if (hrefOf(a)) score += 1;
      if (actionish(text)) score -= 8;
      if (/^\d+\s+reviews?/i.test(text)) score -= 8;
      if (parseNumberUnit(text).unit) score -= 5;
      if (score > bestScore) {
        bestScore = score;
        best = a;
      }
    }
    return bestScore > 0 ? best : null;
  }

  function titleText(card, link) {
    if (link) return nodeText(link);
    const title = card.querySelector('h1,h2,h3,h4,h5,strong,summary,[class*="title"],[class*="name"],.label');
    if (!title || title.closest("table")) return "";
    const text = nodeText(title);
    return text.length <= 140 ? text : "";
  }

  function cleanLabeledText(node, pattern) {
    let text = nodeText(node);
    const value = node.querySelector && node.querySelector('[class*="value"],[itemprop="author"],time');
    if (value && value !== node && nodeText(value)) text = nodeText(value);
    return flat(text.replace(pattern, ""));
  }

  function cardFields(card) {
    const fields = [];
    const usedNodes = new Set();
    const add = (id, label, node, text, extra = {}) => {
      text = flat(text);
      if (!node || (!text && (extra.value === null || extra.value === undefined))) return;
      fields.push({ id, label, node, text, value: null, unit: "", state: {}, ...extra });
      usedNodes.add(node);
    };
    const link = bestTitleLink(card);
    const title = titleText(card, link);
    if (title) {
      add("title", "Title", link || card, title, { href: link ? hrefOf(link) : "" });
    }
    const priceNode = [...card.querySelectorAll('.price,[data-price-amount],[class*="price"]')].find((node) => {
      const text = nodeText(node) || node.getAttribute("data-price-amount") || "";
      return isVisible(node) && parseNumberUnit(text).value !== null;
    });
    if (priceNode) {
      const raw = nodeText(priceNode) || priceNode.getAttribute("data-price-amount") || "";
      const parsed = parseNumberUnit(raw);
      const currency = currencyCodeForSymbol(parsed.unit);
      add("price", "Price", priceNode, raw, { value: parsed.value, unit: parsed.unit, state: currency ? { currency } : {} });
    }
    const rating = ratingInfo(card);
    if (rating && (rating.value !== null || rating.text)) {
      const node = card.querySelector(".rating-result") || (radioGroupInfo(card) || { radios: [] }).radios[0] || card;
      add("rating", "Rating", node, rating.text, { value: rating.value, unit: "stars", state: rating.state });
    }
    const reviewCount = reviewCountInfo(card);
    if (reviewCount) {
      add("review_count", "Review Count", reviewCount.node, reviewCount.text, { value: reviewCount.value, unit: "reviews" });
    }
    const authorNode = card.querySelector('[class*="author"],[itemprop="author"]');
    if (authorNode && isVisible(authorNode)) {
      const text = cleanLabeledText(authorNode, /^(reviewed?\s+by|by|author)\s*:?\s*/i);
      if (text) add("author", "Author", authorNode, text);
    }
    const dateNode = card.querySelector('time,[class*="date"],[itemprop*="date"]');
    if (dateNode && isVisible(dateNode) && !usedNodes.has(dateNode)) {
      const text = dateNode.getAttribute("datetime") || cleanLabeledText(dateNode, /^(posted\s+on|date)\s*:?\s*/i);
      if (text) add("date", "Date", dateNode, text);
    }
    const contentNode = card.querySelector('.review-content,[itemprop="reviewBody"],[class*="review-body"]');
    if (contentNode && isVisible(contentNode) && !usedNodes.has(contentNode)) {
      const text = nodeText(contentNode);
      if (text) add("content", "Content", contentNode, text);
    }
    if (!fields.length) {
      const text = clip(nodeText(card), 240);
      if (text) add("text", "Text", card, text);
    }
    return fields;
  }

  function sourceIdWithin(item) {
    const direct = flat(item.getAttribute("id")) || flat(item.getAttribute("data-id")) || flat(item.getAttribute("data-product-id"));
    if (direct) return direct;
    const carrier = item.querySelector("[data-product-id],[data-id],[id^='product-item-info'],[id^='review_']");
    if (!carrier) return "";
    const explicit = flat(carrier.getAttribute("data-product-id")) || flat(carrier.getAttribute("data-id"));
    if (explicit) return explicit;
    const id = flat(carrier.getAttribute("id"));
    const product = id.match(/^product-item-info_(\d+)$/);
    if (product) return product[1];
    const review = id.match(/^review_\d+/);
    return review ? review[0] : "";
  }


  function structuralPath(node, card) {
    const parts = [];
    for (let n = node; n && n !== card; n = parentOf(n)) {
      const parent = parentOf(n);
      if (!parent) break;
      const same = [...parent.children].filter((child) => child.tagName === n.tagName);
      parts.unshift(`${n.tagName}${same.length > 1 ? same.indexOf(n) : ""}`);
    }
    return parts.join("/");
  }

  function fieldSignature(node, card) {
    const cls = [...node.classList].sort().join(".");
    return cls ? `c:${node.tagName}.${cls}` : `p:${structuralPath(node, card)}`;
  }

  function leafFieldCandidates(card) {
    const out = [];
    const skip = new Set(["SCRIPT", "STYLE", "TEMPLATE", "BUTTON", "INPUT", "SELECT", "TEXTAREA", "LABEL", "IMG", "A", "SVG"]);
    const inline = new Set(["SPAN", "STRONG", "TIME", "EM", "B", "SMALL", "I"]);
    const walker = card.ownerDocument.createTreeWalker(card, SHOW_ELEMENT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (skip.has(node.tagName) || !isVisible(node) || node.closest("button,a,input,select,textarea,label")) continue;
      const text = nodeText(node);
      if (text.length < 2 || text.length > 1000) continue;
      if ([...node.children].some((child) => !inline.has(child.tagName))) continue;
      if ([...node.classList].some((token) => token.toLowerCase().includes("label"))) continue;
      const signature = fieldSignature(node, card);
      const parsed = parseNumberUnit(text);
      if (signature.startsWith("p:") && !["$", "€", "£", "¥", "%"].includes(parsed.unit)) continue;
      out.push({ node, text, signature });
    }
    return out;
  }

  function genericFieldId(node, text, fallback) {
    const preferred = ["content", "description", "body", "summary", "text", "sku", "stock", "status", "size", "color", "name", "title"];
    const stop = new Set(["item", "field", "choice", "product", "review", "card", "inner", "wrapper", "container", "details", "info", "list"]);
    const tokens = [...node.classList].map((token) => token.toLowerCase().replace(/[^a-z0-9]+/g, "-"));
    for (const want of preferred) {
      const token = tokens.find((part) => part === want || part.endsWith(`-${want}`));
      if (token) return token.replace(/^.*-/, "");
    }
    const token = tokens.find((part) => part && !stop.has(part) && !/^c\d+$/.test(part));
    if (token) return token.split("-").filter(Boolean).pop() || fallback;
    const parsed = parseNumberUnit(text);
    if (["$", "€", "£", "¥"].includes(parsed.unit)) return "price";
    return fallback;
  }

  function augmentRepeatedCardFields(items, rows, columnIds, idByNode) {
    const perItem = items.map(leafFieldCandidates);
    const counts = new Map();
    for (const candidates of perItem) {
      const seen = new Set(candidates.map((candidate) => candidate.signature));
      for (const signature of seen) counts.set(signature, (counts.get(signature) || 0) + 1);
    }
    const repeatable = new Set([...counts].filter(([, count]) => count >= 2).map(([signature]) => signature));
    let fallback = 1;
    for (let index = 0; index < items.length; index++) {
      const row = rows[index];
      if (!row) continue;
      const existing = new Set(row.cells.map((cell) => flat(cell.text).toLowerCase()).filter(Boolean));
      for (const candidate of perItem[index]) {
        if (!repeatable.has(candidate.signature)) continue;
        const normal = flat(candidate.text).toLowerCase();
        if (existing.has(normal)) continue;
        const id = genericFieldId(candidate.node, candidate.text, `field-${fallback++}`);
        if (row.cells.some((cell) => cell.column === id)) continue;
        const refs = refsIn(candidate.node, idByNode);
        const parsed = parseNumberUnit(candidate.text);
        const textual = ["content", "description", "body", "summary", "text"].includes(id);
        const currency = currencyCodeForSymbol(textual ? "" : parsed.unit);
        row.cells.push({
          column: id,
          text: flat(candidate.text),
          value: textual ? null : parsed.value,
          unit: textual ? "" : parsed.unit,
          state: currency ? { currency } : {},
          ref: refs.length ? refs[0] : null,
          href: firstHrefIn(candidate.node),
        });
        existing.add(normal);
        if (!columnIds.includes(id)) columnIds.push(id);
      }
    }
  }

  function cardRow(item, index, idByNode, usedKeys) {
    const fields = cardFields(item);
    const columns = fields.map((field) => field.id);
    const cells = fields.map((field) => {
      const refs = refsIn(field.node, idByNode);
      return {
        column: field.id,
        text: field.text,
        value: field.value,
        unit: field.unit,
        state: field.state,
        ref: refs.length ? refs[0] : null,
        href: field.href || firstHrefIn(field.node),
      };
    });
    const source = sourceIdWithin(item);
    let key;
    let quality;
    if (source) {
      key = uniqueRowKey(source, "source_id", usedKeys);
      quality = "source_id";
    } else {
      const href = firstHrefIn(item);
      if (href) {
        key = uniqueRowKey(href, "href", usedKeys);
        quality = "href";
      } else {
        key = `row-${index}`;
        quality = "position";
      }
    }
    return { columns, row: { key, key_quality: quality, cells, actions: refsIn(item, idByNode) } };
  }

  function capitalise(id) {
    return id.replace(/[-_]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
  }


  function reviewEvidenceIn(item) {
    const content = item.querySelector('.review-content,[itemprop="reviewBody"],[class*="review-body"],[itemtype*="Review"]');
    if (!content) return false;
    return !!item.querySelector('.rating-result,[class*="author"],[itemprop="author"],time,[class*="date"]');
  }

  function detectCardCollections(idByNode, truncated, claimed = new Set()) {
    const collections = [];
    const usedItems = [];
    const containers = [...document.querySelectorAll('ol,ul,div,section,main,[role="list"]')];
    for (const container of containers) {
      if (claimed.has(container)) continue;
      if (!isVisible(container)) continue;
      const groups = new Map();
      for (const child of [...container.children]) {
        if (!isVisible(child) || child.matches("script,style,template")) continue;
        const sig = itemSignature(child);
        if (!groups.has(sig)) groups.set(sig, []);
        groups.get(sig).push(child);
      }
      const scopePager = pagerFor(container, idByNode);
      const pagerEvidence = scopePager.next_ref !== null || scopePager.prev_ref !== null || scopePager.page_label !== "";
      const matches = [...groups.values()].filter((items) => items.length >= 2)
        .sort((a, b) => b.length - a.length);
      for (const items of matches) {
        if (items.some((item) => usedItems.some((used) => used === item || used.contains(item)))) continue;
        if (items.some((item) => item.closest("table,[role='row']") || item.querySelector(":scope > table"))) continue;
        const usedKeys = new Set();
        const parsed = items.map((item, index) => cardRow(item, index, idByNode, usedKeys));
        const rows = parsed.map((p) => p.row).filter((row) => row.cells.length);
        const reviewEvidence = items.some(reviewEvidenceIn);
        const minimumItems = pagerEvidence ? 1 : reviewEvidence ? 2 : 3;
        if (rows.length < minimumItems) continue;
        if (items.length < 3) {
          const stronglyStructured = rows.every((row) => row.cells.filter((cell) => cell.column !== "text").length >= 2);
          if (!(pagerEvidence || reviewEvidence) || !stronglyStructured) continue;
          if (items.some((item) => item.matches('ol,ul,[role="list"]') || item.querySelector('ol,ul,[role="list"]'))) continue;
        }
        const columnIds = [];
        for (const p of parsed) for (const id of p.columns) if (!columnIds.includes(id)) columnIds.push(id);
        augmentRepeatedCardFields(items, rows, columnIds, idByNode);
        const meaningful = rows.some((row) => row.cells.some((cell) => cell.column !== "text"));
        const richText = rows.every((row, index) => nodeText(items[index]).length > 2);
        const structured = rows.some((row) => row.cells.some((cell) => cell.column !== "title")) ||
          items.some((item) => item.querySelector("button,input,select,textarea,img") || item.children.length >= 2);
        if (!meaningful && !richText) continue;
        if (!structured) continue;
        const onlyNames = rows.every((row) => row.cells.every((cell) => cell.column === "title" || cell.column === "text"));
        if (onlyNames) continue;
        const scope = container;
        const pager = scopePager;
        const loading = loadingNear(scope);
        const fs = filterAndSortFor(scope);
        collections.push({
          id: `cards-${collections.length + 1}`,
          kind: "cards",
          label: labelForCollection(container),
          columns: columnIds.map((id) => ({ id, label: capitalise(id) })),
          rows,
          coverage: {
            seen: rows.length,
            total: loading ? null : pager.total,
            complete: loading ? false : !truncated && (pager.total !== null ? rows.length >= pager.total : pager.next_ref === null),
            state: loading ? "loading" : "loaded",
          },
          pager: publicPager(pager),
          sort: fs.sort,
          filter: fs.filter,
        });
        usedItems.push(...items);
        break;
      }
    }
    return collections;
  }


  function commonContainer(nodes) {
    let container = nodes[0] && parentOf(nodes[0]);
    while (container && !nodes.every((node) => container.contains(node))) container = parentOf(container);
    return container;
  }

  function radioFieldLabel(container) {
    let found = "";
    for (let n = container; n && n.nodeType === 1 && !["FORM", "BODY", "HTML"].includes(n.tagName); n = parentOf(n)) {
      if (!n.matches(".admin__field,.field")) continue;
      const label = n.querySelector(":scope > label.admin__field-label, :scope > legend, :scope > .legend, :scope > label.label");
      const text = label ? nodeText(label).replace(/[★☆]/g, "").trim() : "";
      if (text) found = text;
    }
    return clip(found, 100);
  }

  function isStarRadioGroup(radios, container) {
    if (radios.length < 3) return false;
    const sig = `${radios[0].name || ""} ${container.className || ""} ${nodeText(container)}`.toLowerCase();
    return sig.includes("rating") || sig.includes("star") || nodeText(container).includes("★");
  }

  function detectStarRadioCollections(idByNode, truncated) {
    const groups = new Map();
    for (const radio of document.querySelectorAll('input[type="radio"][name]')) {
      const name = flat(radio.getAttribute("name"));
      if (!groups.has(name)) groups.set(name, []);
      groups.get(name).push(radio);
    }
    const rows = [];
    let label = "";
    for (const [name, radios] of groups) {
      if (radios[0].closest('tr,[role="row"],.review-field-rating')) continue;
      const container = commonContainer(radios);
      if (!container || !isStarRadioGroup(radios, container)) continue;
      const rating = ratingInfo(container);
      if (!rating) continue;
      const field = radioFieldLabel(container) || name;
      if (!label) {
        const form = container.closest("form,fieldset,main") || container;
        label = labelForCollection(form);
      }
      rows.push({
        key: name,
        key_quality: "source_id",
        cells: [
          { column: "field", text: field, value: null, unit: "", state: {}, ref: null, href: "" },
          {
            column: "rating",
            text: rating.text,
            value: rating.value,
            unit: "stars",
            state: { ...rating.state, group: name },
            ref: null,
            href: "",
          },
        ],
        actions: refsIn(container, idByNode),
      });
    }
    if (!rows.length) return [];
    return [{
      id: "list-1",
      kind: "list",
      label,
      columns: [{ id: "field", label: "Field" }, { id: "rating", label: "Rating" }],
      rows,
      coverage: { seen: rows.length, total: rows.length, complete: !truncated },
      pager: null,
      sort: "",
      filter: "",
    }];
  }

  function syntheticTextNode(doc, text) {
    const node = doc.createElement("span");
    node.textContent = text;
    return node;
  }

  function removeNodes(root, selector) {
    for (const node of [...root.querySelectorAll(selector)]) node.remove();
  }

  function textEntries(root) {
    const clone = root.cloneNode(true);
    removeNodes(clone, 'script,style,nav,header,footer,form,input,select,button,table,[role="table"],[role="grid"]');
    for (const br of [...clone.querySelectorAll("br")]) br.replaceWith(root.ownerDocument.createTextNode("\n"));
    const raw = clone.innerText !== undefined ? clone.innerText : clone.textContent;
    const lines = String(raw || "").split(/\n+/).map((line) => flat(line)).filter(Boolean);
    const entries = [];
    const doc = root.ownerDocument;
    for (const line of lines) {
      const match = line.match(/^([^:]{2,64}):\s*(.{1,260})$/);
      if (!match) continue;
      entries.push([
        syntheticTextNode(doc, match[1].trim()),
        syntheticTextNode(doc, match[2].trim()),
      ]);
      if (entries.length >= 12) break;
    }
    return entries;
  }

  function labeledBodyEntries(root) {
    if (!root.querySelector) return [];
    const labelNode = root.querySelector([
      ':scope > h1', ':scope > h2', ':scope > h3', ':scope > h4',
      ':scope > .title', ':scope > .block-title', ':scope > .box-title',
      ':scope > [class*="title"]', ':scope > strong', ':scope > b',
    ].join(","));
    const label = labelNode ? clip(nodeText(labelNode), 80) : "";
    if (!label) return [];
    const clone = root.cloneNode(true);
    const definitionTerm = clone.querySelector("dl dt");
    removeNodes(clone, 'script,style,nav,header,footer,form,input,select,button,table,[role="table"],[role="grid"]');
    for (const br of [...clone.querySelectorAll("br")]) br.replaceWith(root.ownerDocument.createTextNode("\n"));
    const cloneLabel = clone.querySelector('h1,h2,h3,h4,.title,.block-title,.box-title,[class*="title"],strong,b');
    if (cloneLabel) cloneLabel.remove();
    let text = clip(clone.innerText !== undefined ? clone.innerText : clone.textContent, 320);
    if (definitionTerm && /payment|method/i.test(label)) {
      const termText = clip(nodeText(definitionTerm), 120);
      if (termText) text = termText;
    }
    if (!text || text === label || text.length < 8) return [];
    return [[syntheticTextNode(root.ownerDocument, label), syntheticTextNode(root.ownerDocument, text)]];
  }

  function detailKeyValueCollections(idByNode, truncated) {
    const out = [];
    const seen = new Set();
    const addCollection = (root, entries, preferredLabel = "", suffix = "") => {
      if (!entries.length || out.length >= 8) return;
      const signature = entries.map(([name, value]) => `${flat(name.textContent)}=${flat(value.textContent)}`).join("|");
      if (!signature || seen.has(signature)) return;
      seen.add(signature);
      const label = preferredLabel || labelForCollection(root) || "Details";
      out.push(keyValueCollection(root, out.length + 1, entries, truncated, label, suffix || `-detail-${out.length + 1}`));
    };

    const componentSelector = '[class*="box"],[class*="method"]';
    const groupedEntries = new Map();
    for (const root of document.querySelectorAll(componentSelector)) {
      if (!isVisible(root) || root.closest('table,[role="table"],[role="grid"],dl')) continue;
      if (root.querySelector('table,[role="table"],[role="grid"]')) continue;
      const entries = labeledBodyEntries(root);
      const parent = root.parentElement;
      const context = [
        root.className, root.getAttribute("aria-label"), entries.length ? flat(entries[0][0].textContent) : "",
        parent && parent.className, parent && parent.getAttribute("aria-label"), parent && labelForCollection(parent),
      ].join(" ");
      if (!/\border\b|\baccount\b|address|shipping|billing|payment|customer|detail|summary|information/i.test(context)) continue;
      const container = root.parentElement;
      if (container && entries.length && container.querySelectorAll(componentSelector).length >= 2) {
        if (!groupedEntries.has(container)) groupedEntries.set(container, []);
        groupedEntries.get(container).push(...entries);
      } else {
        addCollection(root, entries);
      }
    }
    for (const [container, entries] of groupedEntries) addCollection(container, entries.slice(0, 12));

    const selector = [
      'section[aria-label]', 'article[aria-label]', 'aside[aria-label]',
      '[aria-label*="detail" i]', '[aria-label*="summary" i]', '[aria-label*="information" i]', '[aria-label*="address" i]',
      '[class*="detail"]', '[class*="summary"]', '[class*="information"]', '[class*="address"]',
      'address',
    ].join(",");
    for (const root of document.querySelectorAll(selector)) {
      if (!isVisible(root) || root.closest('table,[role="table"],[role="grid"],dl')) continue;
      if (root.querySelector('table,[role="table"],[role="grid"]')) continue;
      if (root.querySelectorAll(componentSelector).length >= 2) continue;
      const rect = root.getBoundingClientRect();
      if (!rect.width || !rect.height || rect.height > Math.max(500, vh * 0.9)) continue;
      const text = clip(root.innerText !== undefined ? root.innerText : root.textContent, 600);
      if (text.length < 12 || text.length > 600) continue;
      let entries = textEntries(root);
      if (!entries.length) entries = labeledBodyEntries(root);
      addCollection(root, entries);
    }

    if (out.length) {
      const facts = [];
      const doc = document;
      const main = doc.querySelector("main") || doc.body;
      const statusNode = [...main.querySelectorAll('[class*="status"],[class*="state"]')].find((node) => !node.closest('table,[role="table"],[role="grid"]'));
      const status = statusNode ? clip(nodeText(statusNode), 60) : "";
      if (status && status.length <= 40) {
        facts.push([syntheticTextNode(doc, "Status"), syntheticTextNode(doc, status)]);
      }
      const factRoot = main.cloneNode(true);
      removeNodes(factRoot, 'table,[role="table"],[role="grid"],nav,script,style');
      const timeNode = [...factRoot.querySelectorAll("time[datetime]")][0];
      let dateText = timeNode ? clip(nodeText(timeNode) || timeNode.getAttribute("datetime"), 80) : "";
      if (!dateText) {
        const dateMatch = flat(factRoot.innerText || factRoot.textContent).match(/\b(?:\d{1,2}\/\d{1,2}\/\d{2,4}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},\s+\d{4})\b/i);
        if (dateMatch) dateText = dateMatch[0];
      }
      if (dateText) facts.push([syntheticTextNode(doc, "Date"), syntheticTextNode(doc, dateText)]);
      const heading = main.querySelector("h1") || doc.querySelector("h1");
      const headingText = heading ? clip(nodeText(heading), 100) : "";
      if (headingText) facts.push([syntheticTextNode(doc, "Heading"), syntheticTextNode(doc, headingText)]);
      if (facts.length >= 2) addCollection(main, facts, "Summary", "-page-details");
    }
    return out;
  }

  function dedupeCollections(collections) {
    const seen = new Set();
    return collections.filter((collection) => {
      const signature = `${collection.kind}|${collection.columns.map((c) => c.id).join(",")}|${collection.rows.map((r) => r.key).join(",")}`;
      if (seen.has(signature)) return false;
      seen.add(signature);
      return true;
    });
  }


  // ---- assemble ------------------------------------------------------------------------

  function sparseElement(element) {
    const out = { ...element };
    for (const key of ["context", "tag", "href", "group", "node_id", "selected_option"]) if (out[key] === "") delete out[key];
    for (const key of ["checked", "selected", "value", "expanded"]) if (out[key] === null) delete out[key];
    for (const key of ["focused", "active_region", "current"]) if (out[key] === false) delete out[key];
    if (out.in_viewport === true) delete out.in_viewport;
    if (out.enabled === true) delete out.enabled;
    if (out.conf === 1.0) delete out.conf;
    if (out.source === "dom") delete out.source;
    return out;
  }

  function sparseCell(cell) {
    const out = { ...cell };
    for (const key of ["text", "unit", "href"]) if (out[key] === "") delete out[key];
    for (const key of ["value", "ref"]) if (out[key] === null) delete out[key];
    if (out.state && Object.keys(out.state).length === 0) delete out.state;
    return out;
  }

  function sparseRow(row) {
    const out = { ...row, cells: row.cells.map(sparseCell) };
    if (out.key_quality === "position") delete out.key_quality;
    if (!out.actions || out.actions.length === 0) delete out.actions;
    for (const key of ["depth", "parent_key", "selected", "expanded", "unvisited"]) if (out[key] === null || out[key] === undefined) delete out[key];
    return out;
  }

  function sparseCollection(collection) {
    const out = { ...collection, rows: collection.rows.map(sparseRow) };
    if (out.pager) {
      const pager = { ...out.pager };
      if (pager.page_label === "") delete pager.page_label;
      out.pager = Object.keys(pager).length ? pager : null;
    }
    if (out.sort === "") delete out.sort;
    if (out.filter === "") delete out.filter;
    return out;
  }


  function navLabel(el) {
    const own = flat(el.innerText !== undefined ? el.innerText : "");
    const content = flat(el.textContent);
    const visibleOwn = own && content && own.toLowerCase() === content.toLowerCase() ? content : own;
    return clip(
      flat(el.getAttribute("aria-label")) || labelledByText(el) || visibleOwn || content ||
      flat(el.getAttribute("title")) || iconText(el),
      MAX_TEXT,
    );
  }

  function navInteractive(el) {
    return el.matches('a[href],button,summary,[role="menuitem"],[role="menuitemcheckbox"],[role="menuitemradio"],[role="treeitem"]');
  }

  function menuHidden(el) {
    if (!isVisible(el)) return true;
    const r = el.getBoundingClientRect();
    const win = el.ownerDocument.defaultView;
    return r.width < 1 || r.height < 1 || r.right < 0 || r.bottom < 0 || r.left > win.innerWidth;
  }

  function firstControlIn(node, excluded) {
    if (!node || node.nodeType !== 1) return null;
    if (node !== excluded && navInteractive(node) && navLabel(node)) return node;
    for (const child of node.children || []) {
      if (child === excluded || child.contains(excluded)) continue;
      if (navInteractive(child) && navLabel(child)) return child;
      if (!child.matches('ul,div[hidden],[role="menu"],.submenu,.mega-panel')) {
        const found = firstControlIn(child, excluded);
        if (found) return found;
      }
    }
    return null;
  }

  function controlledTrigger(container) {
    const id = flat(container.id);
    if (id) {
      const root = container.getRootNode();
      const controls = [...root.querySelectorAll('[aria-controls],[aria-owns]')];
      for (const control of controls) {
        const ids = `${control.getAttribute('aria-controls') || ''} ${control.getAttribute('aria-owns') || ''}`;
        if (ids.split(/\s+/).includes(id) && navLabel(control)) return control;
      }
      const labelled = flat(container.getAttribute('aria-labelledby')).split(/\s+/).filter(Boolean)[0];
      if (labelled) {
        const trigger = root.getElementById && root.getElementById(labelled);
        if (trigger && navLabel(trigger)) return trigger;
      }
    }
    return null;
  }

  function listMenuContainer(node) {
    if (!node.matches('ul,ol,[role="menu"]')) return false;
    const parent = parentOf(node);
    if ((node.tagName === 'UL' || node.tagName === 'OL') && parent && /(?:^|\s)column(?:\s|$)/i.test(`${parent.className || ''}`)) return false;
    return true;
  }

  function panelMenuContainer(node) {
    if (!node.matches('div,section,[role="menu"]')) return false;
    const classText = `${node.className || ''} ${node.getAttribute('data-role') || ''}`;
    if (/(?:submenu|dropdown|mega|flyout|menu-panel|nav-panel)/i.test(classText)) return true;
    return Boolean(node.id && controlledTrigger(node));
  }

  function menuContainer(node) {
    return listMenuContainer(node) || panelMenuContainer(node);
  }

  function controlWithinItem(item, boundary) {
    const walk = (node) => {
      if (!node || node === boundary || node.contains(boundary)) return null;
      if (navInteractive(node) && navLabel(node)) return node;
      if (menuContainer(node)) return null;
      for (const child of node.children || []) {
        const found = walk(child);
        if (found) return found;
      }
      return null;
    };
    for (const child of item.children || []) {
      const found = walk(child);
      if (found) return found;
    }
    return null;
  }

  function titleElement(node) {
    if (!node.matches('strong,span,h2,h3,h4,h5,h6')) {
      const classText = `${node.className || ''}`;
      if (!/title/i.test(classText)) return false;
    }
    return Boolean(navLabel(node));
  }

  function titleWithinItem(item, boundary) {
    const walk = (node) => {
      if (!node || node === boundary || node.contains(boundary)) return null;
      if (titleElement(node)) return node;
      if (menuContainer(node)) return null;
      for (const child of node.children || []) {
        const found = walk(child);
        if (found) return found;
      }
      return null;
    };
    for (const child of item.children || []) {
      const found = walk(child);
      if (found) return found;
    }
    return null;
  }

  function directItemTrigger(container) {
    let item = parentOf(container);
    while (item && panelMenuContainer(item) && !listMenuContainer(item)) {
      item = parentOf(item);
    }
    for (; item; item = parentOf(item)) {
      if (item !== container && menuContainer(item)) return null;
      if (item.matches('li,[role="treeitem"]')) {
        return controlWithinItem(item, container) || titleWithinItem(item, container);
      }
      if (item.matches('ul,ol,[role="menu"],nav,[role="navigation"],header,aside,body,html')) return null;
    }
    return null;
  }

  function precedingColumnTrigger(container) {
    const parent = parentOf(container);
    if (!parent || !parent.matches('div,section')) return null;
    let inHiddenPanel = false;
    for (let node = parent; node; node = parentOf(node)) {
      if (panelMenuContainer(node) && menuHidden(node)) {
        inHiddenPanel = true;
        break;
      }
      if (node.matches('nav,[role="navigation"],header,aside,li,body,html')) break;
    }
    if (!inHiddenPanel) return null;
    for (let sibling = container.previousElementSibling; sibling; sibling = sibling.previousElementSibling) {
      if (sibling.matches('li')) continue;
      if (navInteractive(sibling) && navLabel(sibling)) return sibling;
      if (!menuContainer(sibling)) {
        const direct = firstControlIn(sibling, container);
        if (direct) return direct;
      }
    }
    return null;
  }

  function nearestListScope(node) {
    for (let current = node; current; current = parentOf(current)) {
      if (listMenuContainer(current)) return current;
    }
    return null;
  }

  function triggerForContainer(container) {
    const explicit = controlledTrigger(container);
    if (explicit) return explicit;
    const itemTrigger = directItemTrigger(container);
    if (itemTrigger) return itemTrigger;

    if (listMenuContainer(container)) return precedingColumnTrigger(container);

    let host = container;
    for (let depth = 0; depth < 4 && host; depth += 1) {
      const hostList = nearestListScope(host);
      for (let sibling = host.previousElementSibling; sibling; sibling = sibling.previousElementSibling) {
        if (sibling.matches('li')) continue;
        if (hostList && nearestListScope(sibling) === hostList) continue;
        if (navInteractive(sibling) && navLabel(sibling)) return sibling;
        if (!menuContainer(sibling)) {
          const direct = firstControlIn(sibling, host);
          if (direct) return direct;
        }
      }
      const parent = parentOf(host);
      if (!parent || parent.matches('nav,[role="navigation"],header,aside,body,html')) break;
      host = parent;
    }
    return null;
  }

  function nearestHiddenMenuContainer(el, root) {
    for (let node = parentOf(el); node && node !== root && node.tagName !== 'BODY'; node = parentOf(node)) {
      if (menuContainer(node) && menuHidden(node)) return node;
    }
    return null;
  }

  function collectHiddenNavigation() {
    const rootSelector = 'nav,[role="navigation"],[role="menu"],[role="menubar"],header,aside';
    const allRoots = [...document.querySelectorAll(rootSelector)];
    const roots = allRoots.filter((root) => !allRoots.some((other) => other !== root && other.contains(root)));
    const scannedItems = [];
    const seenNodes = new Set();
    const MAX_SCANNED_CONTROLS = 1600;
    const MAX_ITEMS = 400;
    let scanned = 0;
    let order = 0;
    for (const root of roots) {
      if (scanned >= MAX_SCANNED_CONTROLS) break;
      for (const el of root.querySelectorAll('a[href],button,summary,[role="menuitem"],[role="menuitemcheckbox"],[role="menuitemradio"],[role="treeitem"]')) {
        if (scanned >= MAX_SCANNED_CONTROLS) break;
        scanned += 1;
        if (seenNodes.has(el)) continue;
        seenNodes.add(el);
        const label = navLabel(el);
        if (!label) continue;
        const container = nearestHiddenMenuContainer(el, root);
        if (!container && !menuHidden(el)) continue;
        const chain = [];
        const seenTriggers = new Set();
        let current = el;
        let currentContainer = container;
        for (let depth = 0; currentContainer && depth < 6; depth += 1) {
          const trigger = triggerForContainer(currentContainer);
          if (!trigger || seenTriggers.has(trigger)) break;
          seenTriggers.add(trigger);
          const triggerLabel = navLabel(trigger);
          if (!triggerLabel || triggerLabel === label) break;
          chain.unshift(triggerLabel);
          current = trigger;
          currentContainer = nearestHiddenMenuContainer(current, root);
        }
        scannedItems.push({
          label,
          role: roleOf(el),
          tag: el.tagName.toLowerCase(),
          href: hrefOf(el),
          path: [...chain, label],
          order: order += 1,
        });
      }
    }
    scannedItems.sort((left, right) => (left.path.length - right.path.length) || (left.order - right.order));
    const out = [];
    const seen = new Set();
    for (const item of scannedItems) {
      if (out.length >= MAX_ITEMS) break;
      const key = `${item.label}|${item.href}|${item.path.join('>')}`;
      if (!seen.has(key)) {
        seen.add(key);
        delete item.order;
        out.push(item);
      }
    }
    return out;
  }

  const focusRegions = new WeakMap();

  function observationState(el) {
    const root = el.getRootNode();
    const focusedNode = root.activeElement || null;
    if (!focusRegions.has(root)) {
      let region = null;
      if (focusedNode) {
        for (let node = parentOf(focusedNode); node; node = parentOf(node)) {
          if (node.matches('form,fieldset,section,[role="group"],[role="toolbar"],[role="tabpanel"]')) {
            region = node;
            break;
          }
        }
      }
      focusRegions.set(root, region);
    }
    const focusRegion = focusRegions.get(root);
    let activeRegion = false;
    let current = false;
    for (let node = el; node; node = parentOf(node)) {
      const ariaCurrent = node.getAttribute('aria-current');
      current ||= !!ariaCurrent && ariaCurrent !== 'false';
      activeRegion ||= node === focusRegion || node.matches('dialog[open],[role="dialog"],[role="alertdialog"],[role="menu"]');
    }
    return { focused: el === focusedNode && el !== el.ownerDocument.body, active_region: activeRegion, current };
  }

  function describe(entry) {
    const { el, kind, href, inViewport, abs } = entry;
    const { text, own } = textOf(el);
    if (kind === "cursor" && !text) return null;
    return {
      role: roleOf(el),
      text,
      context: contextOf(el, text, own),
      tag: el.tagName.toLowerCase(),
      box: [abs[0] / vw, abs[1] / vh, abs[2] / vw, abs[3] / vh].map((v) => round(v, 4)),
      abs_box: abs.map((v) => round(v, 1)),
      in_viewport: inViewport,
      enabled: !el.matches(":disabled") && !el.closest('[aria-disabled="true"]'),
      readonly: !!el.readOnly || el.getAttribute("aria-readonly") === "true",
      conf: 1.0,
      source: "dom",
      href,
      node_id: liveNodeId(el),
      ...observationState(el),
      ...stateOf(el),
    };
  }

  const entries = [];
  collect(document, { ox: 0, oy: 0, depth: 0 }, entries);
  const elements = [];
  const idByNode = new Map();
  for (const entry of dropNested(entries)) {
    try {
      const described = describe(entry);
      if (described) elements.push({ id: elements.length, ...described });
      if (described) {
        const ref = elements.length - 1;
        idByNode.set(entry.el, ref);
        for (let container = entry.el; container; container = parentOf(container)) {
          let refs = refsByContainer.get(container);
          if (!refs) {
            refs = [];
            refsByContainer.set(container, refs);
          }
          refs.push(ref);
        }
      }
    } catch (e) {
      // Skip elements whose text or context cannot be computed.
    }
  }
  const truncated = entries.length >= MAX_ELEMENTS;
  const tableCollections = [];
  const tableNodes = [...document.querySelectorAll('table,[role="table"],[role="grid"],[role="treegrid"]')];
  tableNodes.forEach((table, index) => {
    try {
      const collection = tableCollection(table, index + 1, idByNode, truncated);
      if (collection) tableCollections.push(collection);
      const footerEntries = footerKeyValueEntries(table, collection);
      if (footerEntries.length && collection) {
        tableCollections.push(keyValueCollection(table, index + 1, footerEntries, truncated, `${collection.label} Totals`, "-totals"));
      }
    } catch (e) {
      // Collection extraction is additive; a malformed table must not affect elements.
    }
  });
  let semanticLists = { collections: [], claimed: new Set() };
  try {
    semanticLists = detectSemanticLists(idByNode, truncated);
  } catch (e) {
    semanticLists = { collections: [], claimed: new Set() };
  }
  let detailKeyValues = [];
  try {
    detailKeyValues = detailKeyValueCollections(idByNode, truncated);
  } catch (e) {
    detailKeyValues = [];
  }
  let collections = tableCollections;
  try {
    collections = dedupeCollections([
      ...tableCollections,
      ...detectCardCollections(idByNode, truncated, semanticLists.claimed),
      ...detectStarRadioCollections(idByNode, truncated),
      ...detailKeyValues,
    ]);
  } catch (e) {
    collections = tableCollections;
  }
  collections = [...collections, ...semanticLists.collections];

  function visibleCached(el, cache) {
    if (!cache.has(el)) {
      try {
        cache.set(el, isVisible(el));
      } catch (e) {
        cache.set(el, false);
      }
    }
    return cache.get(el);
  }

  function wordBoundaryCut(text, limit) {
    if (text.length <= limit) return text;
    const prefix = text.slice(0, limit + 1);
    const space = prefix.lastIndexOf(" ", limit);
    const end = space > 0 ? space : limit;
    return text.slice(0, end).replace(/[\s,.;:–—-]+$/u, "");
  }

  function detailSummary(collections) {
    const main = document.querySelector('main,[role="main"]') || document.body;
    if (!main) return "";
    const headings = [...document.querySelectorAll("h1")].filter((h) => flat(h.innerText) && isVisible(h));
    if (headings.length !== 1) return "";
    const heading = flat(headings[0].innerText);
    const fields = [...main.querySelectorAll('input:not([type=hidden]):not([type=radio]):not([type=checkbox]):not([type=number]),select,textarea')].filter((el) => isVisible(el));
    if (fields.length >= 4) return "";
    const noiseAncestor = [
      "nav", "header", "footer", "form",
      '[class*="breadcrumb" i]', '[id*="breadcrumb" i]', '[aria-label*="breadcrumb" i]',
      '[class*="related" i]', '[id*="related" i]', '[data-testid*="related" i]', '[aria-label*="related" i]',
      '[class*="recommend" i]', '[id*="recommend" i]', '[data-testid*="recommend" i]', '[aria-label*="recommend" i]',
      '[class*="review" i]', '[id*="review" i]', '[data-testid*="review" i]', '[aria-label*="review" i]',
      '[class*="upsell" i]', '[id*="upsell" i]',
    ].join(",");
    const nodeByRef = new Map();
    for (const [node, ref] of idByNode.entries()) nodeByRef.set(ref, node);
    // A listing is several rows that lead elsewhere; specs, bullet lists and related items do not make a page a listing.
    for (const collection of collections) {
      if (!collection || collection.kind === "key_value") continue;
      const listed = (collection.rows || []).filter((row) => {
        const refs = [...(row.cells || []).map((cell) => cell.ref), ...(row.actions || [])];
        const nodes = refs.map((ref) => nodeByRef.get(ref)).filter(Boolean);
        return nodes.some((node) => !node.closest(noiseAncestor));
      });
      const dataTable = ["table", "grid"].includes(collection.kind) && (collection.rows || []).length >= 5;
      if (listed.length >= 3 || dataTable) return "";
    }
    // Prefer the page's own description block; otherwise read the main content in order.
    const described = [...main.querySelectorAll('[itemprop="description"],[id="description" i],[class~="description" i],[class~="overview" i]')]
      .filter((el) => !el.closest(noiseAncestor) && flat(el.innerText).length >= 40 && isVisible(el))
      .sort((a, b) => b.innerText.length - a.innerText.length)[0];
    const skip = [
      "script", "style", "noscript", "template", "svg", "canvas", "select", "button",
      "h1", "h2", "h3", "h4", "h5", "h6", '[role="heading"]', "a", "label", "table", "dl", "[hidden]", '[aria-hidden="true"]', noiseAncestor,
    ].join(",");
    const visibleCache = new WeakMap();
    const walker = document.createTreeWalker(described || main, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        const parent = node.parentElement;
        if (!parent || parent.closest(skip) || !visibleCached(parent, visibleCache)) return NodeFilter.FILTER_REJECT;
        return flat(node.nodeValue) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
      },
    });
    const parts = [];
    let chars = 0;
    for (let node = walker.nextNode(); node && chars < 1600; node = walker.nextNode()) {
      const text = flat(node.nodeValue);
      if (!text) continue;
      parts.push(text);
      chars += text.length + 1;
    }
    let text = flat(parts.join(" "));
    if (heading) text = flat(text.split(heading).join(" "));
    if (text.length < 40) return "";
    return wordBoundaryCut(text, 500);
  }

  function formControlEvidence(idByNode, elements, collections) {
    const rowRefs = new Set();
    for (const collection of collections || []) {
      for (const row of collection.rows || []) {
        for (const cell of row.cells || []) if (typeof cell.ref === "number") rowRefs.add(cell.ref);
        for (const ref of row.actions || []) if (typeof ref === "number") rowRefs.add(ref);
      }
    }
    const excludedAncestor = 'header,footer,nav,[role="banner"],[role="contentinfo"],[role="navigation"]';
    const fieldNodes = [...document.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image]),select,textarea')].filter((el) => {
      if (!isVisible(el) || el.matches(':disabled') || el.closest('[aria-disabled="true"],' + excludedAncestor)) return false;
      const ref = idByNode.get(el);
      if (ref === undefined || rowRefs.has(ref)) return false;
      const described = elements[ref];
      if (!described || !described.text) return false;
      const form = el.form || el.closest('form');
      const formText = form ? `${form.id} ${form.className} ${form.getAttribute('aria-label') || ''}` : '';
      const labelText = `${described.text} ${el.id || ''} ${el.getAttribute('name') || ''} ${formText}`.toLowerCase();
      if (/newsletter|subscribe|sign[ -]?in|log[ -]?in|password/.test(labelText)) return false;
      return true;
    });
    if (!fieldNodes.length) return [];
    const forms = new Set(fieldNodes.map((el) => el.form || el.closest('form')).filter(Boolean));
    const byRef = new Map();
    for (const el of fieldNodes) {
      const ref = idByNode.get(el);
      const item = { element: ref, kind: 'field' };
      if (el.tagName === 'SELECT') {
        const options = [...el.options].map((option) => flat(option.innerText || option.textContent)).filter(Boolean).slice(0, 6);
        if (options.length) item.options = options;
      }
      byRef.set(ref, item);
    }
    for (const el of document.querySelectorAll('button,input[type=submit],input[type=image]')) {
      if (!isVisible(el) || el.matches(':disabled') || el.closest('[aria-disabled="true"],' + excludedAncestor)) continue;
      const ref = idByNode.get(el);
      if (ref === undefined || rowRefs.has(ref) || byRef.has(ref)) continue;
      const type = (el.getAttribute('type') || (el.tagName === 'BUTTON' ? 'submit' : '')).toLowerCase();
      if (el.tagName === 'BUTTON' && type !== 'submit') continue;
      const form = el.form || el.closest('form');
      if (!form || !forms.has(form)) continue;
      const described = elements[ref];
      if (!described || !described.text) continue;
      byRef.set(ref, { element: ref, kind: 'submit' });
    }
    const ordered = [];
    for (const element of elements) {
      const item = byRef.get(element.id);
      if (item) ordered.push(item);
      if (ordered.length >= 12) break;
    }
    return ordered;
  }

  const root = document.documentElement || document.body;
  return {
    viewport: [vw, vh],
    doc_size: [Math.max((root && root.scrollWidth) || 0, vw), Math.max((root && root.scrollHeight) || 0, vh)],
    title: flat(document.title),
    detail_summary: detailSummary(collections),
    form_controls: formControlEvidence(idByNode, elements, collections),
    lang: flat((document.documentElement && document.documentElement.lang) || ""),
    elements: elements.map(sparseElement),
    collections: collections.map(sparseCollection),
    hidden_navigation: collectHiddenNavigation(),
    tracker_present: !!globalThis.__grounderMutationState,
    unobserved_roots: unobservedRoots,
    form_state: formStateHash(),
  };
}
