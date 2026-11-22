"""Runs one pan-os-upgrade upgrade (or dry run) in its own process.

The web app starts this module with `python -m app.upgrade_runner` inside a
working folder for the job, and writes the job spec as JSON to stdin, so
passwords never appear on a command line. pan-os-upgrade's own console
output goes to stdout, which the app streams into the job's live console.
Its reports, snapshots and configuration backups land in the working folder.

pan-os-upgrade ends a device's run with sys.exit (0 after a dry run, 1 on a
failure), changes the working folder's contents, and logs through the root
logger, so it gets a process to itself rather than a thread in the app.

Lines starting with PROGRESS_MARKER carry the state of a running device job
(an install) as JSON, for the live progress line in the console. The last
line printed is RESULT_MARKER followed by a JSON summary.
"""

import functools
import json
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from threading import Lock

RESULT_MARKER = "@@UPGRADE-RESULT@@"
PROGRESS_MARKER = "@@UPGRADE-PROGRESS@@"
# How long to wait for a device job such as an install. pan-os-python would
# give up after the API timeout, while the firewall carries on installing.
DEVICE_JOB_WAIT = 30 * 60
# While waiting: how often to poll the job, refresh the live progress line,
# and write a progress line to the console log
JOB_POLL_INTERVAL = 5
JOB_PROGRESS_EVERY = 15
JOB_LOG_EVERY = 5 * 60
JOB_TYPE_NAMES = {"SWInstall": "Software install", "Downld": "Download", "ContentInstall": "Content install"}
# Stage of the upgrade a device job belongs to, for the overall progress bar
JOB_STAGES = {"SWInstall": "install", "Downld": "download"}
# After a reboot is requested: when to first check whether the device is back,
# how often to check again, and when to give up
REBOOT_FIRST_CHECK = 60
REBOOT_CHECK_INTERVAL = 60
REBOOT_WAIT = 60 * 60
# Log every check for this long, then only every REBOOT_QUIET_LOG_EVERY
# (the checks carry on every minute, and the live line shows each one)
REBOOT_LOG_EACH_CHECK_FOR = 10 * 60
REBOOT_QUIET_LOG_EVERY = 5 * 60


def _patch_pan_os_upgrade(dry_run: bool) -> None:
    from panos_upgrade_assurance.check_firewall import CheckFirewall
    from pan_os_upgrade.components import assurance, ha

    # The container has no en_US locale; the checks parse English dates fine without it.
    assurance.CheckFirewall = functools.partial(CheckFirewall, skip_force_locale=True)
    _replace_software_update_check()
    _tolerate_report_errors()

    if dry_run:
        # pan-os-upgrade can suspend HA on a dry run when the peers run different
        # versions (an operator-precedence slip in its checks). A dry run must not
        # change the device, so suspending is switched off here.
        def no_suspend(target_device, hostname, *args, **kwargs):
            logging.info(f"{hostname}: Dry run, so HA is not suspended.")
            return True

        ha.suspend_ha_active = no_suspend
        ha.suspend_ha_passive = no_suspend


def _tolerate_report_errors() -> None:
    """Keep a failure in pan-os-upgrade's PDF comparison report from stopping the run.

    The report comes after the reboot, and it breaks on sections the snapshot
    comparison returns empty (session statistics, for one). The app makes its
    own comparison afterwards, so a broken PDF is only worth a warning.
    """
    from pan_os_upgrade.components import upgrade

    original = upgrade.generate_diff_report_pdf

    def generate_diff_report_pdf(pre_post_diff, file_path, hostname, target_version):
        cleaned = {section: {k: v for k, v in details.items() if v is not None}
                   for section, details in (pre_post_diff or {}).items() if isinstance(details, dict)}
        try:
            original(pre_post_diff=cleaned, file_path=file_path, hostname=hostname, target_version=target_version)
        except Exception as exc:
            logging.warning(f"{hostname}: Could not write pan-os-upgrade's PDF comparison report "
                            f"({exc.__class__.__name__}: {exc}). The app's own comparison follows.")

    upgrade.generate_diff_report_pdf = generate_diff_report_pdf


def _feature_release(version: str) -> tuple[int, int]:
    major, minor = version.split(".")[:2]
    return int(major), int(minor)


