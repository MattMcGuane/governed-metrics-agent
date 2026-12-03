import copy

import pytest
import yaml

from governed_metrics_agent.metrics import (
    CatalogError,
    UnsafeSQLError,
    default_catalog_path,
    load_catalog,
    parse_catalog,
)
from governed_metrics_agent.metrics.guard import assert_fragment_safe
from governed_metrics_agent.metrics.loader import EXAMPLE_CATALOG


def _good() -> dict:
    return copy.deepcopy(yaml.safe_load(EXAMPLE_CATALOG.read_text()))


def test_example_catalog_loads_and_is_flagged_example() -> None:
    cat = load_catalog(EXAMPLE_CATALOG)
    assert cat.is_example
    m = cat.metrics["order_count"]
    assert m.expression == "COUNT(DISTINCT o.order_id)"
    assert set(m.dimensions) == {"month", "order_status", "customer_state", "product_category"}
    assert m.time_column == "o.order_purchase_timestamp"
    assert len(cat.refusals) == 2 and cat.refusals[0].pattern is not None
    assert cat.refusals[1].pattern is None


def test_default_path_prefers_real_catalog_when_present() -> None:
    # No metrics/metrics.yaml is committed by the scaffold; the example is the fallback.
    assert default_catalog_path().name in {"metrics.yaml", "metrics.example.yaml"}


@pytest.mark.parametrize(
    "mutate, needle",
    [
        (lambda d: d.update(extra=1), "unknown key"),
        (lambda d: d.update(version=2), "version"),
        (lambda d: d["metrics"]["order_count"].update(filter=["x"]), "unknown key"),
        (lambda d: d["metrics"]["order_count"].pop("owner"), "missing required"),
        (lambda d: d["metrics"]["order_count"].update(expression="o.order_id"), "aggregate"),
        (lambda d: d["metrics"]["order_count"].update(expression="COUNT(*); DROP TABLE orders"), "';'"),
        (lambda d: d["metrics"]["order_count"].update(from_="x"), "unknown key"),
        (lambda d: d["metrics"]["order_count"].update(**{"from": "orders o WHERE 1=1"}), "predicates"),
        (lambda d: d["metrics"]["order_count"].update(filters="o.x = 1"), "list"),
        (lambda d: d["metrics"]["order_count"]["dimensions"].update(period="o.order_status"), "reserved"),
        (lambda d: d["metrics"]["order_count"]["dimensions"].update(**{"Bad Name": "o.x"}), "must match"),
        (lambda d: d["metrics"]["order_count"]["dimensions"].update(x="DELETE FROM orders"), "DELETE"),
        (lambda d: d["refusals"][0].update(why="x"), "unknown key"),
        (lambda d: d["refusals"][0].update(pattern="(unclosed"), "invalid regex"),
        (lambda d: d["refusals"].append({"topic": "t"}), "missing required"),
        (lambda d: d["metrics"].clear(), "non-empty"),
    ],
)
def test_loader_rejects_bad_catalogs_with_clear_errors(mutate, needle) -> None:
    raw = _good()
    mutate(raw)
    with pytest.raises(CatalogError) as exc:
        parse_catalog(raw, source="t.yaml")
    assert "t.yaml" in str(exc.value)
    assert needle in str(exc.value)


def test_invalid_yaml_is_a_catalog_error(tmp_path) -> None:
    p = tmp_path / "bad.yaml"
    p.write_text("version: [1\n")
    with pytest.raises(CatalogError, match="not valid YAML"):
        load_catalog(p)


@pytest.mark.parametrize(
    "frag",
    ["1; select 2", "x -- c", "x /* c */", "DROP TABLE t", "read_csv('f')", "attach 'x'", "set threads=1"],
)
def test_fragment_guard_rejects(frag) -> None:
    with pytest.raises(UnsafeSQLError):
        assert_fragment_safe(frag, "t")


def test_fragment_guard_ignores_keywords_inside_string_literals() -> None:
    assert_fragment_safe("o.order_status = 'drop; delete -- x'", "t")
