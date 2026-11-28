# rc-test: the release checklist in a Docker lab

Runs the [release checklist](../docs/RELEASING.md#checklist) against a GravityLAN image and writes a report whose
checklist block goes straight into the GitHub pre-release. One command, about 10 minutes, nothing touches your
network or your instances.

```powershell
# Windows, Docker Desktop (PowerShell, from the repository root)
.\rc-test\run.ps1 0.8.1-rc.1
.\rc-test\run.ps1 0.8.1-rc.1 -Interactive                     # then asks for the checks that need you
.\rc-test\run.ps1 0.8.1-rc.1 -RealData D:\copy-of-gravitylan-data
.\rc-test\run.ps1 local                                        # build the checkout and test that
```

```bash
# Linux, macOS, WSL
rc-test/run.sh 0.8.1-rc.1 --interactive
```

The report is `rc-test/out/latest-<version>.md` (and a folder per run with logs, screenshots and the exported
backup). The exit code is 1 when a check failed.

## What it does

The runner (a container with Python, Playwright/Chromium and the Docker CLI) starts the lab in
[`compose.yml`](compose.yml) on an internal network `10.231.77.0/24` that has no way out:

| Service | What it is |
|---|---|
| `fresh` | The image under test with an empty data directory |
| `upgrade` | The previous release, seeded, then the image under test on the same volume |
| `restore` | A new instance that gets the backup of the upgraded one |
| `real` | Optional: a copy of your data directory, started with the image under test |
| `scratch` | Throwaway instance for checks that need their own setup |
| `agent-host`, `agent-clone` | Ubuntu hosts with SSH and Python, each with its own machine-id |
| `dev-web`, `dev-nas`, `dev-conflict-a/b` | Simulated devices with fixed MACs and web ports; a and b share one address |
| `webhook` | Records webhook deliveries |

| Checklist line | Automated | Left for you |
|---|---|---|
| Fresh install | Setup wizard in Chromium (network detected, first scan, password), devices with MACs on the dashboard, the main pages open without script errors, restart keeps everything | — |
| Upgrade with real data | The previous release with a group, renamed devices, a rack with device, patch panel and cable, a topology link, a webhook and an agent; upgrade on the same volume; everything compared; pre-migration copy in `data/backups`; no ERROR in the log. With `-RealData`: your copy starts, migrates and keeps its rows | Signing in to your own data and looking at it |
| Backup and restore | Export, restore in the wizard of a new instance, devices/groups/racks/cabling/topology/subnets compared, a second export has the same content, webhooks and API tokens are not in it | — |
| What changed | Every CHANGELOG entry of the release: tried by a check in `rctest/releases/vX_Y_Z.py`, or marked as covered by CI/unit tests, or listed to try by hand | The entries listed by hand |
| Agents | The agent of the previous release keeps reporting after the upgrade; the update over SSH (as the Agent Update Center does it) brings the new version | Agents on your real hosts over night |
| Tag and commit | Tags in the checkout: the image's RC tag exists and is the newest; once the final tag exists, it points at the last RC | — |

Always by hand (the lab cannot do it): your real LAN with L2/ARP, VLANs and the probe agent, macvlan/multi-VLAN and
Unraid, HTTPS behind your reverse proxy, how GravityUI looks, and the minimum time on `:next`. With `-Interactive`
the runner asks for each of them at the end, while the lab is still up: the instances are on
<http://127.0.0.1:18080> (fresh), <http://127.0.0.1:18081> (upgraded) and <http://127.0.0.1:18082> (restored),
with the password in `rc-test/out/<run>/lab-password.txt` (removed when the lab goes down).

## Real data

`-RealData` takes a **copy** of a data directory (stop the container, copy `data/`, start it again). It is mounted
read-only, copied into a Docker volume and started on the lab network only, so its webhooks, ntfy targets and scans
reach nothing. The volume is removed at the end of the run; nothing of it goes into the report except row counts.

## A new release

1. Add `rctest/releases/vX_Y_Z.py` (copy the last one). `CHANGES` maps the start of each CHANGELOG entry to a check,
   or says why it needs none (`covered="unit tests"`); `MANUAL` adds release-specific checks by hand.
2. Run it against the RC: `.\rc-test\run.ps1 X.Y.Z-rc.N -Interactive`.
3. Paste the checklist block of the report into the pre-release; attach or paste the details if you like.

The previous release is taken from `CHANGELOG.md` (the newest dated version below this one); `-OldImage` overrides it.

## Options

| run.ps1 | run.sh / runner | |
|---|---|---|
| `-OldImage IMAGE` | `--old-image IMAGE` | Upgrade from another image |
| `-NoBrowser` | `--no-browser` | Skip the Chromium parts (the wizard is then driven through its API) |
| `-Keep` | `--keep` | Leave the lab running afterwards; remove it with `docker compose -p glrc down -v` |
| `-Rebuild` | `--rebuild` | Build the lab images again after changing `images/` |

Without the wrappers, on Linux: `cd rc-test && python3 -m rctest --image IMAGE` (needs Docker and, for the
browser parts, `pip install playwright && playwright install chromium`).
