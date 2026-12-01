"""Core unit tests for LG NAS Drive (NC5)."""

from __future__ import annotations

from pathlib import Path
import tempfile

from lgnas.config import DriveMapping, NasSettings, load_settings, save_settings
from lgnas.constants import DEFAULT_LAN_IP, PROTOCOL_FTP, PROTOCOL_SFTP
from lgnas.mount_engine import (
    build_rclone_env_and_args,
    find_rclone_binary,
    obscure_rclone_password,
)
from lgnas.network import RouteResult, build_wol_packet
from lgnas.security import decrypt_secret, encrypt_secret


def test_dpapi_roundtrip() -> None:
    secret = "MyLG_NAS_Pass!@#한글2026"
    token = encrypt_secret(secret)
    assert token.startswith("dpapi:")
    assert secret not in token
    assert decrypt_secret(token) == secret
    assert encrypt_secret("") == ""
    assert decrypt_secret("") == ""


def test_settings_persistence_roundtrip() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg_path = Path(tmp) / "config.json"
        s = NasSettings()
        assert s.lan_host == DEFAULT_LAN_IP
        assert s.mac_address == ""
        s.wan_host = "mynas.example.org"
        s.username = "admin"
        s.set_password("super-secret-123")
        s.drives.append(
            DriveMapping(
                drive_letter="m",
                remote_path="Media/Movies",
                volume_name="영화 창고",
                protocol=PROTOCOL_SFTP,
            )
        )
        save_settings(s, cfg_path)

        raw_text = cfg_path.read_text(encoding="utf-8")
        assert "super-secret-123" not in raw_text

        loaded = load_settings(cfg_path)
        assert loaded.wan_host == "mynas.example.org"
        assert loaded.username == "admin"
        assert loaded.get_password() == "super-secret-123"
        assert len(loaded.drives) == 2
        assert loaded.drives[1].normalized_letter() == "M"
        assert loaded.drives[1].normalized_remote_path() == "/Media/Movies"


def test_wol_magic_packet() -> None:
    pkt = build_wol_packet("AA:BB:CC:DD:EE:FF")
    assert len(pkt) == 102
    assert pkt[:6] == b"\xff" * 6
    mac_bytes = bytes.fromhex("AABBCCDDEEFF")
    assert pkt[6:] == mac_bytes * 16


def test_rclone_env_ftp_and_sftp() -> None:
    s = NasSettings(username="admin", wan_host="test.example.org")
    ftp_map = DriveMapping(drive_letter="N", remote_path="/", volume_name="LG NAS", protocol=PROTOCOL_FTP)
    wan_route = RouteResult(mode="wan", host="test.example.org", port=21)

    args, env = build_rclone_env_and_args(
        rclone_exe=Path("rclone.exe"),
        mapping=ftp_map,
        settings=s,
        route=wan_route,
        obscured_password="OBSCURED_PW",
        rc_port=51234,
    )
    assert "N:" in args
    assert "lgnas:" in args
    assert "--vfs-cache-mode" in args
    assert "full" in args
    assert "--network-mode" in args
    assert "--no-checksum" in args
    assert env["RCLONE_CONFIG"] == "NUL"
    assert env["RCLONE_CONFIG_LGNAS_TYPE"] == "ftp"
    assert env["RCLONE_CONFIG_LGNAS_EXPLICIT_TLS"] == "false"
    assert env["RCLONE_CONFIG_LGNAS_DISABLE_EPSV"] == "true"
    assert env["RCLONE_CONFIG_LGNAS_IDLE_TIMEOUT"] == "30s"
    assert env["RCLONE_CONFIG_LGNAS_CONCURRENCY"] == "0"
    # v1.2.2: Must stay false so ProFTPD uses MLSD instead of LIST -a (which breaks [bracket] folders)
    assert env["RCLONE_CONFIG_LGNAS_FORCE_LIST_HIDDEN"] == "false"
    attr_idx = args.index("--attr-timeout")
    assert args[attr_idx + 1] == "1s"

    sftp_map = DriveMapping(drive_letter="Z", remote_path="/service", volume_name="Service", protocol=PROTOCOL_SFTP)
    lan_route = RouteResult(mode="lan", host="192.168.0.100", port=2020)
    args2, env2 = build_rclone_env_and_args(
        rclone_exe=Path("rclone.exe"),
        mapping=sftp_map,
        settings=s,
        route=lan_route,
        obscured_password="OBSCURED_PW",
        rc_port=51235,
    )
    assert "Z:" in args2
    assert "lgnas:service" in args2
    assert env2["RCLONE_CONFIG_LGNAS_TYPE"] == "sftp"
    assert "diffie-hellman-group14-sha1" in env2["RCLONE_CONFIG_LGNAS_KEY_EXCHANGE"]
    assert "aes128-ctr" in env2["RCLONE_CONFIG_LGNAS_CIPHERS"]


def test_legacy_v1_config_migration() -> None:
    legacy_raw = {
        "lan_host": "192.168.0.100",
        "username": "admin",
        "ftp_concurrency": 1,
        "drives": [
            {
                "id": "default-root",
                "drive_letter": "W",
                "remote_path": "/",
                "volume_name": "LG NAS (NC5)",
                "protocol": "ftp",
                "network_mode": False,
            }
        ],
    }
    migrated = NasSettings.from_dict(legacy_raw)
    assert migrated.config_version == 3
    assert migrated.vfs_cache_mode == "full"
    assert migrated.ftp_concurrency == 0
    assert migrated.drives[0].network_mode is True


def test_rclone_obscure_if_present() -> None:
    rclone = find_rclone_binary()
    if rclone:
        ob = obscure_rclone_password(rclone, "test-pass-123")
        assert ob and ob != "test-pass-123"


def test_version_comparison() -> None:
    from lgnas.updater import is_newer_version, parse_version

    assert parse_version("v1.0.2") == (1, 0, 2)
    assert is_newer_version("v1.0.2", "1.0.1") is True
    assert is_newer_version("1.1.0", "1.0.9") is True
    assert is_newer_version("1.0.2", "1.0.2") is False
    assert is_newer_version("1.0.0", "1.0.2") is False
