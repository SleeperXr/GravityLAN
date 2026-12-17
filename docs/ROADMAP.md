# Roadmap

Where GravityLAN is heading, what is decided, and what is deliberately not on the list. Worked out in
October 2026 and updated with every work package that lands. Releases follow [RELEASING.md](RELEASING.md),
so no dates are promised here; the road to 1.0 is described by criteria, not by a deadline.

GravityLAN stays a **homelab tool**: one container, SQLite, a trusted home network. Ideas that would turn
it into an enterprise platform (SIEM export, signed audit trails, network access control) are out of scope.

## Status

| Phase | Goal | State |
|---|---|---|
| 0 · Release foundation | Calm, reproducible releases | ✅ done |
| 1 · One interface | GravityUI only | ✅ done; React removed (AP-14) |
| 2 · Safer administration | A logged-in session alone is no longer root on every host | ✅ done |
| 3 · Events | Reliable notifications about new devices and changes | ✅ done |
| 4 · Road to 1.0 | The scope stands, the interfaces are stable, updates no longer break a setup | 🟡 planned |

**Release state:** `:latest` is 0.8.1, the rc.3 image (`cbdad41` on `release/0.8`) re-tagged on 2026-12-17; `:next` is
still 0.8.1-rc.3, the same image. Everything merged to `main` after the 0.8 branch point is `[Unreleased]` and goes into 0.9.

## Phase 0 · Release foundation ✅

- CI publishes images from tags: `vX.Y.Z` → `:X.Y.Z` + `:latest`, `vX.Y.Z-rc.N` → `:X.Y.Z-rc.N` + `:next`,
  `:dev` from pushes to `main` (pushes during a build fold into one; a manual run on `main` catches up if it lags). A release re-tags the tested candidate instead of rebuilding it.
- [RELEASING.md](RELEASING.md): branches, test time by risk (7 days for migrations, background jobs,
  security stages and agent reporting; 2–3 days otherwise), checklist.
- Release gates in CI: the frozen database of the previous release upgrades cleanly; the agent version
  rises with every change in `agent/` and never for a server-only release.
- Backups include racks, ports and cabling.

## Phase 1 · One interface ✅

- GravityUI is the default interface ([ADR-003](adr/003-react-retirement.md)).
- GravityUI has its own copies of the API client, types and texts (no shared folder with React).
- The unused scan profiles are gone.

## Phase 2 · Safer administration ✅

- ✅ **AP-11 Audit log** under Logs, next to the live log: who did what, from where, to which device,
  with which result. Kept 90 days; never secrets or terminal input; not part of backups.
- ✅ **AP-12 Password confirmation** before remote access, credential changes and instance actions.
  One area per confirmation, valid 10 minutes by default (adjustable 1–60).
- ✅ **AP-13 No remote actions by token:** terminal, agent deployment, manual install codes and package updates only from a
  browser session with confirmation; master and API tokens are refused and logged (`gravitylan_api` is unaffected).
- ✅ **AP-14 Remove the classic React interface** and its build stage. Brought forward on 2026-11-08 (after
  0.7.0, which keeps the classic view): `/` and old bookmarks open GravityUI, the switch and the default-interface setting are gone.
- ✅ **AP-10 Agent installer checksum:** shows the agent version and SHA-256, verifies the download and
  aborts on a mismatch. An integrity check, not a proof of origin.

## Phase 3 · Events ✅

- ✅ Device history gets the event types "new device" and "IP changed", with a read state (PR A).
- ✅ An event only on a real change, none during the first inventory (PR A).
- ✅ Acceptance: a new device seen by three scans sends exactly one notification (PR A).
- ✅ Delivery through an outbox with up to three attempts; ntfy and Gotify presets next to webhooks (PR B).

## Phase 4 · Road to 1.0 🟡

The feature roadmap is done. 1.0 is not one more feature but a promise: **the scope stands, the base is stable, and
an update within 1.x does not break your setup.** Phase 4 therefore only stabilises and finishes; it has no deadline.

### Feature freeze