def find_base_image(versions: dict, major: int, minor: int) -> str | None:
    """The base image of a feature release, as the device's software list shows it.

    Newer releases don't always start at x.y.0 (12.1's base is 12.1.2), so
    prefer the entry marked as the base release, then the lowest version
    without a hotfix in that release.
    """
    in_release = []
    for version, entry in versions.items():
        parts = version.split(".")
        if len(parts) == 3 and parts[:2] == [str(major), str(minor)]:
            if str((entry or {}).get("release-type", "")).lower() == "base":
                return version
            if parts[2].isdigit():
                in_release.append((int(parts[2]), version))
    return min(in_release)[1] if in_release else None


def _replace_software_update_check() -> None:
    """Check that the target version (and its base image) can be used.

    Replaces pan-os-upgrade's check, which always wants an x.y.0 base image:
    it crashed with a KeyError on 12.1, whose base is 12.1.2, and asked for a
    base image even within a feature release, where the device already has
    one. Otherwise this runs the same steps with pan-os-upgrade's own helpers.
    """
    from pan_os_upgrade.components import upgrade

    def software_update_check(ha_details, hostname, settings_file, settings_file_path, target_device,
                              target_version):
        target_device.refresh_system_info()
        current = target_device.version
        major, minor, maintenance = target_version.split(".")
        major, minor = int(major), int(minor)
        upgrade.determine_upgrade(
            current_version=current,
            hostname=hostname,
            target_major=major,
            target_minor=minor,
            target_maintenance=int(maintenance) if maintenance.isdigit() else maintenance,
        )
        current_major, current_minor = _feature_release(current)
        if ha_details and ha_details["result"].get("enabled") and not upgrade.check_ha_compatibility(
            ha_details=ha_details, hostname=hostname, current_major=current_major,
            current_minor=current_minor, target_major=major, target_minor=minor,
        ):
            return False

        logging.info(f"{hostname}: Refreshing list of available software versions")
        target_device.software.check()
        versions = target_device.software.versions
        if target_version not in versions:
            logging.error(f"{hostname}: Version {target_version} is not available for download.")
            return False
        logging.info(f"{hostname}: version {target_version} is available for download")

        if (current_major, current_minor) == (major, minor):
            logging.info(f"{hostname}: Already on the {major}.{minor} feature release, so no base image is needed.")
            return True
        base = find_base_image(versions, major, minor)
        if base is None:
            logging.error(f"{hostname}: No base image for {major}.{minor} is listed. "
                          "Upload it to the device by hand, then run again.")
            return False
        if base == target_version or versions[base].get("downloaded") is True:
            logging.info(f"{hostname}: Base image {base} for {target_version} is already downloaded")
            return True
        logging.info(f"{hostname}: Base image {base} for {target_version} is not downloaded yet; downloading it.")
        if not upgrade.software_download(target_device, hostname, base, ha_details, settings_file_path):
            logging.error(f"{hostname}: Could not download the base image {base}.")
            return False
        wait = settings_file.get("download.retry_interval", 60) if settings_file is not None else 60
        logging.info(f"{hostname}: Waiting {wait} seconds for {base} to load before downloading {target_version}")
        time.sleep(wait)
        target_device.software.check()
        return target_version in target_device.software.versions

    upgrade.software_update_check = software_update_check


def _allow_offline_software_list(device) -> None:
    """Fall back to the images already on the device when it can't reach the update server.

    A device whose support has lapsed can't check for new versions, but an
    image uploaded by hand still shows in its local software list.
    """
    original = device.software.check

    def check():
        try:
            return original()
        except Exception as exc:
            logging.warning(
                f"Could not check the update server for new versions ({exc}). "
                "Using the images already on the device, such as one uploaded by hand."
            )
            return device.software.info()

    device.software.check = check


def _report_progress(state: dict | None) -> None:
    print(f"{PROGRESS_MARKER} {json.dumps(state)}", flush=True)


