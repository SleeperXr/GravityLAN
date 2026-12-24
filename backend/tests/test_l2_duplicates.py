"""arping finds every box that answers at a monitored address (scanner/l2_duplicates)."""

from unittest.mock import AsyncMock

import pytest

from app.scanner import l2_duplicates as l2

OUTPUT_TWO = """ARPING 192.168.100.3 from 192.168.100.10 eth0
Unicast reply from 192.168.100.3 [52:54:00:D5:09:CC]  0.707ms
Unicast reply from 192.168.100.3 [BC:24:11:1A:9B:51]  0.740ms
Unicast reply from 192.168.100.9 [02:00:00:00:00:09]  0.740ms
Unicast reply from 192.168.100.3 [FF:FF:FF:FF:FF:FF]  0.740ms
Sent 1 probes (1 broadcast(s))
Received 2 response(s)
"""

FEDO = "52:54:00:d5:09:cc"
FEDIR = "bc:24:11:1a:9b:51"


def test_parse_arping_replies_keeps_every_unicast_mac_of_the_address():
    assert l2.parse_arping_replies(OUTPUT_TWO, "192.168.100.3") == {FEDO, FEDIR}
    assert l2.parse_arping_replies("Sent 2 probes\nReceived 0 response(s)\n", "192.168.100.3") == set()


@pytest.fixture
def arping(monkeypatch):
    monkeypatch.setattr(l2, "arping_path", lambda: "/usr/bin/arping")
    monkeypatch.setattr(l2, "_documented_macs", AsyncMock(return_value={"192.168.100.3": FEDO}))

    def answers(result):
        probe = AsyncMock(return_value=result)
        monkeypatch.setattr(l2, "probe_answering_macs", probe)
        return probe

    return answers


@pytest.mark.asyncio
async def test_second_box_at_a_monitored_address_is_added_as_its_own_entry(arping):
    probe = arping({"192.168.100.3": {FEDO, FEDIR}})
    hosts = [{"ip": "192.168.100.3", "mac": FEDO, "hostname": "fedo"}, {"ip": "192.168.100.20", "mac": None}]

    assert await l2.add_duplicate_answers(hosts) == 1
    probe.assert_awaited_once_with(["192.168.100.3"], None)
    assert hosts[-1]["ip"] == "192.168.100.3" and hosts[-1]["mac"] == FEDIR and hosts[-1]["l2_duplicate"]
    assert not hosts[0].get("l2_verified")


@pytest.mark.asyncio
async def test_only_the_documented_mac_answering_marks_the_entry_verified(arping):
    arping({"192.168.100.3": {FEDO}})
    hosts = [{"ip": "192.168.100.3", "mac": FEDO}]

    assert await l2.add_duplicate_answers(hosts) == 0
    assert hosts == [{"ip": "192.168.100.3", "mac": FEDO, "l2_verified": True}]


@pytest.mark.asyncio
async def test_no_reply_or_documented_mac_missing_from_the_arp_table(arping):
    arping({"192.168.100.3": set()})
    hosts = [{"ip": "192.168.100.3", "mac": FEDO}]
    assert await l2.add_duplicate_answers(hosts) == 0
    assert hosts == [{"ip": "192.168.100.3", "mac": FEDO}]

    # The ARP table kept the new box; arping hears both: the documented one is added
    arping({"192.168.100.3": {FEDO, FEDIR}})
    hosts = [{"ip": "192.168.100.3", "mac": FEDIR}]
    assert await l2.add_duplicate_answers(hosts) == 1
    assert hosts[-1]["mac"] == FEDO


@pytest.mark.asyncio
async def test_without_arping_or_on_errors_the_scan_is_unchanged(monkeypatch):
    hosts = [{"ip": "192.168.100.3", "mac": FEDO}]
    monkeypatch.setattr(l2, "arping_path", lambda: None)
    assert await l2.add_duplicate_answers(hosts) == 0

    monkeypatch.setattr(l2, "arping_path", lambda: "/usr/bin/arping")
    monkeypatch.setattr(l2, "_documented_macs", AsyncMock(side_effect=RuntimeError("db gone")))
    assert await l2.add_duplicate_answers(hosts) == 0
    assert hosts == [{"ip": "192.168.100.3", "mac": FEDO}]


@pytest.mark.asyncio
async def test_arping_keeps_broadcasting_and_stops_asking_after_cancel(monkeypatch):
    calls = []

    async def fake_exec(*args, **kwargs):
        calls.append(args)
        raise OSError("not here")

    monkeypatch.setattr(l2, "arping_path", lambda: "/usr/bin/arping")
    monkeypatch.setattr(l2.asyncio, "create_subprocess_exec", fake_exec)
    await l2.probe_answering_macs(["192.168.100.3"])
    assert "-b" in calls[0]

    stop = l2.asyncio.Event()
    stop.set()
    calls.clear()
    assert await l2.probe_answering_macs(["192.168.100.3", "192.168.100.4"], stop) == {}
    assert calls == []


THIRD = "02:00:00:00:00:09"


@pytest.mark.asyncio
@pytest.mark.parametrize("answers, kept", [({THIRD}, None), ({FEDO, THIRD}, FEDO)])
async def test_an_answer_of_another_box_does_not_confirm_the_arp_table(arping, answers, kept):
    arping({"192.168.100.3": answers})
    hosts = [{"ip": "192.168.100.3", "mac": FEDIR}]
    assert await l2.add_duplicate_answers(hosts) == 1
    assert [(h["mac"], bool(h.get("l2_duplicate"))) for h in hosts] == [(kept, False), (THIRD, True)]


@pytest.mark.asyncio
async def test_only_a_missing_right_makes_arping_unusable(monkeypatch):
    """What concerns one address (no route, a timeout, no process left) says nothing about arping itself."""
    class Proc:
        def __init__(self, code, error):
            self.returncode, self.error = code, error

        async def communicate(self):
            return b"", self.error

    async def ask(*outcomes):
        """One round; every outcome is (exit code, error text) or the exception at the start."""
        monkeypatch.setattr(l2.asyncio, "create_subprocess_exec", AsyncMock(
            side_effect=[o if isinstance(o, Exception) else Proc(*o) for o in outcomes]))
        await l2.probe_answering_macs([f"192.168.100.{n}" for n in range(1, len(outcomes) + 1)])
        return l2.arping_usable()

    monkeypatch.setattr(l2, "_arping_runs", True)
    monkeypatch.setattr(l2, "arping_path", lambda: "/usr/bin/arping")
    not_permitted = (2, b"arping: socket: Operation not permitted\n")
    no_route = (2, b"arping: connect: Network is unreachable\n")
    silent = (1, b"")

    assert await ask(no_route)
    assert await ask(OSError("Too many open files"), no_route)
    assert await ask(silent, not_permitted)
    assert await ask(not_permitted, silent)
    assert not await ask(not_permitted, no_route)
    assert not await ask(no_route)  # nothing new learned
    assert await ask(silent)
    assert not await ask(PermissionError("Operation not permitted"))
    monkeypatch.setattr(l2, "_arping_runs", True)
    monkeypatch.setattr(l2, "arping_path", lambda: None)
    assert not l2.arping_usable()
