"""MAC addresses that answer at a device's address but are not its own, and the controlled MAC change.

An ARP answer or a scan hit at an address confirms an endpoint there, not the device documented at
it: after an IP is handed to another box, writing that box's MAC onto the device swapped the
identity for good. So neither the agent relay nor the scan changes a device's valid MAC. They
record what they saw (record_mac_conflict), once per device and MAC, and the user adopts it or
corrects the MAC by hand (set_device_mac), which keeps the device id and writes the history.

One MAC at several addresses (ipvlan containers sharing their host's MAC) is normal and never
recorded here; only a different valid MAC at a device's own address is.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.device import Device, DeviceHistory, DeviceMacObservation, DiscoveredHost

_MAC_FORMAT = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")

OPEN = "open"
DISMISSED = "dismissed"

# How long a foreign MAC must stay unheard before an unverified sighting of the documented MAC
# closes its conflict. Longer than any sensible scan interval, so two boxes that both keep
# answering do not open, close and announce the same conflict again with every scan.
CONFLICT_QUIET_PERIOD = timedelta(hours=24)


class MacChangeError(ValueError):
    """The MAC asked for cannot be set (not a unicast MAC address)."""


def normalise_mac(mac: str | None) -> str | None:
    """Lower case with colons, or None when ``mac`` is no MAC address."""
    if not mac:
        return None
    value = str(mac).strip().lower().replace("-", ":")
    return value if _MAC_FORMAT.match(value) else None


def is_usable_mac(mac: str | None) -> bool:
    """A unicast MAC that is not all zeros: what can stand for one network card."""
    value = normalise_mac(mac)
    if not value or value == "00:00:00:00:00:00":
        return False
    # The lowest bit of the first octet marks group addresses (multicast, broadcast)
    return int(value[:2], 16) & 1 == 0


def macs_differ(documented: str | None, observed: str | None) -> bool:
    """True when both are usable MACs and not the same one: a conflict, not a gap to fill."""
    return is_usable_mac(documented) and is_usable_mac(observed) and normalise_mac(documented) != normalise_mac(observed)


def collect_usable_macs_by_ip(entries: Iterable[dict]) -> dict[str, set[str]]:
    """Map each IP in a scan/ARP batch to all usable normalised MACs observed for it."""
    by_ip: dict[str, set[str]] = {}
    for entry in entries:
        ip = entry.get("ip") if isinstance(entry, dict) else getattr(entry, "ip", None)
        mac = entry.get("mac") if isinstance(entry, dict) else getattr(entry, "mac", None)
        if not ip or not is_usable_mac(mac):
            continue
        normalised = normalise_mac(mac)
        if normalised:
            by_ip.setdefault(str(ip).strip(), set()).add(normalised)
    return by_ip


async def clear_observations(db: AsyncSession, device_id: int | None) -> int:
    """Remove all MAC observations (open and dismissed) for ``device_id`` after its IP or MAC changed.

    ``DeviceHistory`` is left untouched so past conflicts remain auditable. Does NOT commit.
    """
    if device_id is None:
        return 0
    res = await db.execute(delete(DeviceMacObservation).where(DeviceMacObservation.device_id == device_id))
    return res.rowcount or 0


async def clear_open_observations(db: AsyncSession, device_id: int | None) -> int:
    """Remove open MAC conflicts for ``device_id`` after a clean matching L2 sighting.

    Dismissed observations in the same (IP, MAC) context stay intact. Does NOT commit.
    """
    if device_id is None:
        return 0
    res = await db.execute(
        delete(DeviceMacObservation).where(
            DeviceMacObservation.device_id == device_id,
            DeviceMacObservation.state == OPEN,
        )
    )
    return res.rowcount or 0


async def close_conflicts_on_clean_sighting(
    db: AsyncSession, device_id: int | None, *, verified: bool, now: datetime | None = None,
) -> tuple[int, bool]:
    """The documented MAC answered at the device's address: close what that proves; (closed, still open).

    ``verified`` means an ARP probe heard only the documented MAC (scanner/l2_duplicates): the other
    box is gone, every open conflict closes. An ARP table entry or a scan hit alone keeps one MAC
    per address, so it shows the documented box also while the other still answers; it closes only
    conflicts whose foreign MAC was not seen for CONFLICT_QUIET_PERIOD. Does NOT commit.
    """
    if device_id is None:
        return 0, False
    if verified:
        return await clear_open_observations(db, device_id), False
    rows = (await db.execute(
        select(DeviceMacObservation).where(
            DeviceMacObservation.device_id == device_id, DeviceMacObservation.state == OPEN,
        )
    )).scalars().all()
    if not rows:
        return 0, False
    cutoff = (now or datetime.now(UTC)) - CONFLICT_QUIET_PERIOD
    closed = 0
    for row in rows:
        if _went_quiet(row, cutoff):
            await db.delete(row)
            closed += 1
    return closed, closed < len(rows)


def _went_quiet(row: DeviceMacObservation, cutoff: datetime) -> bool:
    """Whether the foreign MAC of an observation was last heard before ``cutoff`` (or never)."""
    seen = row.last_seen or row.first_seen
    if seen is None:
        return True
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=UTC)
    return seen < cutoff


async def devices_with_open_conflicts(db: AsyncSession) -> set[int]:
    """Every device that has at least one open MAC conflict (one query, no id list)."""
    rows = await db.execute(
        select(DeviceMacObservation.device_id).where(DeviceMacObservation.state == OPEN).distinct()
    )
    return set(rows.scalars().all())


async def open_conflict_device_ids(db: AsyncSession, device_ids: Iterable[int]) -> set[int]:
    """Subset of ``device_ids`` that currently have at least one open MAC conflict."""
    ids = [i for i in device_ids if i is not None]
    if not ids:
        return set()
    rows = await db.execute(
        select(DeviceMacObservation.device_id)
        .where(
            DeviceMacObservation.device_id.in_(ids),
            DeviceMacObservation.state == OPEN,
        )
        .distinct()
    )
    return set(rows.scalars().all())


@dataclass
class ReportedPairs:
    """(device id, MAC) pairs handled in one pass.

    The sessions run without autoflush, so a second sighting in the same pass would not find the
    row added by the first and would insert it again.
    """

    pairs: set[tuple[int, str]] = field(default_factory=set)


async def record_mac_conflict(
    db: AsyncSession, device: Device, mac: str, source: str, reported: ReportedPairs | None = None,
) -> bool:
    """Note that ``mac`` answered at ``device``'s address; True when that is new and was reported.

    A known pair only moves ``last_seen``; a dismissed one stays quiet. Does NOT commit.
    """
    observed = normalise_mac(mac)
    # A group address (multicast, broadcast) is no card's MAC; the scan lets some through
    if not is_usable_mac(observed) or device.id is None:
        return False
    key = (device.id, observed)
    if reported is not None:
        if key in reported.pairs:
            return False
        reported.pairs.add(key)

    now = datetime.now(UTC)
    row = (await db.execute(
        select(DeviceMacObservation).where(
            DeviceMacObservation.device_id == device.id, DeviceMacObservation.observed_mac == observed,
        )
    )).scalar_one_or_none()
    if row is not None:
        if row.state == OPEN:
            row.last_seen = now
        return False

    # The relay and a scan run in sessions of their own: the other one may have added the same
    # pair since the lookup. A savepoint keeps that duplicate from taking the whole pass down.
    await db.flush()
    try:
        async with db.begin_nested():
            db.add(DeviceMacObservation(
                device_id=device.id, observed_mac=observed, source=source, first_seen=now, last_seen=now, state=OPEN,
            ))
    except IntegrityError:
        return False
    db.add(DeviceHistory(
        device_id=device.id,
        status="mac_conflict",
        read=False,
        message=f"Another MAC answers at {device.ip}: {observed} (device has {device.mac})"[:255],
    ))
    # Two boxes on one address break whatever runs there: tell the notification targets too, once
    # the conflict is saved (a rolled back pass reports nothing)
    from app.services.webhook_service import trigger_webhooks_after_commit
    trigger_webhooks_after_commit(db, "device.mac_conflict", {
        "device_id": device.id,
        "ip": device.ip,
        "display_name": device.display_name,
        "hostname": device.hostname,
        "mac": device.mac,
        "observed_mac": observed,
        "source": source,
    })
    return True


async def _shared_targets(db: AsyncSession, device: Device, old: str, new: str) -> list[Device]:
    """Other devices with the same old MAC that saw the same new one (an ipvlan host's containers)."""
    rows = await db.execute(
        select(Device)
        .join(DeviceMacObservation, DeviceMacObservation.device_id == Device.id)
        .where(
            Device.id != device.id,
            func.lower(Device.mac) == old,
            DeviceMacObservation.observed_mac == new,
            DeviceMacObservation.state == OPEN,
        )
        .order_by(Device.id)
    )
    return list(rows.scalars().all())


async def _apply_mac(db: AsyncSession, device: Device, new: str, origin: str) -> bool:
    """Set ``new`` on the device (and its discovered host); True when the MAC changed. Does NOT commit.

    Only an actual MAC change clears all observations (open and dismissed) for ``device``; a no-op
    leaves existing observations untouched.
    """
    previous = device.mac
    changed = normalise_mac(previous) != new
    if changed:
        disc = (await db.execute(select(DiscoveredHost).where(DiscoveredHost.ip == device.ip))).scalar_one_or_none()
        if disc is not None and (not is_usable_mac(disc.mac) or normalise_mac(disc.mac) == normalise_mac(previous)):
            disc.mac = new
        device.mac = new
        db.add(DeviceHistory(
            device_id=device.id,
            status="mac_changed",
            read=False,
            message=f"MAC changed from {previous or 'none'} to {new} ({origin})"[:255],
        ))
        await clear_observations(db, device.id)
    return changed


async def set_device_mac(
    db: AsyncSession, device: Device, mac: str, *, adopted: bool, apply_to_shared: bool = False,
) -> list[Device]:
    """Give ``device`` the MAC ``mac``, by hand or by adopting an observation; returns the devices changed.

    The device keeps its id and gets a ``mac_changed`` history entry. With ``apply_to_shared`` the
    devices that share the old MAC and saw the same new one get it too. Does NOT commit.
    """
    new = normalise_mac(mac)
    if not is_usable_mac(new):
        raise MacChangeError("Not a usable MAC address (six hex pairs, unicast, not all zeros).")
    old = normalise_mac(device.mac)
    origin = "adopted" if adopted else "manual"

    targets = [device]
    if apply_to_shared and old and old != new:
        targets += await _shared_targets(db, device, old, new)

    changed = []
    for target in targets:
        if await _apply_mac(db, target, new, origin):
            changed.append(target)
    return changed


async def adopt_confirmed_targets(
    db: AsyncSession, mac: str, targets: list[tuple[int, str, str | None]],
) -> tuple[list[Device], list[int]]:
    """Adopt ``mac`` only for explicitly confirmed ``(id, ip, documented_mac)`` targets.

    Each target is updated via a single conditional SQL UPDATE checking id, IP, documented MAC
    and the existence of an open observation for ``mac`` atomically at write time. Concurrent
    context changes therefore cause rowcount == 0 (skipped) instead of a silent overwrite, even
    under SQLite's deferred transaction defaults. Technical/DB errors propagate so the caller
    rolls back the whole transaction. Does NOT commit.
    """
    new = normalise_mac(mac)
    if not is_usable_mac(new):
        raise MacChangeError("Not a usable MAC address (six hex pairs, unicast, not all zeros).")

    changed: list[Device] = []
    skipped: list[int] = []
    for target_id, expected_ip, expected_doc_mac in targets:
        dev = await _adopt_for_target(db, new, target_id, expected_ip.strip(), normalise_mac(expected_doc_mac))
        if dev is None:
            skipped.append(target_id)
        else:
            changed.append(dev)
    return changed, skipped


async def _adopt_for_target(
    db: AsyncSession, new: str, target_id: int, clean_ip: str, expected_mac: str | None,
) -> Device | None:
    """Adopt ``new`` for one confirmed target; the reloaded device, or None when skipped."""
    if expected_mac == new:
        return None
    if not await _conditional_mac_update(db, new, target_id, clean_ip, expected_mac):
        return None
    disc = (await db.execute(select(DiscoveredHost).where(DiscoveredHost.ip == clean_ip))).scalar_one_or_none()
    if disc is not None and (not is_usable_mac(disc.mac) or normalise_mac(disc.mac) == expected_mac):
        disc.mac = new
    db.add(DeviceHistory(
        device_id=target_id,
        status="mac_changed",
        read=False,
        message=f"MAC changed from {expected_mac or 'none'} to {new} (adopted)"[:255],
    ))
    await clear_observations(db, target_id)
    return (await db.execute(
        select(Device).where(Device.id == target_id).execution_options(populate_existing=True)
    )).scalar_one()


async def _conditional_mac_update(
    db: AsyncSession, new: str, target_id: int, clean_ip: str, expected_mac: str | None,
) -> bool:
    """Set the MAC only while id, IP, documented MAC and the open observation still match; True when it did."""
    mac_match = func.lower(Device.mac) == expected_mac if expected_mac is not None else Device.mac.is_(None)
    open_obs_exists = exists(
        select(DeviceMacObservation.id).where(
            DeviceMacObservation.device_id == Device.id,
            DeviceMacObservation.observed_mac == new,
            DeviceMacObservation.state == OPEN,
        )
    )
    res = await db.execute(
        update(Device)
        .where(
            Device.id == target_id,
            Device.ip == clean_ip,
            mac_match,
            open_obs_exists,
        )
        .values(mac=new)
    )
    return (res.rowcount or 0) > 0


async def has_open_observation(db: AsyncSession, device: Device, mac: str) -> bool:
    """Whether ``mac`` was seen at the device and is still waiting for a decision."""
    observed = normalise_mac(mac)
    if observed is None:
        return False
    row = (await db.execute(
        select(DeviceMacObservation.id).where(
            DeviceMacObservation.device_id == device.id,
            DeviceMacObservation.observed_mac == observed,
            DeviceMacObservation.state == OPEN,
        )
    )).first()
    return row is not None


async def dismiss_observation(db: AsyncSession, device: Device, mac: str) -> bool:
    """Keep the device's MAC and never report ``mac`` at it again; False when there is no such observation."""
    observed = normalise_mac(mac)
    row = (await db.execute(
        select(DeviceMacObservation).where(
            DeviceMacObservation.device_id == device.id, DeviceMacObservation.observed_mac == observed,
        )
    )).scalar_one_or_none()
    if row is None:
        return False
    row.state = DISMISSED
    return True


async def open_conflict_groups(db: AsyncSession) -> list[dict]:
    """Open observations grouped by (documented MAC, observed MAC), so one parent MAC change is one entry."""
    rows = (await db.execute(
        select(DeviceMacObservation, Device)
        .join(Device, Device.id == DeviceMacObservation.device_id)
        .where(DeviceMacObservation.state == OPEN)
        .order_by(DeviceMacObservation.first_seen, Device.id)
    )).all()
    groups: dict[tuple[str | None, str], dict] = {}
    for obs, dev in rows:
        key = (normalise_mac(dev.mac), obs.observed_mac)
        group = groups.setdefault(key, {
            "documented_mac": key[0],
            "observed_mac": key[1],
            "first_seen": obs.first_seen,
            "last_seen": obs.last_seen,
            "devices": [],
        })
        group["last_seen"] = max(group["last_seen"], obs.last_seen)
        group["devices"].append({
            "id": dev.id, "ip": dev.ip, "name": dev.display_name or dev.hostname or dev.ip, "source": obs.source,
        })
    return list(groups.values())