def _watch_device_jobs(device, label: str) -> None:
    """Wait for device jobs (such as an install) while reporting their progress.

    Replaces pan-os-python's syncjob on this device: it polls `show jobs id`
    the same way, but also sends the job's percentage to the live progress
    line, and writes it to the console every JOB_LOG_EVERY seconds.
    """
    import http.client

    import pan.xapi
    from panos.errors import PanDeviceError

    original = device.syncjob

    def syncjob(job_id, sync_all=False, interval=0.5):
        if sync_all:  # Panorama "commit all" jobs keep pan-os-python's handling
            return original(job_id, sync_all=sync_all, interval=interval)
        job = job_id.findtext("./result/job") if hasattr(job_id, "findtext") else job_id
        if not job:
            return False
        start = last_progress = last_log = time.monotonic()
        started = time.time()
        job_type, stage = "Job", "job"
        try:
            while True:
                try:
                    job_xml = device.xapi.op(cmd=f'show jobs id "{job}"', cmd_xml=True, retry_on_peer=True)
                except (pan.xapi.PanXapiError, PanDeviceError) as exc:
                    # The same transient errors pan-os-python waits out
                    if not str(exc).startswith(("URLError:", "Invalid credentials.")):
                        raise
                    job_xml = None
                except http.client.BadStatusLine:
                    job_xml = None

                now = time.monotonic()
                if job_xml is not None:
                    status = job_xml.findtext("./result/job/status")
                    if status is None:
                        raise pan.xapi.PanXapiError(f"No status element in 'show jobs id {job}' response")
                    raw_type = job_xml.findtext("./result/job/type")
                    job_type = JOB_TYPE_NAMES.get(raw_type, raw_type) if raw_type else job_type
                    stage = JOB_STAGES.get(raw_type, stage)
                    if status == "FIN":
                        logging.info(f"{label}: {job_type} job {job} finished "
                                     f"({job_xml.findtext('./result/job/result') or 'no result'}) "
                                     f"after {_minutes(now - start)}")
                        return device._parse_job_results(job_xml, get_devices=False)
                    progress = job_xml.findtext("./result/job/progress") or ""
                    percent = int(progress) if progress.isdigit() else None
                    if now - last_progress >= JOB_PROGRESS_EVERY or last_progress == start:
                        _report_progress({"stage": stage, "label": label, "job": job, "type": job_type,
                                          "status": status, "percent": percent, "started": started})
                        last_progress = now
                    if now - last_log >= JOB_LOG_EVERY:
                        done = f"{percent}% done" if percent is not None else status
                        logging.info(f"{label}: {job_type} job {job} {done}, {_minutes(now - start)} so far")
                        last_log = now
                if now - start > DEVICE_JOB_WAIT:
                    raise pan.xapi.PanXapiError(
                        f"Timeout waiting for job {job} completion after {_minutes(DEVICE_JOB_WAIT)}. "
                        "It may still be running on the device; check its Task Manager.")
                time.sleep(JOB_POLL_INTERVAL)
        finally:
            _report_progress(None)

    device.syncjob = syncjob


