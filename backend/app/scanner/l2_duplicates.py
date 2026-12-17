"""Every MAC that answers at a monitored device's address, not just the one the ARP table keeps.

nmap and the kernel's neighbour table hold one MAC per address. When two boxes answer at the
same address at the same time (a VM migrated 1:1 to new hardware while the old one still runs),
a scan sees whichever answered first or is still cached, usually the documented one, and the
conflict stays invisible. ``arping`` sends ARP requests itself and prints every reply, so it
shows both boxes.

``add_duplicate_answers`` asks that for the addresses of monitored devices a scan found on a
directly connected network (those with a MAC), and adds a host entry for every further MAC.
The sync then records the conflict as for any foreign MAC (mac_observations). An address
where arping heard only the documented MAC is marked ``l2_verified``: that sighting may close
an open conflict at once, where an ARP table entry alone may not.

Without arping (or without CAP_NET_RAW for it) nothing changes and nothing is logged above
DEBUG; routed networks have no MAC in the scan and are not asked.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil

from sqlalchemy import select

from app.database import async_session
from app.models.device import Device
from app.scanner.vendor import get_vendor
from app.services.mac_observations import is_usable_mac, normalise_mac

logger = logging.getLogger(__name__)

# Four requests at most, two seconds at most: two boxes answer the first request each and end it early
ARPING_COUNT = 4
ARPING_DEADLINE_S = 2
ARPING_CONCURRENCY = 32
# More than this many addresses in one pass are left to the ARP table
MAX_PROBED_ADDRESSES = 512

_REPLY = re.compile(r"reply from (\d{1,3}(?:\.\d{1,3}){3}) \[([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})\]")


def arping_path() -> str | None:
    return shutil.which("arping")


def parse_arping_replies(output: str, ip: str) -> set[str]:
    """The usable MACs that answered for ``ip`` in arping's output."""
    macs: set[str] = set()
    for match in _REPLY.finditer(output):
        if match.group(1) != ip:
            continue
        mac = normalise_mac(match.group(2))
        if mac and is_usable_mac(mac):
            macs.add(mac)
    return macs


async def _arping(binary: str, ip: str) -> set[str] | None:
    """MACs that answered for ``ip``; None when arping could not run (no reply is an empty set)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            # -b: every request broadcast; after the first reply arping would otherwise ask only that box
            binary, "-b", "-c", str(ARPING_COUNT), "-w", str(ARPING_DEADLINE_S), ip,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except OSError as e:
        logger.debug("arping %s could not start: %s", ip, e)
        return None
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=ARPING_DEADLINE_S + 3)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return None
    # Exit 1 is "no reply"; 2 is an error such as a missing capability or no route
    if proc.returncode not in (0, 1):
        logger.debug("arping %s failed (%s): %s", ip, proc.returncode, stderr.decode(errors="ignore").strip()[:200])
        return None
    return parse_arping_replies(stdout.decode(errors="ignore"), ip)


async def probe_answering_macs(ips: list[str], cancel_event: asyncio.Event | None = None) -> dict[str, set[str]]:
    """Every MAC that answers ARP for each of ``ips``; addresses arping could not ask are left out.

    After ``cancel_event`` is set no further address is asked; those already running end within
    their deadline, and what they heard is kept.
    """
    binary = arping_path()
    if not binary or not ips:
        return {}
    sem = asyncio.Semaphore(ARPING_CONCURRENCY)

    async def one(ip: str) -> tuple[str, set[str] | None]:
        async with sem:
            if cancel_event is not None and cancel_event.is_set():
                return ip, None
            return ip, await _arping(binary, ip)

    results = await asyncio.gather(*(one(ip) for ip in ips))
    return {ip: macs for ip, macs in results if macs is not None}


async def _documented_macs(ips: set[str]) -> dict[str, str]:
    """address -> documented MAC of the monitored devices at ``ips`` that have a usable MAC."""
    async with async_session() as db:
        rows = (await db.execute(select(Device.ip, Device.mac).where(Device.ip.in_(ips)))).all()
    return {ip: normalise_mac(mac) for ip, mac in rows if is_usable_mac(mac)}


async def add_duplicate_answers(hosts: list[dict], cancel_event: asyncio.Event | None = None) -> int:
    """Add a host entry for every further MAC at a monitored device's address; returns how many.

    Changes ``hosts`` in place: the entry of an address where only the documented MAC answered
    gets ``l2_verified``; added entries carry ``l2_duplicate``, so the sync only records a
    conflict with them and never matches a record by their MAC. Never raises: a failed probe
    leaves the scan as it was.
    """
    try:
        return await _add_duplicate_answers(hosts, cancel_event)
    except Exception as e:  # the scan itself must not fail over this extra look
        logger.warning("Scan: the ARP check for duplicate addresses failed: %s", e)
        return 0


def _mark_verified(entries: list[dict], documented_mac: str) -> None:
    """Only the documented MAC answered: its entries are verified at layer 2."""
    for h in entries:
        if normalise_mac(h.get("mac")) == documented_mac:
            h["l2_verified"] = True


async def _append_foreign_macs(hosts: list[dict], ip: str, macs: set[str], entries: list[dict]) -> int:
    """Add an l2_duplicate entry for each MAC that answered at ``ip`` and the scan did not list; returns how many."""
    known = {normalise_mac(h.get("mac")) for h in entries if is_usable_mac(h.get("mac"))}
    new_macs = sorted(macs - known)
    for mac in new_macs:
        vendor = await asyncio.to_thread(get_vendor, mac)
        hosts.append({"ip": ip, "mac": mac, "hostname": None, "vendor": vendor, "l2_duplicate": True})
    return len(new_macs)


async def _record_answer(hosts: list[dict], ip: str, macs: set, documented_mac: str) -> int:
    """Mark the host verified when only its documented MAC answered, else append the foreign ones."""
    entries = [h for h in hosts if h.get("ip") == ip]
    if macs == {documented_mac}:
        _mark_verified(entries, documented_mac)
        return 0
    return await _append_foreign_macs(hosts, ip, macs, entries)


async def _documented_for(hosts: list[dict]) -> dict[str, str]:
    """Documented MACs of the monitored addresses among the hosts that came with a usable MAC."""
    with_mac = {h["ip"] for h in hosts if h.get("ip") and is_usable_mac(h.get("mac"))}
    return await _documented_macs(with_mac) if with_mac else {}


async def _add_duplicate_answers(hosts: list[dict], cancel_event: asyncio.Event | None) -> int:
    if not arping_path():
        return 0
    documented = await _documented_for(hosts)
    if not documented:
        return 0
    answers = await probe_answering_macs(sorted(documented)[:MAX_PROBED_ADDRESSES], cancel_event)

    added = 0
    for ip, macs in answers.items():
        # a quiet address proves nothing either way
        if macs:
            added += await _record_answer(hosts, ip, macs, documented[ip])
    if added:
        logger.info("Scan: arping heard %d further MAC(s) at monitored addresses", added)
    return added
