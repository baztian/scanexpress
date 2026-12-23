# scanbd / scanbm deployment for physical scanner buttons

This guide explains how to connect scanner buttons to ScanExpress through
scanbd and scanbm. It includes examples for Canon DR and LiDE scanners, but
the same integration can be adapted to other SANE backends.

The application-side state machine is already responsible for Document mode,
Batch mode and Finish. scanbd must only detect a physical event and forward its
target value. Do not duplicate workflow logic in scanbd scripts.

## Architecture

The production path is:

    physical button
        -> scanbd
        -> optional scanbd-action-bridge.sh
        -> scanbd_event_adapter.py
        -> local Unix socket
        -> HardwareEventDispatcher
        -> Document/Batch state machine
        -> scanimage through SANE net backend
        -> scanbm
        -> saned/local scanner backend
        -> USB scanner

The Unix socket is deliberately separate from the web server. In the reference
systemd service, ScanExpress runs with primary group `scanner` and
supplementary group `scanexpress`. This lets the `saned:scanner` scanbd
action connect to the mode-0660 socket while the application can still read its
root:scanexpress configuration file.

Physical-button events are not exposed through Tailscale Serve or any HTTP
reverse proxy.

The scanbd action adapter acknowledges quickly. Actual scanning happens on a
serialized background worker after the action script can return to scanbd.

## Why scanbm is required

scanbd opens and polls the scanner and therefore owns the local USB device while
it is monitoring buttons. Direct scanimage access would race scanbd for that
device.

scanbm is the supported coordination path: scan applications use SANE's net
backend; scanbm asks scanbd to release the scanner, runs saned against the local
backend, then tells scanbd to resume polling when the scan ends.

For this reason the Scanner Manager process must use the SANE **net** backend
when scanbd polling is enabled. The scanbd/saned side must use the real local
backend, such as `pixma` or `canon_dr`.

Upstream scanbd documentation describes the same separation: the ordinary SANE
configuration used by applications contains only the net backend, while the
scanbd/saned SANE_CONFIG_DIR contains the actual local scanner backend.

## Reference Canon LiDE 400 mapping

Real hardware validation produced:

| Physical button | SCANBD_TARGET | Scanner Manager action |
| --- | ---: | --- |
| PDF Start | 5 | document |
| PDF Finish | 6 | finish |
| Auto Scan | 2 | batch |
| Copy | 1 | ignore/reserved |
| Send | 3 | ignore/reserved |

This mapping belongs in deployment configuration, not generic application
business logic.

Reference environment value:

    SCANEXPRESS_HARDWARE_TARGET_MAP=5=document,6=finish,2=batch,1=ignore,3=ignore

Other scanners may use completely different target values.

## Duplicate protection

A physical button may produce repeated scanbd trigger activity. Debug logging
alone does not prove that an action script executes twice, so real action-count
testing is still required.

Scanner Manager nevertheless protects the workflow at three levels:

1. same source/target/device is rejected while an earlier matching event is
   queued or executing;
2. completed matching events are ignored inside the configurable monotonic
   debounce window (1.5 seconds in the reference service);
3. actual scanning remains serialized by the existing scanner/device lock and
   by the hardware event worker.

Finish remains state-aware and safe when no session is open.

## Files

- `hardware_events.py`: target map, debounce, queue and Unix socket server.
- `scripts/scanbd_event_adapter.py`: tiny scanbd action client.
- `deploy/scanbd/pixma.conf.example`: LiDE/pixma action example.
- `scanexpress.service.template`: enables the local socket in the reference
  systemd deployment.

The generic `deploy/scanbd/scanbd-action-bridge.sh` preserves `SCANBD_TARGET`
when present and otherwise forwards `SCANBD_ACTION`. Install it alongside
`scripts/scanbd_event_adapter.py` under `/usr/local/lib/scanexpress` so an
rsync deployment to `/opt/scanexpress` does not remove either file. Reinstall
both files when their sources change.

`deploy/scanbd/canon-dr.conf.example` matches the `canon_dr` Start and Stop
sensors. The application target map must associate `scanexpress_start` with
`batch` and `scanexpress_stop` with `finish`. Other scanners may expose
different sensors and require different rules.

## Required SANE topology

When enabling physical polling on the host:

**Application SANE config**

The application's SANE configuration should expose the net backend. On
Debian-based systems, the default configuration is `/etc/sane.d/dll.conf`.

`/etc/sane.d/net.conf` should point to the local scanbm/saned listener and use
a bounded connect timeout.

Typical intent:

    net

and:

    connect_timeout = 3
    localhost

**scanbd/saned SANE config**

The separate SANE configuration used by scanbd/scanbm must include the actual
local backend and must not recurse back into the net backend.

Exact Ubuntu/Debian package paths and unit names must be verified on the target
host before editing because packaging can differ between releases.

Do not replace a shared SANE configuration without checking other scanner
users. A separate `SANE_CONFIG_DIR` can isolate application settings when
necessary. Verify that the scanbm listener is limited to trusted clients by
its bind address, SANE access controls, or firewall. A listener on `[::]:6566`
may be accessible over the network.

## Install physical-button support

