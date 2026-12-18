"""The parts of the checklist that need a real browser: the setup wizard and GravityUI opening."""

from __future__ import annotations

import os
import re
from pathlib import Path

from .report import Recorder


def available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return True


def _tick_only(page, subnet: str) -> list[str]:
    """Tick the wizard's network row for ``subnet`` and untick the others; returns the rows' first lines."""
    rows = page.locator("label").filter(has=page.get_by_role("checkbox"))
    labels = []
    for i in range(rows.count()):
        row = rows.nth(i)
        text = row.inner_text()
        labels.append(text.split("\n")[0])
        box = row.get_by_role("checkbox")
        if box.is_checked() != (subnet in text):
            box.click()
    return labels


def _click_through(rec: Recorder, page, names: tuple[str, ...]) -> None:
    """Open each page by its sidebar link; a missing link is left to check by hand."""
    for name in names:
        link = page.get_by_role("link", name=re.compile(rf"^{name}", re.I)).first
        if link.count() == 0:
            rec.manual(f"no sidebar link '{name}' found; open it by hand")
            continue
        link.click()
        page.wait_for_load_state("networkidle")


def setup_wizard(rec: Recorder, base_url: str, subnet: str, password: str, expect_ips: list[str],
                 shots: Path) -> list[str]:
    """Walk the first-run wizard like a user: networks, first scan, password, dashboard.

    Returns the page errors seen on the way (an empty list is what a release needs).
    """
    from playwright.sync_api import expect, sync_playwright

    shots.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("RC_CHROMIUM") or None)
        page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        try:
            page.goto(base_url + "/", wait_until="networkidle")
            rec.check("/" in page.url and "frontend-vue" in page.url, f"start address opens GravityUI ({page.url})")
            page.get_by_role("button", name="Next").click()

            # Networks: only the lab network, which the wizard must have detected by itself
            main_button = page.get_by_role("button", name=re.compile(r"^(Start Scan|Skip scan)$"))
            expect(main_button).to_be_enabled(timeout=30_000)
            # Docker may also offer the "ui" network (the order of eth0/eth1 varies): tick the lab only
            labels = _tick_only(page, subnet)
            rec.check(subnet in labels, f"wizard detects the lab network {subnet}", f"offered: {labels}")
            if subnet not in labels:
                page.locator("#setup-extra-network").fill(subnet)
                page.get_by_role("button", name="Add network").click()
            page.screenshot(path=str(shots / "wizard-networks.png"))
            page.get_by_role("button", name="Start Scan").click()

            # First scan: "Next" appears once it completed
            expect(page.get_by_role("button", name="Next")).to_be_visible(timeout=240_000)
            found = page.locator("dd").nth(1).inner_text().strip()
            page.screenshot(path=str(shots / "wizard-scan.png"))
            rec.check(int(found or 0) >= len(expect_ips), f"first scan finds {found} devices (lab has {len(expect_ips)})")
            page.get_by_role("button", name="Next").click()

            # Password and finish
            page.get_by_label("Administrator password").fill(password)
            page.get_by_label("Confirm password").fill(password)
            page.get_by_role("button", name="Finish").click()
            expect(page.get_by_role("button", name="Sign out")).to_be_visible(timeout=60_000)
            rec.ok("wizard ends signed in on the dashboard")

            # GravityUI shows the adopted devices
            page.wait_for_load_state("networkidle")
            body = page.locator("body").inner_text()
            shown = [ip for ip in expect_ips if ip in body]
            page.screenshot(path=str(shots / "dashboard.png"), full_page=True)
            rec.check(len(shown) == len(expect_ips) or "glrc-dev-web" in body,
                      f"overview lists the scanned devices ({len(shown)}/{len(expect_ips)} addresses visible)")

            _click_through(rec, page, ("Health", "Topology", "Agents", "Settings"))
            page.screenshot(path=str(shots / "settings.png"))
            rec.check(not errors, "no script errors while clicking through Health, Topology, Agents, Settings",
                      "; ".join(errors[:3]))
        finally:
            browser.close()
    return errors


def open_ui(rec: Recorder, base_url: str, password: str, shots: Path, name: str) -> None:
    """Sign in to an instance and check that the overview renders without script errors."""
    from playwright.sync_api import expect, sync_playwright

    shots.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("RC_CHROMIUM") or None)
        page = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        try:
            page.goto(base_url + "/", wait_until="networkidle")
            page.get_by_label("Admin password").fill(password)
            page.get_by_role("button", name="Sign in").click()
            expect(page.get_by_role("button", name="Sign out")).to_be_visible(timeout=30_000)
            page.wait_for_load_state("networkidle")
            page.screenshot(path=str(shots / f"{name}.png"), full_page=True)
            rec.check(not errors, f"GravityUI of '{name}' signs in and renders without script errors", "; ".join(errors[:3]))
        finally:
            browser.close()
