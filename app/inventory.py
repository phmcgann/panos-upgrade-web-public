"""Turning inventory records into connection targets."""

from . import panos_client
from .crypto import CredentialCipher
from .models import Device


class TargetError(Exception):
    """A device is missing what it needs to be contacted."""


def credentials_for(device: Device, cipher: CredentialCipher) -> tuple[str, str]:
    if device.username and device.password_enc:
        return device.username, cipher.decrypt(device.password_enc)
    client = device.client
    if client.default_username and client.default_password_enc:
        return client.default_username, cipher.decrypt(client.default_password_enc)
    raise TargetError(f"No credentials saved for {device.name} or as the client's default.")


def target_for(device: Device, cipher: CredentialCipher) -> panos_client.Target:
    if device.device_type == "firewall" and device.connection_mode == "via_panorama":
        if device.panorama is None:
            raise TargetError("Choose the Panorama that manages this firewall.")
        if not device.serial:
            raise TargetError("A serial number is needed to reach a firewall through Panorama.")
        if not device.panorama.hostname:
            raise TargetError(f"{device.panorama.name} has no address saved.")
        username, password = credentials_for(device.panorama, cipher)
        return panos_client.Target(
            hostname=device.panorama.hostname,
            port=device.panorama.port,
            username=username,
            password=password,
            serial=device.serial,
        )
    if not device.hostname:
        raise TargetError("Enter the device's management address.")
    username, password = credentials_for(device, cipher)
    return panos_client.Target(
        hostname=device.hostname,
        port=device.port,
        username=username,
        password=password,
        device_type=device.device_type,
    )