These steps use Debian-style paths. Adjust package names, users, groups, and
service names for other systems. Run the file installation commands from the
repository root. Review existing files before replacing them.

### 1. Check prerequisites and button sensors

- Install ScanExpress with a configured default user and scanner profile.
  The selected profile must use the SANE network device through scanbm.
- Install `scanbd`, `sane-utils`, and Python 3. On the tested Debian-based
  system, `sane-utils` provides both `scanimage` and `saned`.
- Ensure scanbd can access the USB device. Check both device permissions and
  ACLs; the account and group depend on the package configuration.

On Debian-based systems, the packages can be installed with:

    sudo apt install scanbd sane-utils python3

Package installation may start services and affect existing scanner access.
Check for an active scan and other scanner users first.

Confirm that scanbd and the scanbm socket are available:

    systemctl status scanbd scanbm.socket --no-pager

With the scanner idle, list SANE devices and inspect the network device's
options. Replace `NETWORK_DEVICE` with the device name reported on your host:

    scanimage -L
    scanimage -d 'NETWORK_DEVICE' -A

These commands open or enumerate the device and may temporarily pause polling;
they do not request a scan. Check the `Sensors` section for button names. To
identify actual button events and duplicate presses, use a temporary
logging-only scanbd configuration with no scanning scripts. Do not press buttons
against an unknown action configuration: it may run existing scripts. Record
the sensor names, transitions, and number of events per press before enabling
production rules. Restore the original scanbd configuration after testing.

### 2. Install the shared adapter

Install the bridge and adapter together outside the application deployment
directory. This example uses `/usr/local/lib/scanexpress`:

    sudo install -d -m 755 /usr/local/lib/scanexpress
    sudo install -m 755 deploy/scanbd/scanbd-action-bridge.sh /usr/local/lib/scanexpress/
    sudo install -m 644 scripts/scanbd_event_adapter.py /usr/local/lib/scanexpress/

These commands replace files with the same names. Back up or inspect existing
customizations first. The bridge invokes the adjacent Python adapter. The
adapter defaults to `/run/scanexpress/hardware-events.sock`; if its socket path
is overridden, configure the same path for both the bridge and ScanExpress.

### 3. Configure scanbd actions

Create or adapt a scanbd device rule for the backend and sensors observed in
step 1. The rule must invoke the installed bridge. Ensure the scanbd
`environment` section exports its action name as `SCANBD_ACTION` when using
action names as targets. If `SCANBD_TARGET` is present and nonblank, the bridge
uses it instead. Check `scanbd.conf` and other device rules for overlapping
actions that could run an additional script.

For example, the DR-M140 exposes `start` and `stop` sensors through
`canon_dr`. The included example maps the scanbd action names
`scanexpress_start` and `scanexpress_stop` to those sensors:

    sudo install -m 644 deploy/scanbd/canon-dr.conf.example /etc/scanbd/scanner.d/scanexpress-canon-dr.conf

Review the example before installing it: its backend filter matches all
`canon_dr` devices, and the button events use the configured ScanExpress
hardware profile rather than selecting a profile from the event's device name.
It also assumes a `0` to `1` sensor transition. Other devices may need
different filters or triggers. This example was verified with the DR-M140
Start and Stop buttons, not with every Canon DR scanner.

Add the following line once to `/etc/scanbd/scanbd.conf`, after its other
includes. Adapt the file path if your package uses a different layout:

    include(scanner.d/scanexpress-canon-dr.conf)

Do not add this Canon-specific include for a different scanner unless the
rule has been adapted. The LiDE example in `deploy/scanbd/pixma.conf.example`
uses `SCANBD_TARGET` values rather than the DR action names.

### 4. Configure the ScanExpress service and socket

