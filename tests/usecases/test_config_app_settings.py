"""app-settings.json validation, atomic writes, TOML error handling and permission warnings."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import pytest

from yomiflow.usecases import config
from yomiflow.usecases.config import (
    ConfigError,
    custom_key_env,
    load_app_settings,
    merge_app_settings,
    save_app_settings,
)

POSIX = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")


def test_read_toml_and_load_app_settings_error_paths(tmp_path: Path) -> None:
    assert config._read_toml(tmp_path / "missing.toml") == {}
    assert load_app_settings(tmp_path / "missing.json") == {}

    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("[broken", encoding="utf-8")
    with pytest.raises(ConfigError):
        config._read_toml(bad_toml)

    bad_utf8 = tmp_path / "bad_utf8.toml"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ConfigError):
        config._read_toml(bad_utf8)

    # Reading a directory triggers OSError -> ConfigError.
    adir = tmp_path / "dir_as_file"
    adir.mkdir()
    with pytest.raises(ConfigError, match="không đọc được"):
        config._read_toml(adir)
    with pytest.raises(ConfigError, match="không đọc được"):
        load_app_settings(adir)

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_app_settings(bad_json)

    list_json = tmp_path / "list.json"
    list_json.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ConfigError, match="đối tượng JSON"):
        load_app_settings(list_json)


def test_save_app_settings_round_trips_and_cleans_temp_file_on_replace_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "cfg" / "app-settings.json"
    data = {"run": {"budget_usd": 3.5}, "models": {"translate": "echo:echo"}}
    save_app_settings(data, target)
    assert load_app_settings(target) == data

    def fail_replace(_src: object, _dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="disk full"):
        save_app_settings({"run": {"budget_usd": 9.0}}, target)
    # No leftover .tmp file and previous settings remain intact.
    assert [p.name for p in target.parent.iterdir()] == ["app-settings.json"]
    assert load_app_settings(target) == data


@pytest.mark.parametrize(
    ("toml", "app", "match"),
    [
        ({}, {"evil": {}}, "mục không hợp lệ"),
        ({}, {"providers": "nope"}, "providers phải là một đối tượng"),
        ({}, {"models": []}, "models phải là một đối tượng"),
        ({}, {"run": {"concurrency": 4}}, "run chỉ nhận"),
        ({}, {"providers": {"BAD_NAME": {"base_url": "https://a.example/v1"}}}, "chỉ gồm"),
        ({}, {"providers": {"chatgpt": {"base_url": "https://a.example/v1"}}}, "có sẵn"),
        ({}, {"providers": {"deepseek": {"base_url": "https://a.example/v1"}}}, "có sẵn"),
        (
            {"providers": {"mine": {"kind": "openai", "base_url": "https://a.example/v1"}}},
            {"providers": {"mine": {"base_url": "https://b.example/v1"}}},
            "config.toml",
        ),
        ({}, {"providers": {"gw": "not-a-dict"}}, "phải là một đối tượng"),
        (
            {},
            {"providers": {"gw": {"base_url": "https://a.example/v1", "api_key_cmd": ["id"]}}},
            "không cho phép",
        ),
        ({}, {"providers": {"gw": {"family": "x"}}}, "cần có base_url"),
        (
            {
                "providers": {
                    "hand": {
                        "kind": "openai",
                        "base_url": "https://h.example/v1",
                        "api_key_env": custom_key_env("gw"),
                    }
                }
            },
            {"providers": {"gw": {"base_url": "https://g.example/v1"}}},
            "đã thuộc về",
        ),
    ],
)
def test_merge_app_settings_rejects_unsafe_or_malformed_overrides(
    toml: dict[str, object], app: dict[str, object], match: str
) -> None:
    with pytest.raises(ConfigError, match=match):
        merge_app_settings(toml, app)


def test_merge_app_settings_merges_valid_providers_models_and_run() -> None:
    merged = merge_app_settings(
        {"models": {"translate": "deepseek:deepseek-flash"}, "run": {"concurrency": 2}},
        {
            "providers": {"my-gw": {"base_url": "https://gw.example/v1"}},
            "models": {"translate": "my-gw:m1"},
            "run": {"budget_usd": 4.0},
        },
    )
    assert merged["providers"]["my-gw"]["api_key_env"] == "YOMIFLOW_CUSTOM_MY_GW_API_KEY"
    assert merged["providers"]["my-gw"]["kind"] == "openai"
    assert merged["models"]["translate"] == "my-gw:m1"
    assert merged["run"] == {"concurrency": 2, "budget_usd": 4.0}


@POSIX
def test_warn_if_writable_by_others_flags_loose_file_and_parent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    private_dir = tmp_path / "priv"
    private_dir.mkdir(mode=0o700)
    private_file = private_dir / "config.toml"
    private_file.write_text("", encoding="utf-8")
    private_file.chmod(0o600)

    with caplog.at_level(logging.WARNING, logger="yomiflow.usecases.config"):
        config._warn_if_writable_by_others(private_file)
    assert caplog.records == []

    loose_dir = tmp_path / "loose"
    loose_dir.mkdir()
    loose_dir.chmod(0o777)
    loose_file = loose_dir / "config.toml"
    loose_file.write_text("", encoding="utf-8")
    loose_file.chmod(0o666)
    try:
        with caplog.at_level(logging.WARNING, logger="yomiflow.usecases.config"):
            config._warn_if_writable_by_others(loose_file)
        msgs = [r.getMessage() for r in caplog.records]
        assert any("chmod 600" in m for m in msgs)
        assert any("thay tệp cấu hình" in m for m in msgs)
    finally:
        loose_file.chmod(0o600)
        loose_dir.chmod(0o700)
