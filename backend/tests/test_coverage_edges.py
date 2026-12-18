"""Edge paths of a few small modules that the feature tests do not reach.

Interface routes (unknown device or interface, list, add, merge arguments), router-import
helpers (bad stored options and secrets, invalid CIDRs), presence helpers, API token scopes
and the cache containers.
"""

from unittest.mock import patch

import pytest

from app.models.device import Device, DeviceInterface
from app.models.network import Subnet
from app.models.router_import import RouterImportSource
from app.scanner import presence
from app.schemas.api_token import ApiTokenResponse
from app.services.cache_service import DashboardCache, DiscoveryCache, TopologyCache, dashboard_cache
from app.services.router_import import service as router_service
from app.services.router_import.base import RouterNetwork

GW_MAC = "aa:bb:cc:00:00:01"


@pytest.fixture(autouse=True)
def _no_routes_no_cache():
    dashboard_cache.invalidate_all()
    with (
        patch("app.scanner.sync.detect_default_gateways", return_value=[]),
        patch("app.services.interface_service.detect_default_gateways", return_value=[]),
    ):
        yield
    dashboard_cache.invalidate_all()


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


# --- interface routes -------------------------------------------------------


@pytest.mark.asyncio
async def test_interface_routes_answer_404_for_an_unknown_device_or_interface(client, db, admin_token):
    router = Device(ip="192.168.100.1", mac=GW_MAC, display_name="Router", is_online=True)
    db.add(router)
    await db.commit()

    res = await client.get("/api/devices/9999/interfaces", headers=_auth(admin_token))
    assert res.status_code == 404
    assert res.json()["detail"] == "Device not found"

    res = await client.patch(f"/api/devices/{router.id}/interfaces/9999", json={"label": "x"}, headers=_auth(admin_token))
    assert res.status_code == 404
    assert res.json()["detail"] == "Interface not found"


@pytest.mark.asyncio
async def test_interface_of_another_device_counts_as_not_found(client, db, admin_token):
    router = Device(ip="192.168.100.1", mac=GW_MAC, display_name="Router", is_online=True)
    other = Device(ip="192.168.100.2", mac="aa:bb:cc:00:00:02", display_name="Other", is_online=True)
    db.add_all([router, other])
    await db.commit()
    iface = DeviceInterface(device_id=other.id, ip="192.168.110.2")
    db.add(iface)
    await db.commit()

    res = await client.delete(f"/api/devices/{router.id}/interfaces/{iface.id}", headers=_auth(admin_token))
    assert res.status_code == 404


@pytest.mark.asyncio
async def test_add_and_list_interfaces(client, db, admin_token):
    db.add(Subnet(cidr="192.168.110.0/24", name="IoT", vlan_id=110))
    router = Device(ip="192.168.100.1", mac=GW_MAC, display_name="Router", is_online=True)
    db.add(router)
    await db.commit()

    res = await client.post(
        f"/api/devices/{router.id}/interfaces", json={"ip": "192.168.110.1", "label": "IoT"}, headers=_auth(admin_token)
    )
    assert res.status_code == 201, res.text
    assert res.json()["ip"] == "192.168.110.1"

    res = await client.get(f"/api/devices/{router.id}/interfaces", headers=_auth(admin_token))
    assert res.status_code == 200
    assert [(i["ip"], i["label"]) for i in res.json()] == [("192.168.110.1", "IoT")]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"source_device_id": 2, "ip": "192.168.110.1"}])
async def test_merge_needs_exactly_one_source(client, db, admin_token, body):
    router = Device(ip="192.168.100.1", mac=GW_MAC, display_name="Router", is_online=True)
    db.add(router)
    await db.commit()

    res = await client.post(f"/api/devices/{router.id}/interfaces/merge", json=body, headers=_auth(admin_token))
    assert res.status_code == 400
    assert "exactly one" in res.json()["detail"]


# --- router import helpers --------------------------------------------------


@pytest.mark.parametrize("stored", ["not json", "[1, 2]", None])
def test_router_options_fall_back_to_empty(stored):
    row = RouterImportSource(provider="snmp", host="192.168.1.1", options=stored)
    assert router_service._options(row) == {}


def test_router_secrets_that_cannot_be_decrypted_count_as_none(caplog):
    row = RouterImportSource(provider="unifi", host="192.168.1.1", encrypted_secrets="garbage")
    with caplog.at_level("WARNING"):
        assert router_service._secrets(row) == {}
    assert "cannot be decrypted" in caplog.text


