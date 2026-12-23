# ScanExpress Development & Deployment Guide

This guide describes a simple iterative workflow when developing on a desktop PC and validating on a production server with real scanner hardware and real Paperless-ngx.

For one-time server installation and service bootstrap, see the "Server Installation" section in `README.md`.

## Local Development Quick Start

    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    python app.py

Open `http://localhost:8000`.

To test the full `/api/scan` flow locally (TIFF→PDF conversion), also install Pillow:

    pip install "Pillow>=10.3,<13.0"

Developer note: production default config path is `/etc/scanexpress.conf`. For local non-root development, use `SCANEXPRESS_CONFIG_FILE` to point to a writable test file (for example `tests/e2e/test_config.ini`).

## Python Unit Tests

Run unit tests with the repository virtual environment so Flask and other Python dependencies resolve correctly.

Preferred (works even without activating the venv):

    .venv/bin/python -m unittest tests/test_config.py tests/test_app_batch.py

Alternative (after activation):

    source .venv/bin/activate
    python -m unittest tests/test_config.py tests/test_app_batch.py

## Playwright Smoke Tests

Install Node dependencies and Playwright browser binaries:

    npm install
    npx playwright install

Run the smoke suite (auto-starts Flask via `python app.py`):

    npm run test:e2e

Optional modes:

    npm run test:e2e:headed
    npm run test:e2e:ui

### E2E strategy for scanner + Paperless

- E2E smoke tests start the real Flask app and call the real `/api/scan` backend endpoint.
- Hardware is not used in tests: Playwright config points `SCANEXPRESS_CONFIG_FILE` to `tests/e2e/test_config.ini`, which uses `scripts/fake_scan_wrapper.py` as device `scan_command`.
- Paperless network dependency is not used in tests: `tests/e2e/smoke.spec.js` starts a local fake Paperless HTTP server on `127.0.0.1:18089`.
- Scanner behavior is controlled per test by writing `success`, `adf`, or `fail` to `/tmp/scanexpress-fake-scan-mode.txt`.

## Recommended Iteration Stages

1. Desktop checks (fast): run local app + e2e smoke tests.
2. Production server hardware check: real scanner, fake Paperless endpoint.
3. Production server full integration: real scanner + real Paperless-ngx.

This keeps failures easy to isolate:

- Stage 2 failing means scanner side issue.
- Stage 3 failing (after stage 2 passes) usually means Paperless/network/auth issue.

## Option A: Git-Based Update Loop (Recommended)

Best when you already commit frequently.

### Iteration cycle

On desktop:

    git add .
    git commit -m "scanexpress: tweak"
    git push

On production server:

    cd /opt/scanexpress
    git pull --ff-only
    source .venv/bin/activate
    pip install -r requirements.txt
    sudo systemctl restart scanexpress
    sudo journalctl -u scanexpress -n 80 --no-pager

## Option B: rsync-Based Update Loop

Best for rapid experimental changes before committing.

On desktop (run from repo root):

    rsync -az --delete \
      --exclude '.git' \
      --exclude '.venv' \
      --exclude '__pycache__' \
      --exclude 'test-results' \
      ./ deploy@<server-host>:/opt/scanexpress/