- 0.8.x gets fixes only. 0.8.1 finishes its time on `:next` as usual.
- From 0.9.0 on, no new feature blocks before 1.0. What comes up meanwhile goes to [After 1.0 · Ideas](#after-10--ideas);
  small fixes and polish of existing features stay welcome.

### 0.9 · Breaking changes and the last hardening

0.9 is the place for everything that would be awkward to change after 1.0. Each item ends in a decision that is either
built in 0.9 or moved after 1.0 on purpose, and both are written down under [Decisions](#decisions).

**Supply chain and secrets** (the deferred items that matter most to people who run the image)
- **`VAULT_KEY_FILE`:** read the vault key from a file, so Docker and Compose secrets work. Today the key is either
  `data/ssh_vault.key` next to the database (the default) or the environment variable `GRAVITYLAN_VAULT_KEY`. With the default key file, a
  backup of the data directory holds the key and the encrypted secrets together; a key from the environment is not in
  that backup and has to be kept separately.
- **Image attestations:** build provenance (and an SBOM) for the images from `release.yml`, attached to the image
  digest, so the re-tagged release image carries the attestation of the tested RC image.
- **Signed agent assets: after 1.0** (decided 2026-11-29). AP-10 checks the installer against a SHA-256 (integrity,
  not origin); the script comes from the GravityLAN server itself, and the image attestations cover where that server
  comes from. A signature of its own would add key management for little extra protection.

**Interfaces to settle** (check once that they are named and shaped as they should be for years)
- **REST API** (`/api/…`, no version prefix) and the `gravitylan_api` client: which endpoints count as stable and
  documented in [api-and-integrations.md](api-and-integrations.md), which stay internal to GravityUI.
- **Environment variables:** names and defaults as listed in [configuration.md](configuration.md); remove or rename
  what should not live on (for example the `FORWARDED_ALLOW_IPS` fallback of `GRAVITYLAN_TRUSTED_PROXIES`).
- **JSON backup format:** a backup carries only the app version today, no format version of its own. Decide before
  1.0 whether it gets one, so a later import can tell formats apart without guessing from the app version.
- **Agent protocol: versioned before 1.0** (decided 2026-11-29). The agent sends an explicit protocol version
  (starting at 1) next to its `agent_version`, so a 1.x server can recognise an old protocol and refuse it on purpose
  instead of guessing from a missing field. The agent version rises with it, as for every change in `agent/`.
- **Database schema:** migrations go on after 1.0; what 1.0 adds is the promise below that every 1.x upgrades from
  any earlier 1.x (and from the frozen 0.8.x and 0.9.x databases).

**Security defaults** (decided 2026-11-29)
- **Stored SSH passwords stay, keys are recommended.** Profiles keep `key`, `password` (encrypted in the vault) and
  `ask` (typed for every connection, never stored). The UI and the docs recommend keys and show a hint when a
  password profile is created: a stored password usually works elsewhere too (sudo, the device's web UI, other
  hosts), and anyone with `data/` and the default key file can decrypt it.
- **`GRAVITYLAN_SSH_STRICT_MODE` stays off by default.** Off means an agent deploy or package update learns an
  unknown host key on first contact (TOFU) and refuses a later change; on means it refuses unknown hosts unless
  their key was pre-seeded or confirmed in the terminal. The browser terminal always asks, independent of the
  setting. Strict mode stays the documented hardening for those who want it.
- **The setup window gets an optional start token.** On the first start and after a database reset, whoever opens
  the setup wizard first sets the admin password; since 0.8.1 the setup can no longer be completed twice at once, but
  the window itself is open. With `GRAVITYLAN_SETUP_TOKEN` set, the wizard (and the pre-setup restore) asks for it;
  without it everything stays as it is, so this is not a breaking change.

### Definition of done for 1.0.0

1.0.0 is tagged when all of these hold, not on a date:

1. **No open breaking change:** every 0.9 item above is decided and either landed or moved after 1.0 in writing, so
   the database schema, REST API, environment variables, backup format and agent protocol are what 1.x keeps.
2. **No known open security issue:** no open advisory or private report without a released fix, and the last
   security fix has been out in a release for a while.
3. **A proven release candidate:** `1.0.0-rc.1` (or a later rc) spends at least seven days on `:next`; `rc-test` is
   green, including the upgrade from every frozen release database and from a copy of real data of your own homelab
   (`-RealData`), and an agent of the previous version keeps reporting.
4. **The 1.x promise is written down** in [RELEASING.md](RELEASING.md): within 1.x no breaking change to environment
   variables, the documented API or the backup format, and an upgrade path from any 1.x; anything breaking waits for 2.0.
5. **Docs and metadata in sync:** README and README.de badges, this roadmap, `CHANGELOG.md`, the Unraid template
   (`<Changes>`) and [configuration.md](configuration.md) all describe the final state.

### After 1.0

Maintenance mode is the goal, not a failure: bug fixes, dependency and security updates, and now and then a small
extension. Being finished and reliable is what people want from a homelab tool.

## Decisions

**Accepted**
- `main` plus short-lived feature branches with a pull request and green CI; one pull request per work package.
- Password confirmation is adjustable (1–60 minutes); changing the duration needs a confirmation itself.
- The audit log complements the live log instead of replacing it.
- Which devices appear in the orbit is a per-device choice.
- Backups from older databases may hold duplicate rows; the import keeps the newest one instead of failing.
- Older live databases get the same treatment on start: duplicates go (newest kept) and the missing unique indexes are added.

**Rejected**
- Checking scan targets against an allow-list: the size limits stay the only bound.
- Encrypting the SQLite database.

**Decided for 1.0** (2026-11-29, details in Phase 4)
- The agent protocol gets an explicit version before 1.0.
- An optional setup start token (`GRAVITYLAN_SETUP_TOKEN`) protects the first-run window.
- Stored SSH passwords stay; keys are recommended in the UI and the docs.
- `GRAVITYLAN_SSH_STRICT_MODE` stays off by default.
- Signed agent assets come after 1.0.

**Planned for 0.9** (deferred until now)
- A vault key file (`VAULT_KEY_FILE`).
- Image attestations.

## After 1.0 · Ideas

Not planned and not promised; collected so they do not slip into the feature freeze.

- An event for "new open port".
- Signed agent assets (see Phase 4; until then the SHA-256 check, plus image attestations once they ship in 0.9).
- Further integrations (read-only Proxmox VE guest sync shipped in 0.8.0).
- **Optional external PostgreSQL with a migration path** (wanted by Olli, 2026-12-13). SQLite stays the default:
  one container, no setup, a backup is a copy of `data/`. PostgreSQL becomes a supported alternative for those who
  want many writers at once without SQLite's single-writer locks, at the cost of a second container with its own
  password, backups and upgrades. `GRAVITYLAN_DATABASE_URL` exists today but is untested beyond SQLite, and backup
  export, restore and reset refuse external databases. What it takes:
  - **Migration tool:** a one-shot command (container entrypoint or Settings action, with the app stopped for
    writes) that copies both SQLite files, the inventory `gravitylan.db` and the measurement data in `telemetry.db`
    (attached today as schema `telemetry`), into PostgreSQL. It checks row counts per table, resets sequences and
    leaves the SQLite files untouched, so going back means removing the URL again.
  - **Telemetry schema:** the measurement tables go into their own PostgreSQL schema `telemetry` (or the main
    schema), and the code paths that assume an attached SQLite file (`ATTACH`, `PRAGMA`, the `sqlite_*` tables)
    get a PostgreSQL equivalent or are skipped.
  - **Backup, restore and reset** work on PostgreSQL too, or the docs say clearly what to use instead (for
    example `pg_dump`).
  - **Tests and rc-test:** CI runs the backend suite against a PostgreSQL service as well, and `rc-test` gets a
    scenario that migrates a real-data copy and keeps an agent reporting.
  - **Docs:** a compose example with a PostgreSQL container, and a note for Unraid users that SQLite is the
    recommended choice for a typical homelab.

## Open questions

- The five policy questions for 1.0 were decided on 2026-11-29 (see Phase 4).
- Still open for 0.9: which REST endpoints count as stable and documented, and whether the JSON backup gets a format
  version of its own (see [0.9](#09--breaking-changes-and-the-last-hardening)).