@pytest.mark.parametrize("row", [None, RouterImportSource(provider="snmp", host="192.168.1.1", encrypted_secrets=None)])
def test_router_without_stored_secrets_has_none(row):
    assert router_service._secrets(row) == {}


def test_router_secrets_that_are_not_a_mapping_count_as_none():
    row = RouterImportSource(provider="unifi", host="192.168.1.1", encrypted_secrets="x")
    with patch.object(router_service.secret_vault.vault, "decrypt", return_value="[1]"):
        assert router_service._secrets(row) == {}


@pytest.mark.asyncio
async def test_compare_skips_invalid_cidrs_on_either_side(db):
    db.add_all([Subnet(cidr="not-a-cidr", name="broken"), Subnet(cidr="192.168.10.0/24", name="LAN")])
    await db.commit()

    by_cidr = await router_service._subnets_by_cidr(db)
    assert list(by_cidr) == ["192.168.10.0/24"]

    result = await router_service._compare(
        db, [RouterNetwork(cidr="garbage"), RouterNetwork(cidr="192.168.10.0/24", gateway_ip="192.168.10.1")]
    )
    assert [item.cidr for item in result] == ["192.168.10.0/24"]


# --- presence helpers -------------------------------------------------------


def test_parse_networks_drops_what_is_not_a_network():
    nets = presence._parse_networks(["192.168.1.0/24", "garbage", None])
    assert [str(n) for n in nets] == ["192.168.1.0/24"]


def test_in_networks_is_false_for_an_invalid_address():
    nets = presence._parse_networks(["192.168.1.0/24"])
    assert presence._in_networks("192.168.1.5", nets) is True
    assert presence._in_networks("not-an-ip", nets) is False


@pytest.mark.asyncio
async def test_tcp_fallback_without_addresses_probes_nothing():
    with patch.object(presence, "scan_ports") as scan:
        assert await presence.tcp_fallback_alive([]) == set()
    scan.assert_not_called()


@pytest.mark.asyncio
async def test_interface_presence_without_valid_subnets_changes_nothing(db):
    router = Device(ip="192.168.100.1", mac=GW_MAC, display_name="Router", is_online=True)
    db.add(router)
    await db.commit()
    iface = DeviceInterface(device_id=router.id, ip="192.168.110.1", is_online=True, missed_scans=0)
    db.add(iface)
    await db.commit()

    await presence.update_interface_presence(db, ["garbage"], set(), offline_threshold=1)
    assert (iface.is_online, iface.missed_scans) == (True, 0)


@pytest.mark.asyncio
async def test_offline_alerts_off_writes_no_history(db):
    device = Device(ip="192.168.100.9", mac="aa:bb:cc:00:00:09", display_name="TV", is_online=False, alert_offline=False)
    db.add(device)
    await db.commit()
    with patch("app.services.webhook_service.trigger_webhooks_after_commit") as hook:
        await presence.mark_device_offline(device, db)
    assert len(db.new) == 0
    hook.assert_not_called()


# --- API token scopes -------------------------------------------------------


def test_api_token_scopes_are_read_from_a_comma_list():
    token = ApiTokenResponse.model_validate(
        {"id": 1, "name": "ci", "prefix": "glt_ab", "is_active": True, "created_at": "2026-12-18T00:00:00Z", "last_used_at": None,
         "scopes": "devices:read, ,network:read"}
    )
    assert token.scopes == ["devices:read", "network:read"]


# --- caches -----------------------------------------------------------------


def test_topology_cache_position_update_and_item_access():
    cache = TopologyCache()
    cache.set_data([{"id": 1, "topology_x": 0, "topology_y": 0}], [], [])
    cache[1] = {"id": 1, "topology_x": 0, "topology_y": 0}
    cache.update_device_position(1, 40, 80)
    cache.update_device_position(2, 1, 1)  # unknown device: ignored
    assert (cache[1]["topology_x"], cache[1]["topology_y"]) == (40, 80)
    assert len(cache) == 1


def test_dashboard_and_discovery_cache_item_access():
    dash = DashboardCache()
    dash["summary"] = {"online": 3}
    assert dash["summary"] == {"online": 3}
    assert len(dash) == 1

    disc = DiscoveryCache()
    disc["ignored-key"] = {"ip": "192.168.1.5"}
    assert disc[0] == {"ip": "192.168.1.5"}
    assert len(disc) == 1
