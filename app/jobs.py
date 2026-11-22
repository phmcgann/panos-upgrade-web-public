"""Background jobs: readiness checks, and upgrades or dry runs.

Jobs run in a small thread pool inside the app. Each job appends to its log
in the database as it goes, which the web UI polls to show live output.
Upgrades hand the device work to pan-os-upgrade in a separate process (see
upgrade_runner) and stream its console output into the job log.
"""

import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from sqlalchemy import select, update

from . import assurance, compare, panorama_checks, panos_client, progress
from .upgrade_runner import PROGRESS_MARKER, RESULT_MARKER
from .crypto import CredentialCipher
from .inventory import TargetError, target_for
from .models import JOB_ACTIVE_STATES, Device, Job, Snapshot, utcnow

VERDICT_TO_STATUS = {
    assurance.READY: "passed",
    assurance.READY_WITH_WARNINGS: "warnings",
    assurance.NOT_READY: "failed",
}
ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
PROJECT_ROOT = Path(__file__).resolve().parent.parent
UPGRADE_COMMAND = [sys.executable, "-m", "app.upgrade_runner"]
# After pan-os-upgrade reports the reboot is done, how long to keep trying to reconnect
RECONNECT_ATTEMPTS, RECONNECT_WAIT = 10, 30
VERDICT_SUMMARY = {
    assurance.READY: "Ready to upgrade",
    assurance.READY_WITH_WARNINGS: "Ready, with warnings to review",
    assurance.NOT_READY: "Not ready: fix the failed checks first",
}


