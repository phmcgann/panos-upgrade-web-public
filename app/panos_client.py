"""Talking to firewalls and Panoramas through pan-os-python.

Calls here are blocking, so the web layer runs them in a worker thread.
Like pan-os-python itself, these calls do not verify device TLS
certificates, because most firewalls use self-signed ones.
"""

from dataclasses import dataclass, field

from panos.firewall import Firewall
from panos.panorama import Panorama


@dataclass
class Target:
    hostname: str
    username: str
    password: str
    port: int = 443
    device_type: str = "firewall"
    # Set when a firewall is reached through its Panorama; hostname and
    # credentials are then the Panorama's.
    serial: str | None = None


@dataclass
class ConnectionResult:
    ok: bool
    message: str
    facts: dict = field(default_factory=dict)


def build_device(target: Target, timeout: int):
    if target.device_type == "panorama":
        device = Panorama(
            target.hostname, target.username, target.password, port=target.port
        )
    elif target.serial:
        panorama = Panorama(
            target.hostname, target.username, target.password, port=target.port
        )
        panorama.timeout = timeout
        device = Firewall(serial=target.serial)
        panorama.add(device)
    else:
        device = Firewall(
            target.hostname, target.username, target.password, port=target.port
        )
    device.timeout = timeout
    return device


def friendly_error(exc: Exception) -> str:
    text = str(exc) or exc.__class__.__name__
    lowered = text.lower()
    if "invalid credential" in lowered or "403" in lowered:
        return "Login failed: check the username and password."
    if "timed out" in lowered or "timeout" in lowered:
        return "Timed out: the device did not answer. Check the address and that it allows the office IP."
    if "name or service not known" in lowered or "nodename nor servname" in lowered:
        return "Could not resolve the hostname."
    if "no route to host" in lowered or "network is unreachable" in lowered:
        return "No route to the device. Check the address and that it allows the office IP."
    if "connection refused" in lowered:
        return "Connection refused on the management port."
    return text


def test_connection(target: Target, timeout: int = 20) -> ConnectionResult:
    try:
        device = build_device(target, timeout)
        info = device.show_system_info()
        system = info.get("system", {})
        facts = {
            "hostname": system.get("hostname"),
            "model": system.get("model"),
            "serial": system.get("serial"),
            "sw_version": system.get("sw-version"),
            "ha_state": None,
            "ha_peer_serial": None,
        }
        ha_state, ha_xml = device.show_highavailability_state()
        facts["ha_state"] = ha_state
        if ha_xml is not None:
            facts["ha_peer_serial"] = ha_xml.findtext(
                ".//peer-info/serial-num"
            ) or ha_xml.findtext(".//peer-info/serial")
    except Exception as exc:  # pan-os-python raises many error types
        return ConnectionResult(ok=False, message=friendly_error(exc))

    summary = f"{facts['model'] or 'Device'} running PAN-OS {facts['sw_version'] or '?'}"
    if facts["ha_state"] and facts["ha_state"] != "disabled":
        summary += f", HA {facts['ha_state']}"
    return ConnectionResult(ok=True, message=summary, facts=facts)


def software_versions(target: Target, timeout: int = 60) -> tuple[list[dict], bool]:
    """The PAN-OS versions the device lists, and whether that list is only what's on the device.

    Asks the update server first (read-only: it refreshes the list, nothing
    is downloaded). A device that can't reach it, such as one whose support
    has lapsed, still lists the images already on it.
    """
    device = build_device(target, timeout)
    # Both fill in device.software.versions rather than returning the list
    try:
        device.software.check()
        offline = False
    except Exception:
        device.software.info()
        offline = True
    entries = []
    for version, entry in (device.software.versions or {}).items():
        entry = entry or {}
        entries.append({
            "version": version,
            "released_on": (entry.get("released-on") or "")[:10].replace("/", "-") or None,
            "release_type": (entry.get("release-type") or "").strip() or None,
            "downloaded": str(entry.get("downloaded")).lower() in ("yes", "true"),
            "current": str(entry.get("current")).lower() in ("yes", "true"),
            "latest": str(entry.get("latest")).lower() in ("yes", "true"),
        })
    return entries, offline


def discover_managed_firewalls(target: Target, timeout: int = 20) -> list[dict]:
    """List the firewalls connected to a Panorama."""
    panorama = build_device(target, timeout)
    response = panorama.op("show devices connected")
    firewalls = []
    for entry in response.findall("./result/devices/entry"):
        firewalls.append(
            {
                "serial": entry.findtext("serial"),
                "hostname": entry.findtext("hostname") or entry.findtext("serial"),
                "ip_address": entry.findtext("ip-address"),
                "model": entry.findtext("model"),
                "sw_version": entry.findtext("sw-version"),
                "ha_state": entry.findtext("ha/state"),
                "ha_peer_serial": entry.findtext("ha/peer/serial"),
            }
        )
    return firewalls