Keep hardware settings in the same `override.conf` as the other service
customizations. For a user service, first follow the
[user-service setup](DEVELOPMENT.md#systemd-user-service) to keep the copied
template unchanged. Replace its empty hardware socket setting with the
following settings. For a system service, use a system-service drop-in.

Replace `DEVICE_PROFILE` with a profile available to the hardware user. The
target map below is for the DR example; adapt the targets and actions for other
rules:

    [Service]
    Environment="SCANEXPRESS_HARDWARE_SOCKET=/run/scanexpress/hardware-events.sock"
    Environment="SCANEXPRESS_HARDWARE_DEVICE=DEVICE_PROFILE"
    Environment="SCANEXPRESS_HARDWARE_TARGET_MAP=scanexpress_start=batch,scanexpress_stop=finish"
    Environment="SCANEXPRESS_HARDWARE_DEBOUNCE_SECONDS=1.5"

For a user service, `systemctl --user edit scanexpress` opens a drop-in editor.
For a system service, use `sudo systemctl edit scanexpress`. If another
drop-in such as `hardware.conf` already defines these variables, back it up and
copy its settings into `override.conf`. Verify the merged settings before
removing the duplicate; do not leave conflicting assignments in both files.

The hardware user defaults to `[global] default_user`. To select another
configured user, set `SCANEXPRESS_HARDWARE_USERNAME`. If
`SCANEXPRESS_HARDWARE_DEVICE` is unset, the hardware user uses its default
device profile. The target map accepts `document`, `batch`, `finish`, and
`ignore`. Preserve any existing target entries needed by other scanners when
updating the map.

In `batch` mode, each capture creates a separate Pending PDF from the pages
returned by that scanner run. `finish` closes the batch without merging those
PDFs. Review and submit each Pending item to Paperless-ngx separately.

The scanbd user must be able to traverse the socket directory and connect to
the socket. Restrict access to trusted accounts: a socket client can trigger
scanner actions. The system-service template uses `RuntimeDirectory=scanexpress`
under `/run`, with the service running in the `scanner` group. Check the
effective user, group, directory, and socket permissions before using that
template.

For a **systemd user service**, `RuntimeDirectory` is normally under the
private `/run/user/UID` directory, which the scanbd account cannot traverse.
One working alternative is a dedicated shared directory created at boot by
systemd-tmpfiles. Create `/etc/tmpfiles.d/scanexpress-hardware.conf` with the
following line, replacing `APP_USER` and `SCANBD_GROUP` with the actual
service user and scanbd group:

    d /run/scanexpress 2750 APP_USER SCANBD_GROUP -

Check that `/run/scanexpress` is not already managed by another service before
creating or changing it. Then apply this one tmpfiles configuration:

    sudo systemd-tmpfiles --create /etc/tmpfiles.d/scanexpress-hardware.conf

The setgid directory gives the socket the scanbd group; its `2750` permissions
allow the scanbd group to traverse the directory without modifying it. The
application creates the socket with mode `660`. Verify the resulting ownership
and permissions rather than assuming the host applies them as expected.

### 5. Activate and verify

Restarting these services interrupts scanner access. Wait until no scan is
running, then reload the appropriate systemd manager and restart ScanExpress.
For a user service:

    systemctl --user daemon-reload
    systemctl --user restart scanexpress
    systemctl --user status scanexpress --no-pager

For a system service, use `sudo systemctl daemon-reload`,
`sudo systemctl restart scanexpress`, and `sudo systemctl status scanexpress`.
Check the socket after startup:

    stat -c '%F %A %U:%G %n' /run/scanexpress /run/scanexpress/hardware-events.sock

The following no-scan test sends an unmapped target. It uses Debian's common
`saned:scanner` identity; substitute the actual scanbd user and group. The
target must not appear in the configured map:

    sudo -u saned -g scanner /usr/bin/python3 -c 'import socket; s=socket.socket(socket.AF_UNIX); s.settimeout(3); s.connect("/run/scanexpress/hardware-events.sock"); s.sendall(b"{\"target\":\"permission-probe\"}\n"); print(s.recv(4096).decode().strip()); s.close()'

The response should contain `"status": "ignored"` and
`"reason": "unmapped-target"`. A permission or connection error indicates
the socket, directory access, or service configuration needs correction.

Restart scanbd after adding or changing its rules, then inspect its status:

    sudo systemctl restart scanbd
    systemctl status scanbd scanbm.socket --no-pager

**Button presses can now start real scans.** For the DR example, load a test
document, press Start once, and check that one Pending PDF appears. Press Stop
and confirm that the batch closes while the Pending PDF remains. Test other
devices using their configured button actions. To verify multi-page feeder
behavior, use a known multi-page test document and inspect the resulting PDF.
If the button does not work, inspect `journalctl -u scanbd` and the appropriate
ScanExpress journal before changing device permissions or backend settings.

## Production invariants

- Keep Gunicorn at one worker for the reference deployment. The Unix socket,
  in-process hardware queue and scanner lock live in that worker.
- Threads are fine; the hardware worker itself is serialized.
- The reference web bind is 127.0.0.1:8010 so it does not collide with a
  Paperless instance already using loopback port 8000.
- Do not expose the hardware event socket over TCP.
- Do not make scanbd scripts perform scanning themselves.
- Do not bypass the Phase 2 state machine.
- Do not delete a captured page/item on a later scan failure.
- Paperless outages must not cause rescanning.

## Hardware acceptance sequence

Software CI cannot prove scanbd/scanbm/USB behavior. Test the actual scanner,
SANE backend, button mapping, and scan profile before relying on this setup.
The DR-M140 Start-to-Pending and Stop-to-finish path has been observed on one
host; multi-page feeder behavior and duplicate presses require separate tests.

For the reference LiDE 400, Phase 3 is not complete until these checks pass:

1. scanbd remains running as a real daemon/process.
2. scanbm/saned local proxy is listening and Scanner Manager scanimage reaches
   the LiDE through the net backend.
3. a logger proves how many adapter invocations one physical press actually
   creates.
4. PDF Start from IDLE scans exactly one page with no terminal command.
5. another PDF Start adds exactly one page to the same Document session.
6. PDF Finish creates one multi-page Pending PDF.
7. Auto Scan from IDLE creates one Batch item per press.
8. PDF Finish closes Batch without merging items.
9. duplicate/bounce testing never produces an unintended second scan.
10. scanbd resumes polling after every scan.
11. service/browser restart does not lose an open session or Pending capture.

Do not call Phase 3 hardware-complete before those real-device gates pass.