class JobRunner:
    def __init__(self, sessionmaker, cipher: CredentialCipher, max_workers: int = 4, timeout: int = 120,
                 runs_dir: Path | None = None, upgrade_timeout: int = 4 * 60 * 60):
        self._sessionmaker = sessionmaker
        self._cipher = cipher
        self._timeout = timeout
        self._runs_dir = Path(runs_dir or "runs")
        self._upgrade_timeout = upgrade_timeout
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="job")
        self._futures: list[Future] = []
        self._lock = threading.Lock()

    def mark_interrupted(self) -> None:
        """Jobs that were queued or running when the app stopped will never finish."""
        with self._sessionmaker() as db:
            db.execute(
                update(Job)
                .where(Job.status.in_(JOB_ACTIVE_STATES))
                .values(status="interrupted", summary="The app restarted before this job finished.",
                        finished_at=utcnow())
            )
            db.commit()

    def create_readiness_job(self, db, device: Device, options: dict, started_by: str | None = None) -> Job:
        return self._create_job(db, device, "readiness", options, started_by)

    def create_upgrade_job(self, db, device: Device, target_version: str, dry_run: bool,
                           retry_of: int | None = None, started_by: str | None = None) -> Job:
        options = {"target_version": target_version, "dry_run": dry_run}
        if retry_of:
            options["retry_of"] = retry_of
        return self._create_job(db, device, "upgrade", options, started_by)

    def run_dir(self, job_id: int) -> Path:
        return self._runs_dir / f"job-{job_id}"

    def _create_job(self, db, device: Device, kind: str, options: dict, started_by: str | None = None) -> Job:
        job = Job(
            started_by=started_by,
            kind=kind,
            device_id=device.id,
            client_id=device.client_id,
            device_name=device.name,
            options=options,
            summary="Waiting to start",
        )
        db.add(job)
        db.flush()
        return job

    def submit(self, job_id: int) -> None:
        future = self._executor.submit(self._run, job_id)
        with self._lock:
            self._futures = [f for f in self._futures if not f.done()] + [future]

    def wait(self, timeout: float = 30) -> None:
        """Block until submitted jobs finish (used by tests)."""
        with self._lock:
            futures = list(self._futures)
        for future in futures:
            future.result(timeout=timeout)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    # ---- running a job -------------------------------------------------

    def _run(self, job_id: int) -> None:
        with self._sessionmaker() as db:
            job = db.get(Job, job_id)
            if job is None or job.status != "queued":
                return
            job.status = "running"
            job.started_at = utcnow()
            job.summary = "Running"
            db.commit()

            def log(line: str) -> None:
                stamp = datetime.now().strftime("%H:%M:%S")
                job.log = (job.log or "") + f"{stamp}  {line}\n"
                db.commit()

            try:
                if job.kind == "readiness":
                    self._run_readiness(db, job, log)
                elif job.kind == "upgrade":
                    self._run_upgrade(db, job, log)
                else:
                    raise ValueError(f"Unknown job type {job.kind}")
            except TargetError as exc:
                job.status, job.summary = "error", str(exc)
                log(f"Cannot start: {exc}")
            except Exception as exc:
                job.status, job.summary = "error", panos_client.friendly_error(exc)
                log(f"Stopped with an error: {exc.__class__.__name__}: {exc}")
            finally:
                job.finished_at = utcnow()
                if job.kind == "upgrade" and job.result:
                    job.result = progress.finish(job)
                db.commit()

    def _run_readiness(self, db, job: Job, log) -> None:
        device = db.get(Device, job.device_id) if job.device_id else None
        if device is None:
            raise TargetError("The device was deleted.")
        target = target_for(device, self._cipher)
        route = f"through {device.panorama.name}" if target.serial else f"at {target.hostname}"
        log(f"Connecting to {device.name} {route}")
        node = panos_client.build_device(target, self._timeout)
        info = node.show_system_info().get("system", {})
        sw_version = info.get("sw-version")
        log(f"Connected: {info.get('model')} running PAN-OS {sw_version}, serial {info.get('serial')}")
        if job.options.get("target_version"):
            log(f"Target version: {job.options['target_version']}")

        if device.is_panorama:
            report = panorama_checks.run_panorama_readiness(node, job.options, log)
        else:
            device_facts = {"ha_state": device.ha_state, "sw_version": sw_version}
            report = assurance.run_readiness(node, device_facts, job.options, log)

        snapshot_id = None
        if report.snapshot:
            snapshot = Snapshot(
                device_id=device.id, job_id=job.id, sw_version=sw_version,
                data=report.snapshot, errors=report.snapshot_errors,
            )
            db.add(snapshot)
            db.flush()
            snapshot_id = snapshot.id

        verdict = report.verdict
        counts = report.counts()
        job.result = {
            "verdict": verdict,
            "counts": counts,
            "checks": report.checks,
            "sw_version": sw_version,
            "snapshot_id": snapshot_id,
            "snapshot_areas": {area: assurance.summarize(area, data) for area, data in report.snapshot.items()},
            "snapshot_errors": report.snapshot_errors,
        }
        job.status = VERDICT_TO_STATUS[verdict]
        job.summary = VERDICT_SUMMARY[verdict]
        device.readiness_status = verdict
        device.readiness_job_id = job.id
        if sw_version:
            device.sw_version = sw_version
        device.model = info.get("model") or device.model
        log(
            f"Done. {counts['pass']} passed, {counts['fail']} failed, {counts['warn']} warnings, "
            f"{counts['error']} errors, {counts['skipped']} skipped. {job.summary}."
        )


    # ---- upgrades ------------------------------------------------------

    def _connect(self, device: Device, log):
        target = target_for(device, self._cipher)
        route = f"through {device.panorama.name}" if target.serial else f"at {target.hostname}"
        log(f"Connecting to {device.name} {route}")
        node = panos_client.build_device(target, self._timeout)
        info = node.show_system_info().get("system", {})
        log(f"Connected: {info.get('model')} running PAN-OS {info.get('sw-version')}, serial {info.get('serial')}")
        return target, node, info

    def _save_snapshot(self, db, device: Device, job: Job, sw_version, data: dict, errors: dict) -> Snapshot:
        snapshot = Snapshot(device_id=device.id, job_id=job.id, sw_version=sw_version, data=data, errors=errors)
        db.add(snapshot)
        db.flush()
        return snapshot

    def _run_upgrade(self, db, job: Job, log) -> None:
        device = db.get(Device, job.device_id) if job.device_id else None
        if device is None:
            raise TargetError("The device was deleted.")
        version = job.options["target_version"]
        dry_run = bool(job.options.get("dry_run"))
        steps = 2 if dry_run else 3
        result = {"dry_run": dry_run, "target_version": version}

        def save(**changes):
            result.update(changes)
            job.result = dict(result)

        def stage(name, percent=0):
            # How far along the overall progress bar is
            progress.advance(result, dry_run, name, percent)
            save()

        seconds, basis = progress.estimates(db, device, dry_run)
        save(estimates=seconds, estimate_basis=basis)
        stage("checks")

        log(f"{'Dry run' if dry_run else 'Upgrade'} of {device.name} to PAN-OS {version}")
        target, node, info = self._connect(device, log)
        from_version = info.get("sw-version")
        save(from_version=from_version)
        if from_version:
            device.sw_version = from_version
        if info.get("model") and info["model"] != device.model:
            device.model = info["model"]
            seconds, basis = progress.estimates(db, device, dry_run)
            save(estimates=seconds, estimate_basis=basis)
        if not dry_run and from_version == version:
            before = self._retry_snapshot(db, job, version)
            if before is None:
                job.status, job.summary = "passed", f"Already running PAN-OS {version}; nothing to do."
                log(job.summary)
                return
            # A retry after the install and reboot went through: only the checks are left
            log(f"{device.name} already runs PAN-OS {version}, so this retry skips the install and reboot "
                f"and compares the device with the snapshot taken before job #{job.options['retry_of']}.")
            save(before_snapshot_id=before.id, from_version=before.sw_version, post_checks_only=True)
            stage("post")
            self._post_checks(db, job, device, before, True, save, stage, log)
            return

        # Step 1: our readiness checks, and the "before" snapshot
        log(f"Step 1 of {steps}: readiness checks and a snapshot of the current state")
        if device.is_panorama:
            report = panorama_checks.run_panorama_readiness(node, job.options, log)
        else:
            facts = {"ha_state": device.ha_state, "sw_version": from_version}
            report = assurance.run_readiness(node, facts, job.options, log)
        before = self._save_snapshot(db, device, job, from_version, report.snapshot, report.snapshot_errors)
        verdict = report.verdict
        device.readiness_status, device.readiness_job_id = verdict, job.id
        save(readiness={"verdict": verdict, "counts": report.counts(), "checks": report.checks},
             before_snapshot_id=before.id,
             snapshot_areas={a: assurance.summarize(a, d) for a, d in report.snapshot.items()},
             snapshot_errors=report.snapshot_errors)
        if verdict == assurance.NOT_READY:
            job.status = "failed"
            job.summary = "Stopped before changing anything: fix the failed readiness checks first."
            log(job.summary)
            return
        if dry_run:
            stage("prepare")

        # Step 2: pan-os-upgrade does the download, backup, install and reboot
        what = "download the image and back up the configuration" if dry_run else "install and reboot"
        log(f"Step 2 of {steps}: pan-os-upgrade will {what}")
        peer = None
        if device.ha_peer_serial:
            peer = db.scalars(select(Device).where(Device.client_id == device.client_id,
                                                   Device.serial == device.ha_peer_serial)).first()
        spec = {
            "device_type": device.device_type,
            "hostname": target.hostname,
            "port": target.port,
            "username": target.username,
            "password": target.password,
            "name": device.name,
            "peer_name": peer.name if peer else None,
            "serial": target.serial,
            "peer_serial": device.ha_peer_serial,
            "peer_hostname": device.ha_peer_hostname,
            "target_version": version,
            "dry_run": dry_run,
            "timeout": self._timeout,
        }
        run_dir = self.run_dir(job.id)

        live = {}

        def on_progress(state):
            # Live state of a device job (an install or reboot), for the progress bars
            if state:
                progress.live_started(result, dry_run, state)
            elif live.get("state"):
                progress.live_finished(result, dry_run, live["state"])
            live["state"] = state
            job.result = {**result, "progress": state}
            db.commit()

        if not dry_run:
            spec["reboot_estimate"] = result["estimates"]["reboot"]
            log(f"Expect about {_minutes(sum(result['estimates'].values()))} in all, including a reboot of "
                f"about {_minutes(spec['reboot_estimate'])} (based on {result['estimate_basis']}).")
        outcome = self._run_pan_os_upgrade(spec, run_dir, log, on_progress)
        save(upgrade=outcome, files=_list_files(run_dir))
        rebooted = bool(outcome.get("reboot_seconds"))
        if not outcome.get("ok") and not (rebooted and not dry_run):
            job.status = "failed"
            job.summary = "pan-os-upgrade stopped before finishing. The console shows why."
            log(job.summary)
            if not dry_run:
                self._refresh_version(device, log)
            return
        if not outcome.get("ok"):
            # The device is already upgraded, so its state still needs checking
            log("pan-os-upgrade reported an error after the reboot. Checking the device anyway.")
        if dry_run:
            job.status = "passed"
            job.summary = f"Dry run passed: PAN-OS {version} is on the device and the configuration is backed up."
            log(job.summary)
            return

        self._post_checks(db, job, device, before, outcome.get("ok"), save, stage, log)

    def _post_checks(self, db, job: Job, device: Device, before: Snapshot, pan_os_upgrade_ok: bool,
                     save, stage, log) -> None:
        version = job.options["target_version"]
        # Step 3: confirm the version, then compare the state with the "before" snapshot
        stage("post", 70)
        log(f"Step 3 of 3: checking {device.name} after the upgrade")
        node, info = self._reconnect(device, log)
        stage("post", 75)
        new_version = info.get("sw-version")
        device.sw_version = new_version or device.sw_version
        save(to_version=new_version)
        if new_version != version:
            job.status = "failed"
            job.summary = f"The device is running PAN-OS {new_version}, not {version}."
            log(job.summary)
            return
        if device.is_panorama:
            after_data, after_errors = panorama_checks.take_panorama_snapshot(node, log)
        else:
            after_data, after_errors = assurance.take_state_snapshot(node, log)
        after = self._save_snapshot(db, device, job, new_version, after_data, after_errors)
        stage("post", 95)
        comparison = compare.compare_snapshots(before.data, after_data, before.errors, after_errors)
        save(after_snapshot_id=after.id, comparison=comparison)
        for area in comparison["areas"]:
            log(f"  {area['label']}: {area['status'].upper()} ({area['summary']})")
        counts = comparison["counts"]
        if comparison["verdict"] == compare.FAIL:
            job.status = "failed"
            job.summary = (f"Upgraded to PAN-OS {version}, but the before/after comparison FAILED "
                           f"in {_plural(counts['fail'], 'area')}. Review the differences.")
        elif counts["warn"]:
            job.status = "warnings"
            job.summary = (f"Upgraded to PAN-OS {version}. Comparison PASSED, "
                           f"with {_plural(counts['warn'], 'warning')} to review.")
        else:
            job.status = "passed"
            job.summary = f"Upgraded to PAN-OS {version}. Before/after comparison PASSED."
        if not pan_os_upgrade_ok and job.status != "failed":
            job.status = "warnings"
            job.summary += " pan-os-upgrade reported an error after the reboot; the console shows it."
        log(job.summary)

    def _refresh_version(self, device: Device, log) -> None:
        """After a failed upgrade, record what the device runs now, if it answers."""
        try:
            _, _, info = self._connect(device, log)
        except Exception as exc:
            log(f"Could not check {device.name}'s version: {panos_client.friendly_error(exc)}")
            return
        device.sw_version = info.get("sw-version") or device.sw_version

    @staticmethod
    def _retry_snapshot(db, job: Job, version: str) -> Snapshot | None:
        """The "before" snapshot of the upgrade this job retries, if it was taken on an older version."""
        original = db.get(Job, job.options.get("retry_of") or 0)
        snapshot_id = ((original.result or {}).get("before_snapshot_id") if original else None)
        before = db.get(Snapshot, snapshot_id) if snapshot_id else None
        if before is None or before.device_id != job.device_id or before.sw_version == version:
            return None
        return before

    def _reconnect(self, device: Device, log):
        last_error = None
        for attempt in range(1, RECONNECT_ATTEMPTS + 1):
            try:
                _, node, info = self._connect(device, log)
                return node, info
            except Exception as exc:
                last_error = exc
                log(f"Not reachable yet (attempt {attempt}/{RECONNECT_ATTEMPTS}): {panos_client.friendly_error(exc)}")
                time.sleep(RECONNECT_WAIT)
        raise last_error

    def _run_pan_os_upgrade(self, spec: dict, run_dir: Path, log, progress=lambda state: None) -> dict:
        run_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONPATH=str(PROJECT_ROOT))
        process = subprocess.Popen(
            UPGRADE_COMMAND, cwd=run_dir, env=env, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        timed_out = threading.Event()

        def kill():
            timed_out.set()
            process.kill()

        timer = threading.Timer(self._upgrade_timeout, kill)
        timer.daemon = True
        timer.start()
        result = None
        try:
            process.stdin.write(json.dumps(spec))
            process.stdin.close()
            for line in process.stdout:
                line = ANSI_ESCAPE.sub("", line.rstrip())
                if line.startswith(RESULT_MARKER):
                    result = json.loads(line[len(RESULT_MARKER):])
                elif line.startswith(PROGRESS_MARKER):
                    try:
                        progress(json.loads(line[len(PROGRESS_MARKER):]))
                    except ValueError:
                        pass
                elif line.strip():
                    log(f"  | {line}")
            process.wait()
        finally:
            timer.cancel()
        if timed_out.is_set():
            return {"ok": False, "error": f"Stopped after {self._upgrade_timeout // 60} minutes without finishing."}
        if result is None:
            return {"ok": False, "error": f"pan-os-upgrade exited (code {process.returncode}) without a result."}
        return result


def _minutes(seconds: int) -> str:
    minutes = round(seconds / 60)
    return "1 minute" if minutes <= 1 else f"{minutes} minutes"


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _list_files(run_dir: Path) -> list[str]:
    """Reports, snapshots and backups pan-os-upgrade wrote, relative to the run folder."""
    if not run_dir.exists():
        return []
    return sorted(str(p.relative_to(run_dir)) for p in run_dir.rglob("*") if p.is_file())


def latest_jobs(db, client_id: int | None = None, limit: int = 100) -> list[Job]:
    query = select(Job).order_by(Job.id.desc()).limit(limit)
    if client_id is not None:
        query = query.where(Job.client_id == client_id)
    return list(db.scalars(query))
