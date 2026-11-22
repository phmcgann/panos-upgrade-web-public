from datetime import datetime, timezone

from sqlalchemy import JSON, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

DEVICE_TYPES = ("firewall", "panorama")
# How the app reaches a firewall: straight to its management IP, or through
# the Panorama that manages it (using the firewall's serial number).
CONNECTION_MODES = ("direct", "via_panorama")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Client(Base):
    __tablename__ = "clients"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    # Default credentials, used by any device that has none of its own
    default_username: Mapped[str | None] = mapped_column(String(200))
    default_password_enc: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    devices: Mapped[list["Device"]] = relationship(
        back_populates="client",
        cascade="all, delete-orphan",
        order_by="Device.device_type.desc(), Device.name",
    )


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (UniqueConstraint("client_id", "serial", name="uq_client_serial"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))
    device_type: Mapped[str] = mapped_column(String(20), default="firewall")
    hostname: Mapped[str | None] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(default=443)
    connection_mode: Mapped[str] = mapped_column(String(20), default="direct")
    panorama_id: Mapped[int | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL")
    )
    serial: Mapped[str | None] = mapped_column(String(64))
    # Optional address for the HA peer, when its auto-detected management IP
    # is not reachable (for example, behind NAT)
    ha_peer_hostname: Mapped[str | None] = mapped_column(String(255))
    username: Mapped[str | None] = mapped_column(String(200))
    password_enc: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str] = mapped_column(Text, default="")

    # Facts from the last connection test
    model: Mapped[str | None] = mapped_column(String(100))
    sw_version: Mapped[str | None] = mapped_column(String(50))
    ha_state: Mapped[str | None] = mapped_column(String(50))
    ha_peer_serial: Mapped[str | None] = mapped_column(String(64))
    last_status: Mapped[str | None] = mapped_column(String(20))  # "ok" or "error"
    last_message: Mapped[str | None] = mapped_column(Text)
    last_checked_at: Mapped[datetime | None]
    # The device's software list (versions it could install), and when it was read
    software_versions: Mapped[list | None] = mapped_column(JSON)
    software_checked_at: Mapped[datetime | None]

    client: Mapped[Client] = relationship(back_populates="devices")
    panorama: Mapped["Device | None"] = relationship(remote_side="Device.id")
    # Latest readiness verdict, for the device list
    readiness_status: Mapped[str | None] = mapped_column(String(20))
    readiness_job_id: Mapped[int | None]

    @property
    def is_panorama(self) -> bool:
        return self.device_type == "panorama"


JOB_KINDS = ("readiness", "upgrade")
# queued -> running -> passed | warnings | failed | error | interrupted
JOB_ACTIVE_STATES = ("queued", "running")


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id", ondelete="SET NULL"))
    client_id: Mapped[int | None] = mapped_column(ForeignKey("clients.id", ondelete="SET NULL"))
    # Kept so the job still makes sense if the device is deleted later
    device_name: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(20), default="queued")
    summary: Mapped[str] = mapped_column(Text, default="")
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict | None] = mapped_column(JSON)
    log: Mapped[str] = mapped_column(Text, default="")
    # Who started the job: the user's name when it was started
    started_by: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    device: Mapped["Device | None"] = relationship()
    client: Mapped["Client | None"] = relationship()

    @property
    def is_active(self) -> bool:
        return self.status in JOB_ACTIVE_STATES


class Snapshot(Base):
    """Device state captured by a job, for comparing before and after an upgrade."""

    __tablename__ = "snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    sw_version: Mapped[str | None] = mapped_column(String(50))
    data: Mapped[dict] = mapped_column(JSON)
    errors: Mapped[dict] = mapped_column(JSON, default=dict)
    taken_at: Mapped[datetime] = mapped_column(default=utcnow)


USER_ROLES = ("engineer", "admin")


class User(Base):
    """Someone who logs in to the web UI. Admins can also manage users."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(100), unique=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(20), default="engineer")
    active: Mapped[bool] = mapped_column(default=True)
    # Set when an admin creates the account or resets its password
    must_change_password: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_login_at: Mapped[datetime | None]

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def display_name(self) -> str:
        return self.full_name or self.username


class AuditEvent(Base):
    """Who did what, and when: logins, user changes, inventory changes and jobs started."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    # The account's username; for a failed login, the name that was typed
    username: Mapped[str | None] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(50))
    target: Mapped[str] = mapped_column(String(300), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    address: Mapped[str | None] = mapped_column(String(64))