def _replace_perform_reboot(labels: dict, estimate: int | None, reboot_times: dict) -> None:
    """Reboot and wait for the device to come back, reporting it as a progress stage.

    Takes the place of pan-os-upgrade's perform_reboot, which tries 30 times a
    minute apart. This waits up to REBOOT_WAIT, checks every
    REBOOT_CHECK_INTERVAL seconds (logging each check for the first
    REBOOT_LOG_EACH_CHECK_FOR, then every REBOOT_QUIET_LOG_EVERY), and
    records how long the reboot took so the
    app can estimate the next one.
    """
    import http.client

    from pan.xapi import PanXapiError
    from panos.errors import PanDeviceError
    from pan_os_upgrade.components import upgrade

    def perform_reboot(hostname, settings_file, settings_file_path, target_device, target_version,
                       initial_sleep_duration=None):
        label = labels.get(id(target_device), hostname)
        logging.info(f"{hostname}: Rebooting the target device.")
        target_device.op("<request><restart><system/></restart></request>", cmd_xml=False)
        start = time.monotonic()
        state = {"stage": "reboot", "label": label, "type": "Reboot", "status": "rebooting",
                 "percent": None, "started": time.time(), "expected": estimate, "attempt": 0}
        _report_progress(state)
        try:
            time.sleep(REBOOT_FIRST_CHECK)
            attempt = 0
            quiet, last_log = False, 0.0
            while True:
                attempt += 1
                try:
                    target_device.refresh_system_info()
                except (PanXapiError, PanDeviceError, OSError, http.client.HTTPException) as exc:
                    elapsed = time.monotonic() - start
                    if elapsed >= REBOOT_WAIT:
                        logging.error(f"{hostname}: Not back {_minutes(elapsed)} after the reboot, so the app "
                                      "stopped waiting. It may still be starting up; check the device directly.")
                        sys.exit(1)
                    if elapsed < REBOOT_LOG_EACH_CHECK_FOR:
                        logging.warning(f"{hostname}: Not back yet (check {attempt}, {_minutes(elapsed)} so far, "
                                        f"waiting up to {REBOOT_WAIT // 60} minutes): {exc}")
                    elif not quiet:
                        quiet, last_log = True, elapsed
                        logging.warning(
                            f"{hostname}: Still not back after {_minutes(elapsed)} (check {attempt}): {exc}. "
                            f"Still checking every {REBOOT_CHECK_INTERVAL} seconds; from now on this is logged "
                            f"every {REBOOT_QUIET_LOG_EVERY // 60} minutes.")
                    elif elapsed - last_log >= REBOOT_QUIET_LOG_EVERY:
                        last_log = elapsed
                        logging.warning(f"{hostname}: Still not back after {_minutes(elapsed)} "
                                        f"(check {attempt}, waiting up to {REBOOT_WAIT // 60} minutes): {exc}")
                    _report_progress({**state, "attempt": attempt})
                    time.sleep(REBOOT_CHECK_INTERVAL)
                    continue
                took = time.monotonic() - start
                logging.info(f"{hostname}: Current device version: {target_device.version}")
                if target_device.version != target_version:
                    logging.error(f"{hostname}: Device rebooted but not to the target version.")
                    sys.exit(1)
                reboot_times[label] = int(took)
                logging.info(f"{hostname}: Device rebooted to the target version successfully "
                             f"after {_minutes(took)}.")
                return
        finally:
            _report_progress(None)

    upgrade.perform_reboot = perform_reboot


def _minutes(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60}m{seconds % 60:02d}s"


def _build(spec: dict):
    from panos.firewall import Firewall
    from panos.panorama import Panorama

    # The API timeout for each call. Waits for device jobs have their own
    # deadline (DEVICE_JOB_WAIT), so a call never hangs that long.
    timeout = spec.get("timeout", 120)
    if spec["device_type"] == "panorama":
        device = Panorama(spec["hostname"], spec["username"], spec["password"], port=spec.get("port", 443))
        panorama = None
    elif spec.get("serial"):
        panorama = Panorama(spec["hostname"], spec["username"], spec["password"], port=spec.get("port", 443))
        panorama.timeout = timeout
        device = Firewall(serial=spec["serial"])
        panorama.add(device)
    else:
        panorama = None
        device = Firewall(spec["hostname"], spec["username"], spec["password"], port=spec.get("port", 443))
    device.timeout = timeout
    return device, panorama


def _find_peer(spec: dict, device, panorama):
    """Return the HA peer to upgrade with the device, or None when HA is off."""
    from panos.firewall import Firewall
    from panos.panorama import Panorama
    from pan_os_upgrade.components.utilities import flatten_xml_to_dict

    ha = flatten_xml_to_dict(device.op("show high-availability state"))["result"]
    if ha.get("enabled") != "yes":
        return None
    peer_info = ha.get("peer-info") if spec["device_type"] == "panorama" else ha.get("group", {}).get("peer-info", {})
    peer_info = peer_info or {}

    if panorama is not None:
        serial = spec.get("peer_serial")
        if not serial:
            raise RuntimeError(
                "This firewall is in an HA pair, but its peer's serial number is unknown. "
                "Import the firewalls from Panorama again so the peer's serial is saved."
            )
        peer = Firewall(serial=serial)
        panorama.add(peer)
    else:
        address = spec.get("peer_hostname")
        for field in ("mgmt-ip", "mgmt-ipv6", "ha1-ipaddr"):
            if not address and peer_info.get(field):
                address = peer_info[field].split("/")[0]
        if not address:
            raise RuntimeError("This device is in an HA pair, but its peer's management address is unknown. "
                               "Enter it as the HA peer address on the device.")
        cls = Panorama if spec["device_type"] == "panorama" else Firewall
        peer = cls(address, spec["username"], spec["password"], port=spec.get("port", 443))
    peer.timeout = device.timeout
    logging.info(f"HA is enabled; the peer ({getattr(peer, 'serial', None) or peer.hostname}) "
                 "is upgraded in the same run, passive member first.")
    return peer


