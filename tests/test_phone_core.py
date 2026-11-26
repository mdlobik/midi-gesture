"""Phone link: protocol parsing, clock mapping, certificates."""

from __future__ import annotations

import datetime as dt

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec

from handfx.config import AppConfig, Area
from handfx.phone.certs import LocalTLS
from handfx.phone.protocol import ProtocolError, parse_command, parse_frame
from handfx.phone.timesync import ClockMap
from handfx.tracker import observe
from tests.phone_helpers import frame_msg, hand_payload


# ---------------------------------------------------------------- protocol


def test_parse_frame_and_observe_mirrors_into_selfie_view():
    f = parse_frame(frame_msg(1000.0, [hand_payload(0.7, 0.3, "open")]))
    assert f.ts_ms == 1000.0 and abs(f.aspect - 640 / 480) < 1e-9
    obs, draw = observe(f.hands, f.aspect, mirror=True)
    assert obs[0].label == "Right"
    assert abs(obs[0].pos[0] - 0.7) < 1e-6 and abs(obs[0].pos[1] - 0.3) < 1e-6
    assert obs[0].digits == 5
    pick = parse_frame(frame_msg(1.0, [hand_payload(0.7, 0.3, "pick")]))
    assert observe(pick.hands, pick.aspect, mirror=True)[0][0].digits <= 1


@pytest.mark.parametrize(
    "bad",
    [
        {"ts": "x", "hands": []},
        {"ts": 1, "hands": [{"label": "Right", "lm": [[0, 0, 0]] * 20}]},
        {"ts": 1, "hands": [{"label": "Right", "lm": [[0, 0]] * 21}]},
        {"ts": 1, "hands": [{"label": "Right", "lm": [[float("nan"), 0, 0]] * 21}]},
        {"ts": 1, "hands": [{}] * 5},
        {"ts": 1, "hands": "nope"},
    ],
)
def test_parse_frame_rejects_malformed(bad):
    with pytest.raises(ProtocolError):
        parse_frame(bad)


def test_parse_frame_clamps_and_tolerates_unknown_label():
    hp = hand_payload(0.5, 0.5)
    hp["label"] = "Middle"
    hp["lm"][0] = [99, -99, 0]
    f = parse_frame(frame_msg(1, [hp]))
    assert f.hands[0][0] == "?"
    assert f.hands[0][2][0][:2] == (3.0, -2.0)


def test_parse_command():
    assert parse_command({"cmd": "mode", "arg": "delay"}) == ("mode", "delay")
    assert parse_command({"cmd": "toggle_arm", "arg": "junk"}) == ("toggle_arm", None)
    cmd, area = parse_command({"cmd": "set_area", "arg": {"x0": 0.9, "y0": 0.1, "x1": 0.4, "y1": 0.6}})
    assert cmd == "set_area" and area == Area(0.4, 0.1, 0.9, 0.6)
    for bad in ({"cmd": "rm -rf"}, {"cmd": "mode", "arg": "loud"},
                {"cmd": "set_area", "arg": {"x0": 0.5, "y0": 0.5, "x1": 0.51, "y1": 0.9}}):
        with pytest.raises(ProtocolError):
            parse_command(bad)


# ---------------------------------------------------------------- clock


def test_clockmap_removes_network_jitter():
    cm = ClockMap()
    latency = [0.010, 0.060, 0.012, 0.090, 0.011, 0.010, 0.140, 0.010]
    mapped = []
    for i, lat in enumerate(latency):
        phone = 100.0 + i / 30
        mapped.append(cm.map(phone, 5000.0 + i / 30 + lat))
    gaps = [b - a for a, b in zip(mapped[2:], mapped[3:])]
    # after the first low-latency sample, frames come out ~1/30 s apart, not jittered
    assert all(abs(g - 1 / 30) < 0.003 for g in gaps), gaps


def test_clockmap_monotonic_and_resets_on_reload():
    cm = ClockMap()
    a = cm.map(50.0, 1000.0)
    b = cm.map(50.0, 1000.001)  # duplicate timestamp
    assert b > a
    c = cm.map(1.0, 1000.5)  # phone page reloaded: clock restarted
    assert c > b and c <= 1000.5


# ---------------------------------------------------------------- certificates


def _verify(cert: x509.Certificate, ca: x509.Certificate) -> None:
    ca.public_key().verify(cert.signature, cert.tbs_certificate_bytes, ec.ECDSA(cert.signature_hash_algorithm))


def test_certificates_chain_and_follow_ip_changes(tmp_path):
    tls = LocalTLS(tmp_path / "tls")
    cert_p, key_p = tls.ensure_server_cert(["192.168.1.20"])
    ca = x509.load_pem_x509_certificate(tls.ca_cert_path.read_bytes())
    leaf = x509.load_pem_x509_certificate(cert_p.read_bytes())
    _verify(leaf, ca)
    bc = ca.extensions.get_extension_for_class(x509.BasicConstraints)
    assert bc.critical and bc.value.ca
    san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert {str(i) for i in san.get_values_for_type(x509.IPAddress)} == {"192.168.1.20", "127.0.0.1"}
    assert leaf.not_valid_after_utc > dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=365)
    assert (tmp_path / "tls" / "handfx-ca.key").stat().st_mode & 0o077 == 0

    serial = leaf.serial_number
    tls.ensure_server_cert(["192.168.1.20"])  # unchanged network: reused
    assert x509.load_pem_x509_certificate(cert_p.read_bytes()).serial_number == serial
    tls.ensure_server_cert(["172.20.10.2"])  # joined the phone hotspot: re-issued, same CA
    leaf2 = x509.load_pem_x509_certificate(cert_p.read_bytes())
    assert leaf2.serial_number != serial
    _verify(leaf2, x509.load_pem_x509_certificate(tls.ca_cert_path.read_bytes()))
    assert x509.load_der_x509_certificate(tls.ca_der()).subject == ca.subject


def test_status_message_is_compact():
    import json

    from handfx.controller import State, Status
    from handfx.engine import Snapshot
    from handfx.phone.protocol import status_message

    cfg = AppConfig()
    st = Status(state=State.ENGAGED, mode="space", values={p: 0.5 for p in cfg.params}, pos=(0.5, 0.4), anchor=(0.45, 0.4))
    snap = Snapshot(frame=None, draw=[], status=st, ccs={p: 64 for p in cfg.params}, log=["engaged"])
    msg = status_message(snap, cfg)
    assert msg["state"] == "engaged" and msg["pos"] == [0.5, 0.4]
    assert len(json.dumps(msg)) < 1500
