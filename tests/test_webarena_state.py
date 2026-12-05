import argparse
import copy
import json

import pytest

from tools import webarena


METRIC_OUTPUT = "\n".join([
    "sales_order\t189\t189",
    "quote\t40\t2023-04-23 16:42:28",
    "quote_item\t99\t2023-04-23 16:42:28",
    "wishlist_item\t0\tNULL",
    "catalog_compare_item\t0",
    "review\t308939",
    "customer_entity\t2023-04-23 16:42:28",
]) + "\n"


def fake_mysql_output(container: str, sql: str) -> str:
    if "SELECT 'sales_order'" in sql:
        return METRIC_OUTPUT
    if "FROM customer_address_entity" in sql:
        return "1\t27\t1\t1\t123 Main Street\t2023-04-23 16:42:28\n"
    if "FROM newsletter_subscriber" in sql:
        return "1\t1\t2023-04-23 16:42:28\t0\tother@example.com\t1\tabc\n"
    if "FROM ui_bookmark" in sql:
        return "1\t1\tproduct_listing\tdefault\t1\tDefault View\t{}\n"
    if "FROM admin_user" in sql:
        assert "`logdate`" not in sql
        assert "`lognum`" not in sql
        assert "`extra`" in sql
        return "1\tAdmin\tUser\tadmin@example.com\tadmin\thash\t2023-04-19 15:45:39\t0\t1\t{}\tNULL\tNULL\ten_US\t0\tNULL\tNULL\n"
    if "FROM core_config_data" in sql:
        assert "updated_at" not in sql
        return "1\t0\tdefault\tweb/unsecure/base_url\thttp://localhost/\n"
    if "FROM cms_page" in sql:
        return "1\tHome Page\thome\t1\n"
    if "FROM sales_order ORDER BY entity_id" in sql:
        return "1\t000000001\t2022-01-01 00:00:00\n"
    raise AssertionError(f"unexpected SQL for {container}: {sql}")


def test_collect_fingerprint_parses_mocked_mysql_output():
    fp = webarena.collect_fingerprint("all", query=fake_mysql_output)

    shopping = fp["sites"]["shopping"]
    assert shopping["sales_order"] == {"count": 189, "max_entity_id": 189}
    assert shopping["quote"] == {"count": 40, "max_updated_at": "2023-04-23 16:42:28"}
    assert shopping["wishlist_item"] == {"count": 0, "max_added_at": None}
    assert shopping["customer_address_entity"]["count"] == 1

    admin = fp["sites"]["shopping_admin"]
    assert admin["ui_bookmark"]["count"] == 1
    assert admin["admin_user"]["count"] == 1
    assert admin["core_config_data"]["count"] == 1
    assert admin["cms_page"]["count"] == 1
    assert admin["sales_order"]["count"] == 1


def fingerprint_fixture():
    return webarena.collect_fingerprint("all", query=fake_mysql_output)


def test_fingerprint_diffs_empty_for_same_state_and_ignores_capture_metadata():
    baseline = fingerprint_fixture()
    current = copy.deepcopy(baseline)
    current["captured_at"] = "later"
    assert webarena.fingerprint_diffs(baseline, current) == []


def test_fingerprint_diffs_reports_changed_scalar_and_checksum_fields():
    baseline = fingerprint_fixture()
    current = copy.deepcopy(baseline)
    current["sites"]["shopping"]["sales_order"]["count"] = 191
    current["sites"]["shopping"]["sales_order"]["max_entity_id"] = 191
    current["sites"]["shopping_admin"]["ui_bookmark"]["sha256"] = "changed"

    diffs = webarena.fingerprint_diffs(baseline, current)

    assert [(d["field"], d["baseline"], d["current"]) for d in diffs] == [
        ("shopping.sales_order.count", 189, 191),
        ("shopping.sales_order.max_entity_id", 189, 191),
        ("shopping_admin.ui_bookmark.sha256", baseline["sites"]["shopping_admin"]["ui_bookmark"]["sha256"], "changed"),
    ]


def test_fingerprint_diffs_reports_missing_and_added_fields():
    baseline = {"sites": {"shopping": {"sales_order": {"count": 1}}}}
    current = {"sites": {"shopping": {"quote": {"count": 2}}}}

    diffs = webarena.fingerprint_diffs(baseline, current)

    assert diffs == [
        {"field": "shopping.quote.count", "baseline": "<missing>", "current": 2},
        {"field": "shopping.sales_order.count", "baseline": 1, "current": "<missing>"},
    ]


def test_metric_map_rejects_incomplete_mocked_mysql_output():
    with pytest.raises(RuntimeError, match="quote_item"):
        webarena.metric_map("wa-shopping", webarena.SHOPPING_METRICS, lambda _c, _s: "sales_order\t1\t1\n")


def test_rows_checksum_changes_with_row_content():
    clean = webarena.rows_checksum("1\talpha\n2\tbeta\n")
    changed = webarena.rows_checksum("1\talpha\n2\tgamma\n")
    assert clean["count"] == changed["count"] == 2
    assert clean["sha256"] != changed["sha256"]



def test_check_state_reports_diffs_and_exits_one(tmp_path, monkeypatch, capsys):
    baseline = fingerprint_fixture()
    current = copy.deepcopy(baseline)
    current["sites"]["shopping"]["sales_order"]["count"] = 191
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(json.dumps(baseline))
    monkeypatch.setattr(webarena, "collect_fingerprint", lambda *args, **kwargs: current)

    with pytest.raises(SystemExit) as exc:
        webarena.cmd_check_state(argparse.Namespace(site="all", baseline=str(baseline_path)))

    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "state differs" in out
    assert "shopping.sales_order.count: baseline=189 current=191" in out


def test_check_state_prints_clean_for_matching_state(tmp_path, monkeypatch, capsys):
    baseline = fingerprint_fixture()
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(json.dumps(baseline))
    monkeypatch.setattr(webarena, "collect_fingerprint", lambda *args, **kwargs: copy.deepcopy(baseline))

    webarena.cmd_check_state(argparse.Namespace(site="all", baseline=str(baseline_path)))

    assert capsys.readouterr().out.strip() == "state clean"
