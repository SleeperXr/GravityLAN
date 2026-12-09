"""rc-test: run the release checklist against an image.  python -m rctest --image IMAGE [--old-image IMAGE]

Normally started through run.ps1 / run.sh, which run this in the runner container.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

from . import browser, checklist, release
from .changelog import release_section
from .context import Context
from .lab import Lab
from .report import FAIL, MANUAL, PASS, SKIP, Item, Recorder, Step, render, summary

# Asked in every release; a release module adds its own (MANUAL)
ALWAYS_BY_HAND = [
    "Your real LAN: a scan of your own networks finds devices with MAC and vendor (L2), routed VLANs and the L2 probe agent work",
    "The Docker variant you run (macvlan, multi-VLAN, Unraid template) starts and scans",
    "Agents on real hosts over night: reports, metrics and package updates (the minimum time on :next)",
    "GravityUI looks right: themes, phone width, and the pages this release touched",
    "Behind your reverse proxy with HTTPS: sign-in, SSH terminal and live log (WebSockets)",
]


NOT_CHECKED = "not checked yet"


def image_file(lab: Lab, image: str, path: str) -> str:
    return lab._run(["docker", "run", "--rm", "--entrypoint", "cat", image, path]).stdout.decode().strip()


def agent_version_of(lab: Lab, image: str) -> str:
    text = image_file(lab, image, "/app/agent/gravitylan-agent.py")
    match = re.search(r'^VERSION = "([^"]+)"', text, re.M)
    return match.group(1) if match else "?"


def released_versions(changelog: Path) -> list[str]:
    """Versions with a dated section in CHANGELOG.md, newest first."""
    pattern = r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d{2}-\d{2}\s*$"
    return re.findall(pattern, changelog.read_text(encoding="utf-8"), re.M)


def previous_release(changelog: Path, version: str) -> str:
    """The released version before ``version`` according to CHANGELOG.md (skips RC-only versions)."""
    base = tuple(int(p) for p in version.split("-", 1)[0].split("."))
    for match in re.finditer(r"^## \[(\d+)\.(\d+)\.(\d+)\] - \d{4}-\d{2}-\d{2}\s*$", changelog.read_text(encoding="utf-8"), re.M):
        candidate = tuple(int(p) for p in match.groups())
        if candidate < base:
            return ".".join(map(str, candidate))
    raise SystemExit("could not find the previous release in CHANGELOG.md; pass --old-image")


def ask(items: list[Item]) -> None:
    """Interactive: every item that is left to check by hand gets y / n / s and an optional note."""
    print("\n" + "=" * 78)
    print(f"{len(items)} manual checks. Answer y (works), n (broken), s or Enter (skip / later), q (stop asking);")
    print("a note after the letter is kept, e.g.  n login loops on Firefox")
    print("=" * 78)
    for item in items:
        while True:
            try:
                answer = input(f"\n✋ {item.title}\n   [y/n/s] > ").strip()
            except EOFError:
                return
            letter, _, note = answer.partition(" ")
            letter = letter.lower()
            if letter == "q":
                return
            if letter in ("y", "n", "s", ""):
                break
        if letter in ("y", "n"):
            status, verdict = (PASS, "checked by hand") if letter == "y" else (FAIL, "checked by hand: broken")
            for step in item.steps:
                if step.status == MANUAL:
                    step.status = status
                    step.text = verdict if step.text == NOT_CHECKED else f"{step.text} ({verdict})"
        item.note = note.strip()


def main(argv: list[str] | None = None) -> int:
    here = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(prog="rctest", description=__doc__.splitlines()[0])
    parser.add_argument("--image", required=True, help="image under test, e.g. sleeperxr/gravitylan:0.8.1-rc.1")
    parser.add_argument("--old-image", help="previous release (default: the one before it in CHANGELOG.md)")
    parser.add_argument("--repo", type=Path, default=here.parent, help="checkout with CHANGELOG.md and the tags")
    parser.add_argument("--out", type=Path, default=here / "out")
    parser.add_argument("--real-data", type=Path, help="a COPY of a real data directory for the upgrade check")
    parser.add_argument("--interactive", action="store_true", help="ask for the manual checks at the end")
    parser.add_argument("--no-browser", action="store_true", help="skip the Playwright parts")
    parser.add_argument("--keep", action="store_true", help="leave the lab running afterwards (docker compose -p glrc down -v)")
    parser.add_argument("--rebuild", action="store_true", help="build the lab images again (after changing rc-test/images)")
    parser.add_argument("--no-colour", action="store_true")
    args = parser.parse_args(argv)

    run_id = time.strftime("%Y%m%d-%H%M%S")
    out = args.out / run_id
    out.mkdir(parents=True, exist_ok=True)
    rec = Recorder()
    rec.colour = not args.no_colour and sys.stdout.isatty()
    lab = Lab(here / "compose.yml", {"GL_IMAGE": args.image, "GL_OLD_IMAGE": args.old_image or args.image}, out / "logs")

    print(f"rc-test {run_id}: pulling and building the lab images ...", flush=True)
    lab.pull(args.image)
    version = image_file(lab, args.image, "/app/VERSION")
    changelog = args.repo / "CHANGELOG.md"
    section = None
    if not args.image.startswith("sleeperxr/") and version in released_versions(changelog):
        # A local build of main between releases still carries the last release's VERSION:
        # test what is new since then ([Unreleased]) against that release
        print(f"  local build of {version}, which is released already: testing [Unreleased] against {version}")
        default_old, section = version, "Unreleased"
        version = f"{version}+main"
    else:
        default_old = previous_release(changelog, version)
    # VERSION has no RC suffix (0.8.1 for every 0.8.1-rc.N), so the RC comes from the image tag
    release_name = version
    image_tag = args.image.rsplit("/", 1)[-1].partition(":")[2]
    if section is None and re.fullmatch(rf"{re.escape(version)}-rc\.\d+", image_tag):
        release_name = image_tag
    old_image = args.old_image or f"sleeperxr/gravitylan:{default_old}"
    lab.pull(old_image)
    ctx = Context(lab=lab, rec=rec, repo=args.repo, out=out, image=args.image, old_image=old_image,
                  version=version, release=release_name, old_version=image_file(lab, old_image, "/app/VERSION"),
                  agent_version=agent_version_of(lab, args.image), old_agent_version=agent_version_of(lab, old_image),
                  real_data=args.real_data)
    ctx.browser = not args.no_browser and browser.available()
    lab.env.update({"GL_OLD_IMAGE": old_image, "RC_ROOT_PASSWORD": ctx.root_password})
    print(f"  under test: {args.image} ({ctx.release or ctx.version}, agent {ctx.agent_version})")
    print(f"  previous:   {old_image} ({ctx.old_version}, agent {ctx.old_agent_version})")
    if not ctx.browser:
        print("  browser:    off (Playwright missing or --no-browser)")

    heading, entries = release_section(changelog, version, section)
    module = release.load(version) if section is None else release.load_next(version.split("+")[0])
    started = time.monotonic()
    exit_code = 0
    try:
        lab.down()
        lab.build(force=args.rebuild)
        lab.ensure_network()
        lab.attach_self()
        lab.up("agent-host", "dev-web", "dev-nas", "dev-conflict-a", "webhook")

        steps = [("fresh", checklist.fresh_install), ("upgrade", checklist.upgrade), ("agents", checklist.agents),
                 ("backup", checklist.backup_restore)]
        for key, run in steps:
            with rec.item(key, checklist.TITLES[key]):
                run(ctx)
        if not module:
            print(f"\n(no rctest/releases/v{version.split('-')[0].replace('.', '_')}.py: every CHANGELOG entry is listed for a manual try)")
        changes = release.run_changes(ctx, entries, module)
        with rec.item("tag", checklist.TITLES["tag"]):
            checklist.tag_and_commit(ctx)

        by_hand = [Item("manual", text) for text in [*ALWAYS_BY_HAND, *getattr(module, "MANUAL", [])]]
        for item in by_hand:
            item.steps.append(Step(MANUAL, NOT_CHECKED))

        if args.interactive:
            # The throwaway lab password goes to a file, not the console (and so not into CI or terminal logs)
            secret = out / "lab-password.txt"
            secret.write_text(ctx.password + "\n", encoding="utf-8")
            host_path = f"rc-test/out/{run_id}/lab-password.txt" if lab.in_container() else str(secret)
            print(f"\nThe lab is still running. Open in your browser; the password is in {host_path}:")
            print("  fresh install    http://127.0.0.1:18080\n  upgraded         http://127.0.0.1:18081\n  restored backup  http://127.0.0.1:18082")
            pending = [i for i in [*rec.items, *changes] if i.result == MANUAL] + by_hand
            ask(pending)

        order = ["fresh", "upgrade", "backup", "changes", "agents", "tag"]
        lines = {i.key: i for i in rec.items}
        lines["changes"] = release.changes_summary(changes)
        checklist_items = [lines[k] for k in order if k in lines]
        meta = {
            "version": version,
            "image": f"`{args.image}`",
            "previous release": f"`{old_image}` ({ctx.old_version})",
            "agent": f"{ctx.old_agent_version} → {ctx.agent_version}",
            "CHANGELOG section": heading or "none found",
            "real data": "yes" if args.real_data else "no",
            "run": f"{run_id}, {(time.monotonic() - started) / 60:.1f} min" + (", interactive" if args.interactive else ""),
        }
        report = render(meta, checklist_items, changes, by_hand, checklist.releasing_wording(args.repo))
        path = out / f"report-{version}.md"
        path.write_text(report, encoding="utf-8")
        (args.out / f"latest-{version}.md").write_text(report, encoding="utf-8")
        counts = summary(checklist_items)
        print("\n" + "=" * 78)
        print(f"Checklist: {counts[PASS]} passed, {counts[FAIL]} failed, {counts[MANUAL]} by hand, {counts[SKIP]} n/a")
        print(f"Report:    {path}")
        exit_code = 1 if counts[FAIL] else 0
    finally:
        lab.save_logs()
        if args.keep:
            print("\nLab left running (--keep). Remove it with: docker compose -p glrc down -v")
            lab.detach_self()
        else:
            lab.down()
            (out / "lab-password.txt").unlink(missing_ok=True)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
