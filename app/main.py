"""Web UI and API for managing upgrade targets."""

import hashlib
import json
import logging
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from . import assurance, backup, panos_client, progress, report_pdf, upgrade_rules
from . import users as accounts
from .config import Settings, load_settings
from .crypto import CredentialCipher, derive_key
from .db import init_db, make_engine, make_sessionmaker
from .inventory import TargetError, target_for
from .jobs import JobRunner, latest_jobs
from .models import (CONNECTION_MODES, DEVICE_TYPES, JOB_ACTIVE_STATES, USER_ROLES, AuditEvent, Client, Device, Job,
                     Snapshot, User, utcnow)
from .security import LoginThrottle, add_security_headers

BASE_DIR = Path(__file__).parent
log = logging.getLogger("panos_upgrade_web")


class NotLoggedIn(Exception):
    pass


class PasswordChangeNeeded(Exception):
    pass


def _can_skip_install(job: Job | None) -> bool:
    """Whether a retry of this job can run only the post-upgrade checks, if the device is already upgraded."""
    return bool(job and job.kind == "upgrade" and not (job.options or {}).get("dry_run")
                and (job.result or {}).get("before_snapshot_id"))


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    engine = make_engine(settings.database_url)
    init_db(engine)
    SessionLocal = make_sessionmaker(engine)
    with SessionLocal() as db:
        accounts.ensure_first_admin(db, settings.admin_username, settings.admin_password)
    cipher = CredentialCipher(settings.secret_key)
    templates = Jinja2Templates(directory=BASE_DIR / "templates")
    templates.env.filters["iso"] = lambda dt: dt.isoformat() + "Z" if dt else ""
    # A brand pack may carry its own web files (app/brand/<name>/web: logos, icon, theme.css loaded
    # after style.css, fonts). Without them the pages use the default brand in static/.
    brand_web = report_pdf.BRAND_DIR / report_pdf.DEFAULT_BRAND / "web"
    # Changes whenever a stylesheet, script or brand file changes, so browsers fetch the new one
    web_files = [p for d in (BASE_DIR / "static", brand_web) for p in sorted(d.rglob("*")) if p.is_file()]
    templates.env.globals["STATIC_VERSION"] = hashlib.sha256(b"".join(p.read_bytes() for p in web_files)).hexdigest()[:10]
    templates.env.globals["BRAND_COMPANY"] = report_pdf.load_brand()["company"]
    templates.env.globals["BRAND_WEB"] = brand_web.is_dir()
    templates.env.globals["CHECK_LABELS"] = {c.key: c.label for c in assurance.READINESS_CHECKS}
    templates.env.globals["SNAPSHOT_AREAS"] = assurance.SNAPSHOT_AREAS | {
        "managed_devices": "Managed firewalls", "system": "System info",
    }

    app = FastAPI(title="PAN-OS Upgrade Web", docs_url="/api/docs", redoc_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=derive_key(settings.secret_key, "sessions").hex(),
        session_cookie="panos_upgrade_session",
        max_age=12 * 60 * 60,
        same_site="lax",
        https_only=settings.secure_cookies,
    )
    app.middleware("http")(add_security_headers)
    app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
    if brand_web.is_dir():
        app.mount("/brand", StaticFiles(directory=brand_web), name="brand")
    app.state.settings = settings
    runner = JobRunner(SessionLocal, cipher, max_workers=settings.max_concurrent_jobs,
                       timeout=settings.job_timeout, runs_dir=settings.runs_dir,
                       upgrade_timeout=settings.upgrade_timeout)
    runner.mark_interrupted()
    app.state.runner = runner
    app.router.add_event_handler("shutdown", runner.shutdown)
    app.state.sessionmaker = SessionLocal
    throttle = LoginThrottle(settings.login_max_failures, settings.login_lockout_seconds)
    backups = backup.BackupScheduler(settings, log=log.warning)
    app.state.backups = backups
    app.router.add_event_handler("startup", backups.start)
    app.router.add_event_handler("shutdown", backups.stop)

    # ---- helpers -------------------------------------------------------

    def get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def current_user(request: Request) -> User | None:
        """The logged-in user, if the session is still valid (account active, password unchanged)."""
        user_id = request.session.get("uid")
        if not user_id:
            return None
        with SessionLocal() as db:
            user = db.get(User, user_id)
        if user is None or not user.active or request.session.get("token") != accounts.session_token(user):
            return None
        return user

    def require_login(request: Request) -> User:
        user = current_user(request)
        if user is None:
            raise NotLoggedIn()
        request.state.user = user
        if user.must_change_password and request.url.path not in ("/account", "/account/password", "/account/name"):
            raise PasswordChangeNeeded()
        return user

    def require_admin(user: User = Depends(require_login)) -> User:
        if not user.is_admin:
            raise HTTPException(403, "Only admins can do that.")
        return user

    @app.exception_handler(NotLoggedIn)
    async def _redirect_to_login(request: Request, _exc: NotLoggedIn):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "Not logged in"}, status_code=401)
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(PasswordChangeNeeded)
    async def _redirect_to_account(request: Request, _exc: PasswordChangeNeeded):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "Choose a new password first"}, status_code=403)
        return RedirectResponse("/account", status_code=303)

    def client_address(request: Request) -> str | None:
        return request.client.host if request.client else None

    def record(db: Session, request: Request, action: str, target: str = "", detail: str = "") -> None:
        """Add an audit event for the logged-in user; the caller commits."""
        accounts.audit(db, getattr(request.state, "user", None), action, target, detail, client_address(request))

    def credentials_note(password: str | None, cleared: bool) -> str:
        return "password cleared" if cleared else "password changed" if password else ""

    def flash(request: Request, message: str, kind: str = "info") -> None:
        request.session.setdefault("flash", []).append({"kind": kind, "message": message})

    def render(request: Request, name: str, **context):
        context["flashes"] = request.session.pop("flash", [])
        context["user"] = getattr(request.state, "user", None)
        return templates.TemplateResponse(request, name, context)

    def redirect(url: str) -> RedirectResponse:
        return RedirectResponse(url, status_code=303)

    def get_client(db: Session, client_id: int) -> Client:
        client = db.get(Client, client_id)
        if client is None:
            raise HTTPException(404, "Client not found")
        return client

    def get_device(db: Session, device_id: int) -> Device:
        device = db.get(Device, device_id)
        if device is None:
            raise HTTPException(404, "Device not found")
        return device

    def device_dict(device: Device) -> dict:
        return {
            "id": device.id,
            "client_id": device.client_id,
            "name": device.name,
            "device_type": device.device_type,
            "hostname": device.hostname,
            "port": device.port,
            "connection_mode": device.connection_mode,
            "panorama_id": device.panorama_id,
            "serial": device.serial,
            "ha_peer_hostname": device.ha_peer_hostname,
            "has_own_credentials": bool(device.username and device.password_enc),
            "model": device.model,
            "sw_version": device.sw_version,
            "ha_state": device.ha_state,
            "ha_peer_serial": device.ha_peer_serial,
            "last_status": device.last_status,
            "last_message": device.last_message,
            "last_checked_at": device.last_checked_at.isoformat() if device.last_checked_at else None,
            "readiness_status": device.readiness_status,
            "readiness_job_id": device.readiness_job_id,
        }

    def clean(value: str | None) -> str | None:
        value = (value or "").strip()
        return value or None

    def apply_password(obj, attr: str, password: str | None, clear: bool) -> None:
        if clear:
            setattr(obj, attr, None)
        elif password:
            setattr(obj, attr, cipher.encrypt(password))

    # ---- auth ----------------------------------------------------------

    @app.get("/healthz")
    def healthz(db: Session = Depends(get_db)):
        # active_jobs lets an update script wait until no job is queued or running
        active = db.scalar(select(func.count()).select_from(Job).where(Job.status.in_(JOB_ACTIVE_STATES)))
        return {"status": "ok", "active_jobs": active}

    @app.get("/login")
    def login_form(request: Request):
        return render(request, "login.html")

    @app.post("/login")
    def login(request: Request, username: str = Form(...), password: str = Form(...),
              db: Session = Depends(get_db)):
        address = client_address(request) or "unknown"
        typed = accounts.normalize_username(username)[:100]
        wait = throttle.wait_seconds(address)
        if wait:
            accounts.audit(db, typed, "login.locked", address=address)
            db.commit()
            flash(request, f"Too many failed logins. Try again in {-(-wait // 60)} minute"
                           f"{'' if wait <= 60 else 's'}.", "error")
            return redirect("/login")
        user = accounts.authenticate(db, username, password)
        if user is None:
            throttle.failed(address)
            log.warning("Failed login for %r from %s", typed, address)
            accounts.audit(db, typed, "login.failed", address=address)
            db.commit()
            flash(request, "Wrong username or password.", "error")
            return redirect("/login")
        throttle.succeeded(address)
        user.last_login_at = utcnow()
        accounts.audit(db, user, "login", address=address)
        db.commit()
        request.session.clear()
        request.session.update(uid=user.id, token=accounts.session_token(user))
        return redirect("/account" if user.must_change_password else "/")

    @app.post("/logout")
    def logout(request: Request, db: Session = Depends(get_db)):
        user = current_user(request)
        if user:
            accounts.audit(db, user, "logout", address=client_address(request))
            db.commit()
        request.session.clear()
        return redirect("/login")

    # ---- own account ---------------------------------------------------

    @app.get("/account")
    def account(request: Request, user=Depends(require_login)):
        return render(request, "account.html")

    @app.post("/account/name")
    def account_name(request: Request, full_name: str = Form(""), user=Depends(require_login),
                     db: Session = Depends(get_db)):
        me = db.get(User, user.id)
        if me.full_name != full_name.strip():
            me.full_name = full_name.strip()
            record(db, request, "user.updated", me.username, "own name")
            db.commit()
        flash(request, "Saved.")
        return redirect("/account")

    @app.post("/account/password")
    def account_password(request: Request, current_password: str = Form(...), new_password: str = Form(...),
                         confirm_password: str = Form(...), user=Depends(require_login),
                         db: Session = Depends(get_db)):
        me = db.get(User, user.id)
        problem = (None if accounts.verify_password(current_password, me.password_hash)
                   else "Your current password is wrong.")
        problem = problem or accounts.password_problem(new_password)
        if not problem and new_password != confirm_password:
            problem = "The new passwords don't match."
        if not problem and new_password == current_password:
            problem = "Choose a password different from the current one."
        if problem:
            flash(request, problem, "error")
            return redirect("/account")
        me.password_hash = accounts.hash_password(new_password)
        me.must_change_password = False
        record(db, request, "account.password_changed", me.username)
        db.commit()
        # Other sessions of this user end; this one carries on
        request.session["token"] = accounts.session_token(me)
        flash(request, "Password changed.")
        return redirect("/")

    # ---- users (admins) --------------------------------------------------

    def get_user(db: Session, user_id: int) -> User:
        found = db.get(User, user_id)
        if found is None:
            raise HTTPException(404, "User not found")
        return found

    @app.get("/users")
    def user_list(request: Request, admin=Depends(require_admin), db: Session = Depends(get_db)):
        people = db.scalars(select(User).order_by(User.active.desc(), User.username)).all()
        return render(request, "users.html", people=people)

    @app.get("/users/new")
    def user_new(request: Request, admin=Depends(require_admin)):
        return render(request, "user_form.html", person=None, roles=USER_ROLES)

    @app.post("/users")
    def user_create(request: Request, username: str = Form(...), full_name: str = Form(""),
                    role: str = Form("engineer"), password: str = Form(...),
                    admin=Depends(require_admin), db: Session = Depends(get_db)):
        name = accounts.normalize_username(username)
        problem = accounts.username_problem(name) or accounts.role_problem(role) or accounts.password_problem(password)
        if not problem and db.scalar(select(User).where(User.username == name)):
            problem = f"There is already a user named {name}."
        if problem:
            flash(request, problem, "error")
            return redirect("/users/new")
        person = User(username=name, full_name=full_name.strip(), role=role,
                      password_hash=accounts.hash_password(password), must_change_password=True)
        db.add(person)
        record(db, request, "user.created", name, f"role {role}")
        db.commit()
        flash(request, f"Added {person.display_name}. Give them the password you set; they'll choose "
                       "their own when they first log in.")
        return redirect("/users")

    @app.get("/users/{user_id}/edit")
    def user_edit(user_id: int, request: Request, admin=Depends(require_admin), db: Session = Depends(get_db)):
        return render(request, "user_form.html", person=get_user(db, user_id), roles=USER_ROLES)

    @app.post("/users/{user_id}/edit")
    def user_update(user_id: int, request: Request, full_name: str = Form(""), role: str = Form("engineer"),
                    active: bool = Form(False), new_password: str = Form(""),
                    admin=Depends(require_admin), db: Session = Depends(get_db)):
        person = get_user(db, user_id)
        problem = accounts.role_problem(role) or (accounts.password_problem(new_password) if new_password else None)
        if not problem and person.id == admin.id and (role != "admin" or not active):
            problem = "You can't remove your own admin role or deactivate yourself."
        if problem:
            flash(request, problem, "error")
            return redirect(f"/users/{user_id}/edit")
        changes = []
        if person.full_name != full_name.strip():
            changes.append("name")
        if person.role != role:
            changes.append(f"role {person.role} → {role}")
        if person.active != active:
            changes.append("re-activated" if active else "deactivated")
        person.full_name, person.role, person.active = full_name.strip(), role, active
        if new_password:
            person.password_hash = accounts.hash_password(new_password)
            person.must_change_password = True
            record(db, request, "user.password_reset", person.username)
        if changes:
            record(db, request, "user.updated", person.username, ", ".join(changes))
        db.commit()
        flash(request, f"Saved {person.display_name}."
                       + (" They'll choose a new password when they next log in." if new_password else ""))
        return redirect("/users")

    @app.get("/activity")
    def activity(request: Request, username: str = "", admin=Depends(require_admin),
                 db: Session = Depends(get_db)):
        query = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(500)
        if username:
            query = query.where(AuditEvent.username == username)
        return render(request, "activity.html", events=db.scalars(query).all(), username=username,
                      labels=accounts.ACTION_LABELS)

    # ---- backups -------------------------------------------------------

    @app.get("/backups")
    def backup_list(request: Request, user=Depends(require_login)):
        items = backup.list_backups(settings)
        return render(request, "backups.html", backups=items, scheduler=backups,
                      backup_dir=settings.backups_dir, keep=settings.backup_keep,
                      interval=settings.backup_interval_hours)

    @app.post("/backups")
    async def backup_now(request: Request, user=Depends(require_login), db: Session = Depends(get_db)):
        try:
            info = await run_in_threadpool(backups.run_now)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            flash(request, f"Backup failed: {exc}", "error")
        else:
            record(db, request, "backup.created", info.name)
            db.commit()
            flash(request, f"Backup saved: {info.name}")
        return redirect("/backups")

    @app.get("/backups/{name}")
    def backup_download(name: str, request: Request, user=Depends(require_login), db: Session = Depends(get_db)):
        info = backup.find_backup(settings, name)
        if info is None:
            raise HTTPException(404, "Backup not found")
        record(db, request, "backup.downloaded", info.name)
        db.commit()
        return FileResponse(info.path, media_type="application/octet-stream", filename=info.name)

    # ---- clients -------------------------------------------------------

    @app.get("/")
    def client_list(request: Request, user=Depends(require_login), db: Session = Depends(get_db)):
        clients = db.scalars(select(Client).order_by(Client.name)).all()
        return render(request, "clients.html", clients=clients)

    @app.get("/clients/new")
    def client_new(request: Request, user=Depends(require_login)):
        return render(request, "client_form.html", client=None)

    def save_client(client: Client, form: dict) -> None:
        client.name = form["name"].strip()
        client.notes = form["notes"] or ""
        client.default_username = clean(form["default_username"])
        apply_password(client, "default_password_enc", form["default_password"], form["clear_password"])

    @app.post("/clients")
    def client_create(
        request: Request,
        name: str = Form(...),
        notes: str = Form(""),
        default_username: str = Form(""),
        default_password: str = Form(""),
        user=Depends(require_login),
        db: Session = Depends(get_db),
    ):
        client = Client()
        save_client(client, dict(name=name, notes=notes, default_username=default_username,
                                 default_password=default_password, clear_password=False))
        db.add(client)
        record(db, request, "client.created", client.name)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            flash(request, f"A client named {name} already exists.", "error")
            return redirect("/clients/new")
        flash(request, f"Added {client.name}.")
        return redirect(f"/clients/{client.id}")

    @app.get("/clients/{client_id}")
    def client_detail(client_id: int, request: Request, user=Depends(require_login),
                      db: Session = Depends(get_db)):
        client = get_client(db, client_id)
        # Versions any of the client's devices could move to, for the version boxes
        versions = {v["version"]: " · ".join(filter(None, [v["version"], v["released"] and f"released {v['released']}"]))
                    for d in client.devices
                    for group in upgrade_rules.version_choices(d) for v in group["versions"]}
        known = sorted(versions, key=upgrade_rules.parse_version, reverse=True)
        return render(request, "client_detail.html", client=client,
                      client_versions=[(v, versions[v]) for v in known])

    @app.get("/clients/{client_id}/edit")
    def client_edit(client_id: int, request: Request, user=Depends(require_login),
                    db: Session = Depends(get_db)):
        return render(request, "client_form.html", client=get_client(db, client_id))

    @app.post("/clients/{client_id}/edit")
    def client_update(
        client_id: int,
        request: Request,
        name: str = Form(...),
        notes: str = Form(""),
        default_username: str = Form(""),
        default_password: str = Form(""),
        clear_password: bool = Form(False),
        user=Depends(require_login),
        db: Session = Depends(get_db),
    ):
        client = get_client(db, client_id)
        save_client(client, dict(name=name, notes=notes, default_username=default_username,
                                 default_password=default_password, clear_password=clear_password))
        record(db, request, "client.updated", client.name, credentials_note(default_password, clear_password))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            flash(request, f"A client named {name} already exists.", "error")
            return redirect(f"/clients/{client_id}/edit")
        flash(request, "Saved.")
        return redirect(f"/clients/{client_id}")

    @app.post("/clients/{client_id}/delete")
    def client_delete(client_id: int, request: Request, user=Depends(require_login),
                      db: Session = Depends(get_db)):
        client = get_client(db, client_id)
        db.delete(client)
        record(db, request, "client.deleted", client.name, f"with {len(client.devices)} devices")
        db.commit()
        flash(request, f"Deleted {client.name} and its devices.")
        return redirect("/")

    # ---- devices -------------------------------------------------------

    def device_form_context(client: Client, device: Device | None):
        panoramas = [d for d in client.devices if d.is_panorama and (device is None or d.id != device.id)]
        return dict(client=client, device=device, panoramas=panoramas,
                    device_types=DEVICE_TYPES, connection_modes=CONNECTION_MODES)

    def save_device(device: Device, client: Client, form: dict) -> str | None:
        """Copy form fields onto a device. Returns an error message, if any."""
        device_type = form["device_type"]
        if device_type not in DEVICE_TYPES:
            return "Unknown device type."
        mode = form["connection_mode"] if device_type == "firewall" else "direct"
        if mode not in CONNECTION_MODES:
            return "Unknown connection mode."
        panorama_id = int(form["panorama_id"]) if form["panorama_id"] else None
        if panorama_id is not None:
            panorama = next((d for d in client.devices if d.id == panorama_id and d.is_panorama), None)
            if panorama is None:
                return "That Panorama does not belong to this client."
        if device_type == "panorama":
            panorama_id = None
        if mode == "direct" and not clean(form["hostname"]):
            return "Enter the management address, or choose to connect through Panorama."
        if mode == "via_panorama" and (panorama_id is None or not clean(form["serial"])):
            return "To connect through Panorama, choose the Panorama and enter the serial number."

        device.name = form["name"].strip()
        device.device_type = device_type
        device.hostname = clean(form["hostname"])
        device.port = form["port"] or 443
        device.connection_mode = mode
        device.panorama_id = panorama_id
        device.serial = clean(form["serial"])
        device.ha_peer_hostname = clean(form["ha_peer_hostname"])
        device.username = clean(form["username"])
        device.notes = form["notes"] or ""
        apply_password(device, "password_enc", form["password"], form["clear_password"])
        return None

    def device_form_fields(
        name: str = Form(...),
        device_type: str = Form("firewall"),
        hostname: str = Form(""),
        port: int = Form(443),
        connection_mode: str = Form("direct"),
        panorama_id: str = Form(""),
        serial: str = Form(""),
        ha_peer_hostname: str = Form(""),
        username: str = Form(""),
        password: str = Form(""),
        clear_password: bool = Form(False),
        notes: str = Form(""),
    ) -> dict:
        return locals()

    @app.get("/clients/{client_id}/devices/new")
    def device_new(client_id: int, request: Request, device_type: str = "firewall",
                   user=Depends(require_login), db: Session = Depends(get_db)):
        client = get_client(db, client_id)
        context = device_form_context(client, None)
        context["default_type"] = device_type if device_type in DEVICE_TYPES else "firewall"
        return render(request, "device_form.html", **context)

    def commit_device(request: Request, db: Session, device: Device, back_url: str):
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            flash(request, "Another device for this client already has that serial number.", "error")
            return redirect(back_url)
        flash(request, f"Saved {device.name}.")
        return redirect(f"/clients/{device.client_id}")

    @app.post("/clients/{client_id}/devices")
    def device_create(client_id: int, request: Request, form: dict = Depends(device_form_fields),
                      user=Depends(require_login), db: Session = Depends(get_db)):
        client = get_client(db, client_id)
        device = Device(client_id=client.id)
        error = save_device(device, client, form)
        if error:
            flash(request, error, "error")
            return redirect(f"/clients/{client_id}/devices/new?device_type={form['device_type']}")
        db.add(device)
        record(db, request, "device.created", f"{device.name} ({client.name})")
        return commit_device(request, db, device, f"/clients/{client_id}/devices/new")

    @app.get("/devices/{device_id}/edit")
    def device_edit(device_id: int, request: Request, user=Depends(require_login),
                    db: Session = Depends(get_db)):
        device = get_device(db, device_id)
        return render(request, "device_form.html", **device_form_context(device.client, device))

    @app.post("/devices/{device_id}/edit")
    def device_update(device_id: int, request: Request, form: dict = Depends(device_form_fields),
                      user=Depends(require_login), db: Session = Depends(get_db)):
        device = get_device(db, device_id)
        error = save_device(device, device.client, form)
        if error:
            db.rollback()
            flash(request, error, "error")
            return redirect(f"/devices/{device_id}/edit")
        record(db, request, "device.updated", f"{device.name} ({device.client.name})",
               credentials_note(form["password"], form["clear_password"]))
        return commit_device(request, db, device, f"/devices/{device_id}/edit")

    @app.post("/devices/{device_id}/delete")
    def device_delete(device_id: int, request: Request, user=Depends(require_login),
                      db: Session = Depends(get_db)):
        device = get_device(db, device_id)
        client_id = device.client_id
        db.delete(device)
        record(db, request, "device.deleted", f"{device.name} ({device.client.name})")
        db.commit()
        flash(request, f"Deleted {device.name}.")
        return redirect(f"/clients/{client_id}")

    @app.post("/devices/{device_id}/discover")
    async def device_discover(device_id: int, request: Request, user=Depends(require_login),
                              db: Session = Depends(get_db)):
        panorama = get_device(db, device_id)
        if not panorama.is_panorama:
            raise HTTPException(400, "Only a Panorama can list managed firewalls.")
        try:
            target = target_for(panorama, cipher)
            found = await run_in_threadpool(
                panos_client.discover_managed_firewalls, target, settings.panos_timeout
            )
        except Exception as exc:
            flash(request, f"Could not list firewalls from {panorama.name}: {exc}", "error")
            return redirect(f"/clients/{panorama.client_id}")

        existing = {d.serial: d for d in panorama.client.devices if d.serial}
        names = {d.name for d in panorama.client.devices}
        added = updated = 0
        for fw in found:
            if not fw["serial"]:
                continue
            device = existing.get(fw["serial"])
            if device is None:
                name = fw["hostname"]
                if name in names:
                    # Two firewalls can share a hostname; keep their rows distinguishable
                    name = f"{name} ({fw['model'] or 'firewall'} {fw['serial'][-4:]})"
                names.add(name)
                device = Device(
                    client_id=panorama.client_id,
                    name=name,
                    device_type="firewall",
                    hostname=fw["ip_address"],
                    connection_mode="via_panorama",
                    panorama_id=panorama.id,
                    serial=fw["serial"],
                )
                db.add(device)
                added += 1
            else:
                device.panorama_id = device.panorama_id or panorama.id
                updated += 1
            device.model = fw["model"]
            device.sw_version = fw["sw_version"]
            device.ha_state = fw["ha_state"]
            device.ha_peer_serial = fw["ha_peer_serial"]
        record(db, request, "panorama.import", f"{panorama.name} ({panorama.client.name})",
               f"{added} added, {updated} already listed")
        db.commit()
        flash(request, f"{panorama.name} reported {len(found)} connected firewalls: "
                       f"{added} added, {updated} already in the list.")
        return redirect(f"/clients/{panorama.client_id}")

    # ---- readiness checks and jobs -------------------------------------

    def record_job(db: Session, request: Request, job: Job) -> None:
        action = ("job.readiness" if job.kind == "readiness"
                  else "job.dry_run" if job.options.get("dry_run") else "job.upgrade")
        version = job.options.get("target_version")
        record(db, request, action, f"{job.device_name} ({job.client.name if job.client else ''})",
               f"job {job.id}" + (f", target {version}" if version else ""))

    def start_readiness(db: Session, request: Request, device: Device, target_version: str) -> Job:
        options = {"target_version": clean(target_version)}
        job = runner.create_readiness_job(db, device, options, started_by=request.state.user.display_name)
        record_job(db, request, job)
        db.commit()
        runner.submit(job.id)
        return job

    @app.get("/devices/{device_id}")
    def device_detail(device_id: int, request: Request, user=Depends(require_login),
                      db: Session = Depends(get_db)):
        device = get_device(db, device_id)
        jobs = db.scalars(select(Job).where(Job.device_id == device.id).order_by(Job.id.desc()).limit(25)).all()
        snapshots = db.scalars(
            select(Snapshot).where(Snapshot.device_id == device.id).order_by(Snapshot.id.desc()).limit(10)
        ).all()
        # Dry runs that currently unlock a real upgrade, newest first. Versions the
        # device already runs (or is past) are left out.
        current = upgrade_rules.parse_version(device.sw_version)
        unlocked = []
        for j in jobs:
            version = (j.options or {}).get("target_version")
            target = upgrade_rules.parse_version(version)
            if (j.kind == "upgrade" and j.options.get("dry_run") and version not in unlocked
                    and not (current and target and target <= current)
                    and upgrade_rules.passed_dry_run(db, device, version)):
                unlocked.append(version)
        return render(request, "device_detail.html", device=device, client=device.client,
                      jobs=jobs, snapshots=snapshots, unlocked_versions=unlocked,
                      version_groups=upgrade_rules.version_choices(device),
                      active_job=upgrade_rules.active_job(db, device))

    @app.post("/devices/{device_id}/readiness")
    def device_readiness(device_id: int, request: Request, target_version: str = Form(""),
                         user=Depends(require_login), db: Session = Depends(get_db)):
        device = get_device(db, device_id)
        job = start_readiness(db, request, device, target_version)
        return redirect(f"/jobs/{job.id}")

    @app.post("/clients/{client_id}/readiness")
    def client_readiness(client_id: int, request: Request, target_version: str = Form(""),
                         user=Depends(require_login), db: Session = Depends(get_db)):
        client = get_client(db, client_id)
        if not client.devices:
            flash(request, "This client has no devices to check.", "error")
            return redirect(f"/clients/{client_id}")
        for device in client.devices:
            start_readiness(db, request, device, target_version)
        flash(request, f"Started readiness checks on {len(client.devices)} devices.")
        return redirect(f"/jobs?client_id={client_id}")

    # ---- upgrades ------------------------------------------------------

    @app.post("/devices/{device_id}/upgrade")
    def device_upgrade(device_id: int, request: Request, target_version: str = Form(""),
                       mode: str = Form("dry_run"), confirm_name: str = Form(""), retry_of: int = Form(0),
                       user=Depends(require_login), db: Session = Depends(get_db)):
        device = get_device(db, device_id)
        version = (target_version or "").strip()
        dry_run = mode != "upgrade"
        original = db.get(Job, retry_of) if retry_of else None
        if original and (original.device_id != device.id or original.kind != "upgrade"):
            original = None
        problems, warnings = upgrade_rules.check_upgrade(db, device, version, dry_run, allow_same=_can_skip_install(original))
        if not dry_run and confirm_name.strip() != device.name:
            problems.append(f"Type the device name, {device.name}, to confirm the upgrade.")
        if problems:
            for problem in problems:
                flash(request, problem, "error")
            # A retry from a job's page goes back there
            return redirect(f"/jobs/{original.id}" if original else f"/devices/{device_id}")
        for warning in warnings:
            flash(request, warning, "warn")
        job = runner.create_upgrade_job(db, device, version, dry_run, retry_of=original.id if original else None,
                                        started_by=user.display_name)
        record_job(db, request, job)
        db.commit()
        runner.submit(job.id)
        return redirect(f"/jobs/{job.id}")

    @app.post("/clients/{client_id}/dry-run")
    def client_dry_run(client_id: int, request: Request, target_version: str = Form(""),
                       user=Depends(require_login), db: Session = Depends(get_db)):
        client = get_client(db, client_id)
        version = (target_version or "").strip()
        started, skipped, covered = 0, [], set()
        for device in client.devices:
            if device.is_panorama:
                continue
            if device.serial and device.serial in covered:
                skipped.append(f"{device.name} (its HA peer's dry run covers it)")
                continue
            problems, _ = upgrade_rules.check_upgrade(db, device, version, dry_run=True)
            if problems:
                skipped.append(f"{device.name} ({problems[0]})")
                continue
            job = runner.create_upgrade_job(db, device, version, dry_run=True, started_by=user.display_name)
            record_job(db, request, job)
            db.commit()
            runner.submit(job.id)
            started += 1
            if device.ha_peer_serial:
                covered.add(device.ha_peer_serial)
        if started:
            flash(request, f"Started dry runs of {version} on {started} firewalls.")
        for item in skipped:
            flash(request, f"Skipped {item}", "warn")
        if not started:
            return redirect(f"/clients/{client_id}")
        return redirect(f"/jobs?client_id={client_id}")

    @app.get("/jobs/{job_id}/files/{path:path}")
    def job_file(job_id: int, path: str, user=Depends(require_login), db: Session = Depends(get_db)):
        job = db.get(Job, job_id)
        if job is None or path not in ((job.result or {}).get("files") or []):
            raise HTTPException(404, "File not found")
        run_dir = runner.run_dir(job.id).resolve()
        file_path = (run_dir / path).resolve()
        if run_dir not in file_path.parents or not file_path.is_file():
            raise HTTPException(404, "File not found")
        return FileResponse(file_path, filename=file_path.name)

    @app.get("/jobs")
    def job_list(request: Request, client_id: int | None = None, user=Depends(require_login),
                 db: Session = Depends(get_db)):
        client = get_client(db, client_id) if client_id else None
        return render(request, "jobs.html", jobs=latest_jobs(db, client_id), client=client)

    @app.get("/jobs/{job_id}")
    def job_detail(job_id: int, request: Request, user=Depends(require_login),
                   db: Session = Depends(get_db)):
        job = db.get(Job, job_id)
        if job is None:
            raise HTTPException(404, "Job not found")
        retry = None
        if job.kind == "upgrade" and not job.is_active and job.status not in progress.FINISHED_OK and job.device:
            # Offer to run the same thing again. A real upgrade needs the same checks as
            # from the device page: a passed dry run and the device name typed in.
            dry_run = bool(job.options.get("dry_run"))
            problems, _ = upgrade_rules.check_upgrade(db, job.device, job.options["target_version"], dry_run,
                                                      allow_same=_can_skip_install(job))
            retry = {"dry_run": dry_run, "problems": problems, "post_checks_only": _can_skip_install(job)
                     and job.device.sw_version == job.options["target_version"]}
        upgrade_next = None
        if job.kind == "upgrade" and job.options.get("dry_run") and job.status == "passed" and job.device:
            # A passed dry run can go straight on to the real upgrade, under the same rules as the device page
            problems, warnings = upgrade_rules.check_upgrade(db, job.device, job.options["target_version"],
                                                             dry_run=False)
            upgrade_next = {"problems": problems, "warnings": warnings}
        return render(request, "job.html", job=job, progress_view=progress.view(job), retry=retry,
                      upgrade_next=upgrade_next)

    def report_data(db: Session, job: Job) -> dict:
        """Everything about a finished job: the JSON report, and what the PDF is built from."""
        def snapshot_data(key: str):
            snap = db.get(Snapshot, job.result[key]) if job.result and job.result.get(key) else None
            return snap.data if snap else None

        device = job.device
        body = {
            "job": job_dict(job),
            "client": job.client.name if job.client else None,
            # The device as it is now; model and serial don't change
            "device": {
                "name": device.name, "type": device.device_type, "model": device.model, "serial": device.serial,
                "panorama": device.panorama.name if device.panorama else None,
                "sw_version": device.sw_version, "ha_state": device.ha_state,
            } if device else None,
            "result": job.result,
            # The PDF names the engineer only by a real name, never a bare username
            "prepared_by": job.started_by if job.started_by and db.scalar(
                select(User.id).where(User.full_name == job.started_by)) else None,
        }
        if job.kind == "upgrade":
            body.update(before_snapshot=snapshot_data("before_snapshot_id"),
                        after_snapshot=snapshot_data("after_snapshot_id"))
        else:
            body["snapshot"] = snapshot_data("snapshot_id")
        body["log"] = job.log
        return body

    def report_name(job: Job, extension: str) -> str:
        prefix = "readiness" if job.kind != "upgrade" else "dry-run" if job.options.get("dry_run") else "upgrade"
        day = (job.finished_at or job.created_at).strftime("%Y-%m-%d")
        name = f"{prefix}-{job.device_name or 'device'}-{day}-job{job.id}.{extension}"
        return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name)

    def finished_job(db: Session, job_id: int) -> Job:
        job = db.get(Job, job_id)
        if job is None:
            raise HTTPException(404, "Job not found")
        return job

    @app.get("/jobs/{job_id}/report.json")
    def job_report(job_id: int, user=Depends(require_login), db: Session = Depends(get_db)):
        job = finished_job(db, job_id)
        return Response(json.dumps(report_data(db, job), indent=2, default=str), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="{report_name(job, "json")}"'})

    @app.get("/jobs/{job_id}/report.pdf")
    async def job_report_pdf(job_id: int, user=Depends(require_login), db: Session = Depends(get_db)):
        job = finished_job(db, job_id)
        if job.is_active:
            raise HTTPException(409, "The report is ready once the job finishes")
        data = report_data(db, job)
        pdf = await run_in_threadpool(report_pdf.build_pdf, data, settings.report_timezone)
        return Response(pdf, media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{report_name(job, "pdf")}"'})

    def job_dict(job: Job) -> dict:
        return {
            "id": job.id,
            "kind": job.kind,
            "device_id": job.device_id,
            "device_name": job.device_name,
            "client_id": job.client_id,
            "status": job.status,
            "summary": job.summary,
            "options": job.options,
            "started_by": job.started_by,
            "created_at": job.created_at.isoformat() + "Z" if job.created_at else None,
            "started_at": job.started_at.isoformat() + "Z" if job.started_at else None,
            "finished_at": job.finished_at.isoformat() + "Z" if job.finished_at else None,
        }

    @app.get("/api/jobs/{job_id}")
    def api_job(job_id: int, offset: int = 0, user=Depends(require_login),
                db: Session = Depends(get_db)):
        job = db.get(Job, job_id)
        if job is None:
            raise HTTPException(404, "Job not found")
        log = job.log or ""
        data = job_dict(job)
        data.update(log=log[offset:], offset=len(log), done=not job.is_active)
        progress_view = progress.view(job) or {}
        data.update(overall=progress_view.get("overall"), progress=progress_view.get("live"))
        if not job.is_active:
            data["result"] = job.result
        return data

    # ---- API -----------------------------------------------------------

    @app.get("/api/clients")
    def api_clients(user=Depends(require_login), db: Session = Depends(get_db)):
        clients = db.scalars(select(Client).order_by(Client.name)).all()
        return [
            {"id": c.id, "name": c.name, "notes": c.notes, "device_count": len(c.devices),
             "has_default_credentials": bool(c.default_username and c.default_password_enc)}
            for c in clients
        ]

    @app.get("/api/clients/{client_id}/devices")
    def api_client_devices(client_id: int, user=Depends(require_login),
                           db: Session = Depends(get_db)):
        return [device_dict(d) for d in get_client(db, client_id).devices]

    @app.post("/api/devices/{device_id}/test")
    async def api_test_device(device_id: int, user=Depends(require_login),
                              db: Session = Depends(get_db)):
        device = get_device(db, device_id)
        try:
            target = target_for(device, cipher)
        except (TargetError, ValueError) as exc:
            result = panos_client.ConnectionResult(ok=False, message=str(exc))
        else:
            result = await run_in_threadpool(
                panos_client.test_connection, target, settings.panos_timeout
            )

        device.last_status = "ok" if result.ok else "error"
        device.last_message = result.message
        device.last_checked_at = utcnow()
        if result.ok:
            facts = result.facts
            device.model = facts.get("model") or device.model
            device.sw_version = facts.get("sw_version") or device.sw_version
            device.ha_state = facts.get("ha_state")
            device.ha_peer_serial = facts.get("ha_peer_serial")
            if facts.get("serial") and not device.serial:
                device.serial = facts["serial"]
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
        return {"ok": result.ok, "message": result.message, "device": device_dict(device)}

    @app.post("/api/devices/{device_id}/versions")
    async def api_device_versions(device_id: int, user=Depends(require_login), db: Session = Depends(get_db)):
        """Read the device's software list again (read-only) and return the versions it could move to."""
        device = get_device(db, device_id)
        try:
            target = target_for(device, cipher)
            entries, offline = await run_in_threadpool(panos_client.software_versions, target,
                                                       max(settings.panos_timeout, 60))
        except Exception as exc:
            return JSONResponse({"ok": False, "message": panos_client.friendly_error(exc)}, status_code=502)
        device.software_versions = entries
        device.software_checked_at = utcnow()
        current = next((e["version"] for e in entries if e["current"]), None)
        if current:
            device.sw_version = current
        db.commit()
        return {"ok": True, "offline": offline, "checked_at": device.software_checked_at.isoformat() + "Z",
                "groups": upgrade_rules.version_choices(device)}

    return app
