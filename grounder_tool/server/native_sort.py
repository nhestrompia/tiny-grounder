"""Detection and URL planning for collections whose backend already sorts pages."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from grounder.records import Collection, Page
from grounder_tool.server.semantic import canonical_label

NATIVE_SORT_PROBE_JS = r"""() => {
  const flat = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const out = [];
  for (const select of [...document.querySelectorAll('select')]) {
    const parent = select.parentElement;
    const wrapper = (parent && parent.closest('form,.toolbar,.sorter,[class*="sort"]')) || parent;
    const label = select.id && document.querySelector(`label[for="${CSS.escape(select.id)}"]`);
    const labelText = flat((label && label.textContent) || select.getAttribute('aria-label') || select.name || select.id);
    const signature = `${labelText} ${select.id} ${select.name} ${select.className} ${select.getAttribute('data-role') || ''}`;
    if (!/sort/i.test(signature)) continue;
    let mage = null;
    const holder = select.closest('[data-mage-init]') || (wrapper && wrapper.closest('[data-mage-init]'));
    if (holder) {
      try {
        const parsed = JSON.parse(holder.getAttribute('data-mage-init') || '{}');
        mage = parsed.productListToolbarForm || null;
      } catch (e) {}
    }
    const direction = wrapper && wrapper.querySelector('[data-role="direction-switcher"],a[class*="sorter-action"],button[class*="sorter-action"]');
    out.push({
      label: labelText,
      id: select.id || '',
      name: select.name || '',
      data_role: select.getAttribute('data-role') || '',
      value: select.value || '',
      selected_label: flat(select.selectedOptions[0] && select.selectedOptions[0].textContent),
      options: [...select.options].map((option) => ({
        value: option.value || '', label: flat(option.textContent), selected: option.selected,
      })),
      mage,
      direction: direction ? {
        text: flat(direction.textContent),
        title: flat(direction.getAttribute('title')),
        aria: flat(direction.getAttribute('aria-label')),
        data_value: flat(direction.getAttribute('data-value')),
        class_name: flat(direction.className),
      } : null,
    });
  }
  return out;
}"""

ORDER_PARAMETERS = ("product_list_order", "sort", "sort_by", "order", "orderby")
DIRECTION_PARAMETERS = ("product_list_dir", "dir", "direction", "sort_dir", "order_dir")
MAGENTO_ORDER_PARAMETER = "product_list_order"
MAGENTO_DIRECTION_PARAMETER = "product_list_dir"


@dataclass(frozen=True)
class UrlSortState:
    field: str
    direction: str
    order_parameter: str
    direction_parameter: str


@dataclass(frozen=True)
class NativeSortPlan:
    column: str
    direction: str
    option_value: str
    option_label: str
    order_parameter: str
    direction_parameter: str
    target_url: str
    already_active: bool
    source: str
    control_label: str = ""


def _key(value: Any) -> str:
    return canonical_label(str(value or "")).replace(" ", "")


def _direction(value: Any) -> str:
    text = str(value or "").casefold()
    if text.startswith("desc"):
        return "desc"
    if text.startswith("asc"):
        return "asc"
    return ""


def _query_pairs(url: str) -> list[tuple[str, str]]:
    return [(key.lower(), value) for key, value in parse_qsl(urlparse(url).query, keep_blank_values=True)]


def infer_url_sort(url: str) -> UrlSortState | None:
    pairs = _query_pairs(url)
    for order_parameter in ORDER_PARAMETERS:
        order = next((value for key, value in pairs if key == order_parameter), "")
        if not order:
            continue
        for direction_parameter in DIRECTION_PARAMETERS:
            direction = _direction(next((value for key, value in pairs if key == direction_parameter), ""))
            if direction:
                return UrlSortState(order, direction, order_parameter, direction_parameter)
    return None


def page_has_sort_control(page: Page) -> bool:
    for element in page.elements:
        label = canonical_label(f"{element.text} {element.context}")
        if element.role in {"combobox", "listbox"} and "sort" in label:
            return True
        if element.role in {"button", "link"} and (
            "set ascending direction" in label or "set descending direction" in label or "sort direction" in label
        ):
            return True
    return False


def _inverse_direction_label(text: str) -> str:
    label = canonical_label(text)
    if "set descending direction" in label:
        return "asc"
    if "set ascending direction" in label:
        return "desc"
    return ""


def control_sort_state(page: Page) -> tuple[str, str]:
    field = ""
    target_direction = ""
    for element in page.elements:
        label = canonical_label(f"{element.text} {element.context}")
        if element.role in {"combobox", "listbox"} and "sort" in label and not field:
            field = str(element.value or element.text or "")
        if element.role in {"button", "link"} and not target_direction:
            target_direction = _inverse_direction_label(f"{element.text} {element.context}")
    return field, target_direction


def current_sort_state(page: Page) -> UrlSortState | None:
    from_url = infer_url_sort(page.url)
    control_field, control_direction = control_sort_state(page)
    if from_url is not None:
        if control_field and _key(control_field) != _key(from_url.field):
            return None
        if control_direction and control_direction != from_url.direction:
            return None
        return from_url
    if control_field and control_direction:
        return UrlSortState(control_field, control_direction, "", "")
    return None


def column_names(collection: Collection, column: str) -> set[str]:
    names = {str(column)}
    spec = next((item for item in collection.columns if str(item.get("id") or "") == str(column)), None)
    if spec is not None:
        names.add(str(spec.get("label") or ""))
    return {_key(name) for name in names if _key(name)}


def _option_matches(option: dict[str, Any], names: set[str]) -> bool:
    return bool({_key(option.get("value")), _key(option.get("label"))} & names)


def _probe_direction(control: dict[str, Any]) -> str:
    direction = control.get("direction") if isinstance(control.get("direction"), dict) else {}
    combined = " ".join(str(direction.get(key) or "") for key in ("text", "title", "aria"))
    inverse = _inverse_direction_label(combined)
    if inverse:
        return inverse
    target = _direction(direction.get("data_value"))
    if target:
        return "asc" if target == "desc" else "desc"
    class_name = str(direction.get("class_name") or "")
    if "sort-desc" in class_name:
        return "desc"
    if "sort-asc" in class_name:
        return "asc"
    return ""


def _parameters(control: dict[str, Any]) -> tuple[str, str]:
    mage = control.get("mage") if isinstance(control.get("mage"), dict) else {}
    order = str(mage.get("order") or "")
    direction = str(mage.get("direction") or "")
    if order and direction and mage.get("post") is not True:
        return order, direction
    if str(control.get("data_role") or "") == "sorter":
        return MAGENTO_ORDER_PARAMETER, MAGENTO_DIRECTION_PARAMETER
    return "", ""


def build_sorted_url(url: str, order_parameter: str, direction_parameter: str, order_value: str, direction: str) -> str:
    parts = urlparse(url)
    removed = {order_parameter.lower(), direction_parameter.lower(), "p"}
    pairs = [
        (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in removed
    ]
    pairs.extend([(order_parameter, order_value), (direction_parameter, direction)])
    return urlunparse(parts._replace(query=urlencode(pairs)))


def plan_from_controls(
    page: Page,
    collection: Collection,
    column: str,
    direction: str,
    controls: list[dict[str, Any]],
) -> NativeSortPlan | None:
    names = column_names(collection, column)
    direction = _direction(direction)
    if direction not in {"asc", "desc"}:
        return None
    for control in controls:
        options = control.get("options") if isinstance(control.get("options"), list) else []
        option = next((item for item in options if isinstance(item, dict) and _option_matches(item, names)), None)
        if option is None:
            continue
        order_parameter, direction_parameter = _parameters(control)
        if not order_parameter or not direction_parameter:
            continue
        option_value = str(option.get("value") or option.get("label") or "")
        target_url = build_sorted_url(page.url, order_parameter, direction_parameter, option_value, direction)
        current = current_sort_state(page)
        active = bool(
            current is not None
            and _key(current.field) in names
            and current.direction == direction
        )
        return NativeSortPlan(
            column=column,
            direction=direction,
            option_value=option_value,
            option_label=str(option.get("label") or option.get("value") or ""),
            order_parameter=order_parameter,
            direction_parameter=direction_parameter,
            target_url=target_url,
            already_active=active,
            source="url_parameters",
            control_label=str(control.get("label") or ""),
        )
    return None


def active_plan_if_sorted(page: Page, collection: Collection, column: str, direction: str) -> NativeSortPlan | None:
    direction = _direction(direction)
    current = current_sort_state(page)
    names = column_names(collection, column)
    if current is None or direction not in {"asc", "desc"} or _key(current.field) not in names or current.direction != direction:
        return None
    return NativeSortPlan(
        column=column,
        direction=direction,
        option_value=current.field,
        option_label=current.field,
        order_parameter=current.order_parameter,
        direction_parameter=current.direction_parameter,
        target_url=page.url,
        already_active=True,
        source="active_url_parameters" if current.order_parameter else "active_control",
    )


def parse_probe_result(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return []
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]