If the scanbd bridge is installed under `/usr/local/lib/scanexpress`, this
command does not update it. Reinstall both the bridge and
`scanbd_event_adapter.py` there when either source file changes. See the
[scanbd deployment guide](SCANBD_DEPLOYMENT.md#2-install-the-shared-adapter).

On production server:

    cd /opt/scanexpress
    source .venv/bin/activate
    pip install -r requirements.txt
    sudo systemctl restart scanexpress
    sudo journalctl -u scanexpress -n 80 --no-pager

If you mix rsync and later run `git pull` in the same tree, clean first:

    git reset --hard HEAD
    git clean -fd
    git pull --ff-only

## systemd Service Notes

Template file: `scanexpress.service.template`.

Install/bootstrap steps are documented in `README.md`.

### systemd user service

For a service managed by your own user account, install an unchanged copy of
the template as the base unit. This is separate from the system-service unit
in `/etc/systemd/system`. The template is a snapshot: compare and deliberately
update the copy when the repository template changes.

For a new installation, first check that the destination does not already
contain a service you need. Then copy the template:

    mkdir -p ~/.config/systemd/user
    install -m 644 /opt/scanexpress/scanexpress.service.template ~/.config/systemd/user/scanexpress.service
    systemctl --user daemon-reload

`install` overwrites the destination. Do not run it over an existing unit
without reviewing and backing up that unit and its drop-ins first.

Keep user-specific settings in one drop-in, rather than editing the base unit:

    systemctl --user edit scanexpress.service

This opens `~/.config/systemd/user/scanexpress.service.d/override.conf`. The
following starting point adapts the system-service template for a user service.
Replace the config and data paths with your existing paths if they differ:

    [Service]
    User=
    Group=
    SupplementaryGroups=
    Environment="SCANEXPRESS_CONFIG_FILE=%h/.config/scanexpress/scanexpress.conf"
    Environment="SCANEXPRESS_DATA_DIR=%h/.local/share/scanexpress"
    Environment="SCANEXPRESS_HARDWARE_SOCKET="

    [Install]
    WantedBy=
    WantedBy=default.target

The empty identity settings clear the system-service account and group; the
user manager runs the service as its own user. `%h` expands to that user's
home directory. Select the existing data directory to retain Pending documents
and database state; do not silently switch to a new directory. The template's
secure-cookie setting is appropriate for HTTPS. Override it with
`Environment="SCANEXPRESS_SECURE_COOKIES=0"` only for an intentional plain-HTTP
deployment.

The example disables hardware events until they are configured. If physical
buttons are already in use, replace the empty socket setting with the existing
hardware settings in the same `override.conf` before restarting. The
[scanbd deployment guide](SCANBD_DEPLOYMENT.md#4-configure-the-scanexpress-service-and-socket)
describes the socket, device profile, and target map. A user service normally
cannot share its private runtime directory with scanbd; follow that guide for
the shared socket directory.

The `[Install]` override replaces the template's system-oriented
`multi-user.target` with the user manager's `default.target`. After reviewing
the effective settings, enable and start the user service:

    systemctl --user daemon-reload
    systemctl --user enable scanexpress.service
    systemctl --user start scanexpress.service
    systemctl --user status scanexpress.service --no-pager

The service starts with the user manager; starting without a login session
requires separately configuring user lingering. If a service was previously
enabled, inspect its existing links before changing them.

For an existing customized unit, back up the base unit and all drop-ins first.
Move its user-service settings into `override.conf` before replacing the base
with the unedited template. If a separate `hardware.conf` exists, copy its
settings into the same `override.conf` and verify the resulting configuration
before removing the duplicate. Drop-ins are applied in lexical order, so
conflicting assignments can otherwise override one another. Confirm that
`override.conf` itself contains every required setting; the service working
while both files exist does not prove that the older file is redundant.

Inspect the active base, drop-ins, identity, and environment with:

    systemctl --user daemon-reload
    systemctl --user show scanexpress -p FragmentPath -p DropInPaths -p User -p Group -p SupplementaryGroups -p Environment

The environment output can contain sensitive values; redact them before
sharing it. After removing a verified duplicate, reload and inspect the
settings again. Restart only after checking paths, data access, and socket
permissions. Do not restart while a scan is in progress.

### System service and alternate paths

For a system service, use `sudo systemctl edit scanexpress` to create a
drop-in instead of editing the installed base unit. For either service type,
override `WorkingDirectory` and the executable paths if the application is not
installed under `/opt/scanexpress`. Reset `ExecStart=` or `ExecStartPre=` in
the drop-in before supplying replacement commands. Reload the appropriate
systemd manager and restart the service after reviewing the changes.

## Quick Validation Commands on Production Server

    curl -sS -X POST http://127.0.0.1:8000/api/scan | jq .
    sudo journalctl -u scanexpress -f

If `/api/scan` returns `status=error`, the message is designed to identify scanner vs conversion vs Paperless upload failures.