def _label(device) -> str:
    return device.serial if device.hostname is None else device.hostname


def run(spec: dict) -> dict:
    from dynaconf import Dynaconf
    from pan_os_upgrade.components.device import common_setup
    from pan_os_upgrade.components.upgrade import upgrade_firewall, upgrade_panorama

    dry_run = bool(spec["dry_run"])
    settings_path = Path.cwd() / "settings.yaml"
    settings = Dynaconf(settings_files=[str(settings_path)]) if settings_path.exists() else Dynaconf()
    common_setup(settings_file=settings, settings_file_path=settings_path)
    _patch_pan_os_upgrade(dry_run)

    device, panorama = _build(spec)
    devices = [device]
    peer = _find_peer(spec, device, panorama)
    if peer is not None:
        devices.append(peer)
    labels = {}
    for d in devices:
        _allow_offline_software_list(d)
        # The app's name for the device, for the live progress line
        labels[id(d)] = (spec.get("name") if d is device else spec.get("peer_name")) or _label(d)
        _watch_device_jobs(d, labels[id(d)])
    reboot_times: dict[str, int] = {}
    _replace_perform_reboot(labels, spec.get("reboot_estimate"), reboot_times)

    upgrade = upgrade_panorama if spec["device_type"] == "panorama" else upgrade_firewall
    target_arg = "panorama" if spec["device_type"] == "panorama" else "firewall"
    revisit: list = []
    revisit_lock = Lock()
    outcomes: dict[str, dict] = {}

    def run_round(targets, last_round: bool = False) -> None:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {
                pool.submit(
                    upgrade,
                    dry_run=dry_run,
                    settings_file=settings,
                    settings_file_path=settings_path,
                    target_devices_to_revisit=revisit,
                    target_devices_to_revisit_lock=revisit_lock,
                    target_version=spec["target_version"],
                    **{target_arg: target},
                ): target
                for target in targets
            }
            for future in as_completed(futures):
                target = futures[future]
                name = _label(target)
                try:
                    future.result()
                    with revisit_lock:
                        waiting = target in revisit and not last_round
                    if waiting and dry_run:
                        outcomes[name] = {"ok": True, "detail": "Active HA member: a real run upgrades it "
                                                                "after its peer"}
                    elif not waiting:
                        outcomes[name] = {"ok": True, "detail": "Finished"}
                except SystemExit as exc:
                    ok = exc.code in (0, None)
                    outcomes[name] = {"ok": ok, "detail": "Dry run complete" if ok and dry_run else
                                      ("Finished" if ok else "Stopped by pan-os-upgrade; see the console")}
                except Exception as exc:
                    logging.error(f"{name}: {exc.__class__.__name__}: {exc}")
                    outcomes[name] = {"ok": False, "detail": f"{exc.__class__.__name__}: {exc}"}

    run_round(devices)
    if revisit and not dry_run:
        # Active members that matched their peer's version go last. They stay on
        # the revisit list during this round, so pan-os-upgrade waits for HA sync.
        logging.info("Upgrading the active HA member now that its peer is done.")
        run_round(list(revisit), last_round=True)
        revisit.clear()

    ok = bool(outcomes) and all(o["ok"] for o in outcomes.values())
    return {"ok": ok, "dry_run": dry_run, "devices": outcomes, "reboot_seconds": reboot_times}


def main() -> int:
    spec = json.loads(sys.stdin.read())
    try:
        result = run(spec)
    except BaseException as exc:  # report every failure, including sys.exit from setup
        if isinstance(exc, SystemExit) and exc.code in (0, None):
            result = {"ok": True, "dry_run": bool(spec.get("dry_run")), "devices": {}}
        else:
            detail = f"exit code {exc.code}" if isinstance(exc, SystemExit) else f"{exc.__class__.__name__}: {exc}"
            if not logging.getLogger().handlers:
                logging.basicConfig(level=logging.INFO, format="%(message)s")
            logging.error(f"The upgrade stopped: {detail}")
            result = {"ok": False, "dry_run": bool(spec.get("dry_run")), "devices": {}, "error": detail}
    sys.stdout.flush()
    sys.stderr.flush()
    print(f"{RESULT_MARKER} {json.dumps(result)}", flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
