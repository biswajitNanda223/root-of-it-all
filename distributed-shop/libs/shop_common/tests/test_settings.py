from shop_inventory.settings import InventorySettings
from shop_orders.settings import OrdersSettings


def test_service_database_url_can_be_set_by_field_name_and_by_env_alias(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # regression: without populate_by_name the argument was silently ignored and tests shared ./.data/*.db
    assert (
        OrdersSettings(database_url="sqlite+aiosqlite:///x.db").database_url
        == "sqlite+aiosqlite:///x.db"
    )
    monkeypatch.setenv("INVENTORY_DATABASE_URL", "sqlite+aiosqlite:///from-env.db")
    assert InventorySettings().database_url == "sqlite+aiosqlite:///from-env.db"


def test_each_service_has_its_own_default_database() -> None:
    urls = {OrdersSettings().database_url, InventorySettings().database_url}
    assert len(urls) == 2
