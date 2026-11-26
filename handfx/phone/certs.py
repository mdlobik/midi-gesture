"""Local HTTPS for the phone app.

Mobile browsers only allow camera access on HTTPS pages. HandFX creates its
own small certificate authority once; you install that CA on the phone one
time, and HandFX then issues a server certificate for the Mac's current
network addresses (re-issued automatically when they change, signed by the
same CA, so the phone keeps trusting it).
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import re
import socket
import subprocess
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CA_DAYS = 3650
LEAF_DAYS = 800


def local_ipv4s() -> list[str]:
    """Non-loopback IPv4 addresses of this machine (Wi-Fi, hotspot, Ethernet)."""
    ips: set[str] = set()
    for cmd in (["ifconfig"], ["ip", "-4", "addr"]):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        ips.update(re.findall(r"inet (?:addr:)?(\d+\.\d+\.\d+\.\d+)", out))
        if ips:
            break
    try:  # primary route address (no packets are sent)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    keep = []
    for ip in ips:
        a = ipaddress.ip_address(ip)
        if not (a.is_loopback or a.is_link_local or a.is_unspecified):
            keep.append(ip)
    return sorted(keep, key=lambda ip: (not ipaddress.ip_address(ip).is_private, ip))


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _write_key(path: Path, key) -> None:
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    path.chmod(0o600)


class LocalTLS:
    def __init__(self, directory: Path):
        self.dir = directory
        self.ca_cert_path = directory / "handfx-ca.crt"
        self.ca_key_path = directory / "handfx-ca.key"
        self.cert_path = directory / "server.crt"
        self.key_path = directory / "server.key"

    # ---------------------------------------------------------------- CA

    def ensure_ca(self) -> x509.Certificate:
        self.dir.mkdir(parents=True, exist_ok=True)
        if self.ca_cert_path.exists() and self.ca_key_path.exists():
            ca = x509.load_pem_x509_certificate(self.ca_cert_path.read_bytes())
            if ca.not_valid_after_utc > _now() + dt.timedelta(days=30):
                return ca
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name(
            [
                x509.NameAttribute(NameOID.COMMON_NAME, f"HandFX Local CA ({socket.gethostname()})"),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "HandFX (this computer only)"),
            ]
        )
        ca = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(_now() - dt.timedelta(days=1))
            .not_valid_after(_now() + dt.timedelta(days=CA_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True, key_cert_sign=True, crl_sign=True,
                    content_commitment=False, key_encipherment=False, data_encipherment=False,
                    key_agreement=False, encipher_only=False, decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256())
        )  # fmt: skip
        _write_key(self.ca_key_path, key)
        self.ca_cert_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        self.cert_path.unlink(missing_ok=True)  # leaf must be re-signed
        return ca

    def ca_der(self) -> bytes:
        """DER form; Android's certificate installer accepts it most reliably."""
        return self.ensure_ca().public_bytes(serialization.Encoding.DER)

    def ca_fingerprint(self) -> str:
        fp = self.ensure_ca().fingerprint(hashes.SHA256()).hex().upper()
        return ":".join(fp[i : i + 2] for i in range(0, 16, 2)) + "…"

    # ---------------------------------------------------------------- leaf

    def ensure_server_cert(self, ips: list[str] | None = None) -> tuple[Path, Path]:
        ips = sorted(set(ips if ips is not None else local_ipv4s()) | {"127.0.0.1"})
        ca = self.ensure_ca()
        if self.cert_path.exists() and self.key_path.exists():
            cert = x509.load_pem_x509_certificate(self.cert_path.read_bytes())
            try:
                san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                have = {str(i) for i in san.get_values_for_type(x509.IPAddress)}
            except x509.ExtensionNotFound:
                have = set()
            fresh = cert.not_valid_after_utc > _now() + dt.timedelta(days=30)
            if fresh and set(ips) <= have and cert.issuer == ca.subject:
                return self.cert_path, self.key_path
        ca_key = serialization.load_pem_private_key(self.ca_key_path.read_bytes(), None)
        key = ec.generate_private_key(ec.SECP256R1())
        host = socket.gethostname().split(".")[0] or "handfx"
        names: list[x509.GeneralName] = [
            x509.DNSName("localhost"),
            x509.DNSName(f"{host}.local"),
        ] + [x509.IPAddress(ipaddress.ip_address(ip)) for ip in ips]
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"HandFX on {host}")]))
            .issuer_name(ca.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(_now() - dt.timedelta(days=1))
            .not_valid_after(_now() + dt.timedelta(days=LEAF_DAYS))
            .add_extension(x509.SubjectAlternativeName(names), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()), critical=False
            )
            .sign(ca_key, hashes.SHA256())
        )
        _write_key(self.key_path, key)
        self.cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        return self.cert_path, self.key_path
