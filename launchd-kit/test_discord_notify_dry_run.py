from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
DISCORD_SCRIPT = Path(os.environ.get("DISCORD_NOTIFY_SCRIPT_UNDER_TEST", HERE / "discord-notify.sh"))
SECRET_WEBHOOK = "https://discord.invalid/api/webhooks/SECRET_WEBHOOK_VALUE"
SECRET_TOKEN = "SECRET_SERVICE_TOKEN_VALUE"


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def safe_env(tmp_path: Path) -> tuple[dict[str, str], dict[str, Path]]:
    stubs = tmp_path / "bin"
    stubs.mkdir()
    markers = {
        "curl": tmp_path / "curl-called",
        "op": tmp_path / "op-called",
        "secrets": tmp_path / "secrets-sourced",
        "timeout": tmp_path / "timeout-lib-sourced",
    }
    _write_executable(
        stubs / "curl",
        "#!/usr/bin/env bash\nprintf called > \"$CURL_MARKER\"\nexit 1\n",
    )
    _write_executable(
        stubs / "op",
        "#!/usr/bin/env bash\nprintf called > \"$OP_MARKER\"\nexit 1\n",
    )
    secrets = tmp_path / "notifier.env"
    secrets.write_text(
        f"printf sourced > {shlex.quote(str(markers['secrets']))}\n"
        f"DISCORD_WEBHOOK_URL={shlex.quote(SECRET_WEBHOOK)}\n"
        f"OP_SERVICE_ACCOUNT_TOKEN={shlex.quote(SECRET_TOKEN)}\n"
        "OWNER_DISCORD_ID=123456789012345678\n",
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
        "CURL_MARKER": str(markers["curl"]),
        "OP_MARKER": str(markers["op"]),
        "WEBHOOK_ENV_FILE": str(secrets),
        "NOTIFY_OWNER_ENV_FILE": str(secrets),
        "NOTIFY_SCRIPT": str(DISCORD_SCRIPT),
    }
    for name in (
        "DISCORD_NOTIFY_DRY_RUN",
        "NOTIFY_OWNER_DRY_RUN",
        "NEEDS_ANDREW_DRY_RUN",
        "DISCORD_WEBHOOK_URL",
        "NOTIFY_OWNER_WEBHOOK_URL",
        "NEEDS_ANDREW_WEBHOOK_URL",
        "OP_SERVICE_ACCOUNT_TOKEN",
    ):
        env.pop(name, None)
    return env, markers


def _run(script: Path, arguments: list[str], env: dict[str, str], body: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(script), *arguments],
        input=body,
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )


def _assert_dry_run(result: subprocess.CompletedProcess[str], markers: dict[str, Path], *payload_text: str) -> None:
    assert not markers["curl"].exists(), "dry-run called curl"
    assert not markers["op"].exists(), "dry-run called op"
    assert not markers["secrets"].exists(), "dry-run sourced the secrets file"
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert (
        "discord-notify: dry-run webhook=<redacted> token=<redacted> payload="
        in result.stderr
    ), "dry-run output did not redact webhook and token"
    for text in payload_text:
        assert text in result.stderr
    assert SECRET_WEBHOOK not in result.stderr, "dry-run printed the webhook secret"
    assert SECRET_TOKEN not in result.stderr, "dry-run printed the token secret"


def test_discord_notify_dry_run_renders_direct_payload(
    safe_env: tuple[dict[str, str], dict[str, Path]],
) -> None:
    env, markers = safe_env
    env["DISCORD_NOTIFY_DRY_RUN"] = "1"
    env["OP_SERVICE_ACCOUNT_TOKEN"] = SECRET_TOKEN

    result = _run(
        DISCORD_SCRIPT,
        ["--content", "probe content", "Probe title", "3066993"],
        env,
        "probe body",
    )

    _assert_dry_run(result, markers, "probe content", "Probe title", "probe body")


def test_discord_notify_dry_run_precedes_timeout_library_source(
    safe_env: tuple[dict[str, str], dict[str, Path]],
    tmp_path: Path,
) -> None:
    env, markers = safe_env
    script_dir = tmp_path / "script"
    script_dir.mkdir()
    copied_script = script_dir / DISCORD_SCRIPT.name
    shutil.copy2(DISCORD_SCRIPT, copied_script)
    (script_dir / "lib.sh").write_text(
        f"printf sourced > {shlex.quote(str(markers['timeout']))}\n"
        '_lk_timeout() { shift; "$@"; }\n',
        encoding="utf-8",
    )
    env["DISCORD_NOTIFY_DRY_RUN"] = "1"

    dry_result = _run(copied_script, ["Probe title"], env, "probe body")

    _assert_dry_run(dry_result, markers, "probe body")
    assert not markers["timeout"].exists(), "dry-run sourced the timeout library"

    env.pop("DISCORD_NOTIFY_DRY_RUN")
    normal_result = _run(copied_script, ["Probe title"], env, "probe body")

    assert markers["timeout"].exists(), "normal run did not source the timeout library"
    assert markers["curl"].exists(), "normal run did not reach curl"
    assert normal_result.returncode != 0


@pytest.mark.parametrize(
    "dry_value",
    [None, "", "0", "true", "yes", "11"],
    ids=["unset", "empty", "zero", "true", "yes", "eleven"],
)
def test_discord_notify_non_dry_values_reach_curl(
    safe_env: tuple[dict[str, str], dict[str, Path]],
    dry_value: str | None,
) -> None:
    env, markers = safe_env
    if dry_value is not None:
        env["DISCORD_NOTIFY_DRY_RUN"] = dry_value

    result = _run(DISCORD_SCRIPT, ["Probe title"], env, "probe body")

    assert markers["curl"].exists(), "non-1 dry-run value did not reach curl"
    # The legacy env file is read as data: its webhook reaches curl, and its
    # shell line never runs.
    assert not markers["secrets"].exists(), "non-dry run executed its legacy env file"
    assert not markers["op"].exists(), "literal test webhook unexpectedly called op"
    assert result.returncode != 0


@pytest.fixture
def config_env(
    safe_env: tuple[dict[str, str], dict[str, Path]], tmp_path: Path
) -> dict[str, str]:
    env, markers = safe_env
    env.update(
        HOME=str(tmp_path / "home"),
        WEBHOOK_ENV_FILE=str(tmp_path / "absent.env"),
        NOTIFY_CHANNEL="default",
        JQ_MARKER=str(tmp_path / "jq-called"),
    )
    Path(env["HOME"]).mkdir()
    stubs = tmp_path / "bin"
    _write_executable(
        stubs / "curl",
        '#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$CURL_MARKER"\nprintf 204\n',
    )
    jq = shutil.which("jq")
    assert jq is not None, "notifier config tests require jq"
    _write_executable(
        stubs / "jq",
        '#!/usr/bin/env bash\nprintf "%s\\n" "$@" >> "$JQ_MARKER"\n'
        f'exec {shlex.quote(jq)} "$@"\n',
    )
    return env


def _config_base(env: dict[str, str], mode: str) -> Path:
    if mode == "absolute":
        return Path(env["XDG_CONFIG_HOME"])
    if mode == "relative":
        env["XDG_CONFIG_HOME"] = "relative-config-must-not-be-used"
    else:
        env.pop("XDG_CONFIG_HOME")
    return Path(env["HOME"]) / ".config"


def _notify_config(base: Path, folder: str) -> Path:
    path = base / folder / "notify.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"channels":{"default":{"webhook":"https://discord.invalid/'
        + folder
        + '"}}}\n',
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize("base_mode", ["absolute", "relative", "unset"])
@pytest.mark.parametrize("folders", [
    ("harness-core",),
    ("claude-toolkit",),
    ("harness-core", "claude-toolkit"),
])
def test_notify_config_lookup(
    config_env: dict[str, str], base_mode: str, folders: tuple[str, ...]
) -> None:
    base = _config_base(config_env, base_mode)
    paths = [_notify_config(base, folder) for folder in folders]
    result = _run(DISCORD_SCRIPT, ["Config lookup"], config_env, "body")
    assert result.returncode == 0, f"config lookup refused: {result.stderr}"
    assert result.stdout == "discord-notify: ok (204)\n"
    assert result.stderr == ""
    args = Path(config_env["CURL_MARKER"]).read_text().splitlines()
    assert f"https://discord.invalid/{folders[0]}" in args, "wrong config selected"
    reads = Path(config_env["JQ_MARKER"]).read_text().splitlines()
    assert str(paths[0]) in reads, "selected config was not read"
    if len(paths) == 2:
        assert str(paths[1]) not in reads, "old config was read despite core config"


@pytest.mark.parametrize("base_mode", ["absolute", "relative", "unset"])
def test_notify_config_absent(config_env: dict[str, str], base_mode: str) -> None:
    _config_base(config_env, base_mode)
    result = _run(DISCORD_SCRIPT, ["No config"], config_env, "body")
    assert result.returncode == 1, "absent config must exit 1"
    assert result.stdout == ""
    assert result.stderr == "discord-notify: no DISCORD_WEBHOOK_URL configured\n"
    assert not Path(config_env["CURL_MARKER"]).exists(), "absent config posted"


@pytest.mark.parametrize("broken", ["malformed", "unreadable", "directory", "dangling"])
def test_notify_config_broken_core_refuses(
    config_env: dict[str, str], broken: str
) -> None:
    base = Path(config_env["XDG_CONFIG_HOME"])
    core = _notify_config(base, "harness-core")
    old = _notify_config(base, "claude-toolkit")
    reason = "is not a regular file"
    if broken == "malformed":
        core.write_text("{broken JSON\n", encoding="utf-8")
        reason = "is not valid JSON"
    elif broken == "unreadable":
        core.chmod(0)
        reason = "is not readable"
    else:
        core.unlink()
        if broken == "directory":
            core.mkdir()
        else:
            core.symlink_to(base / "missing.json")
    try:
        result = _run(DISCORD_SCRIPT, ["Broken config"], config_env, "body")
        assert result.returncode == 2, f"{broken} core must refuse, not use old config"
        assert result.stdout == ""
        assert result.stderr == (
            "discord-notify: notify_config_invalid: invalid notify configuration "
            f"{core}: {reason}\n"
        )
        assert not Path(config_env["CURL_MARKER"]).exists(), "broken core posted"
        marker = Path(config_env["JQ_MARKER"])
        reads = marker.read_text().splitlines() if marker.exists() else []
        assert str(old) not in reads, "old config was read after broken core"
    finally:
        if broken == "unreadable":
            core.chmod(0o600)


@pytest.mark.parametrize("base_mode", ["absolute", "relative", "unset"])
@pytest.mark.parametrize("broken", [
    "no-access", "no-search", "plain-file", "dangling", "symlink-loop", "fifo", "socket",
])
def test_notify_config_broken_core_directory_refuses(
    config_env: dict[str, str], base_mode: str, broken: str
) -> None:
    base = _config_base(config_env, base_mode)
    old = _notify_config(base, "claude-toolkit")
    directory = base / "harness-core"
    if broken == "plain-file":
        directory.write_text("not a directory\n", encoding="utf-8")
        directory.chmod(0o700)
    elif broken == "dangling":
        directory.symlink_to(base / "missing-directory")
    elif broken == "symlink-loop":
        directory.symlink_to(directory)
    elif broken == "fifo":
        os.mkfifo(directory)
    elif broken == "socket":
        subprocess.run(
            [sys.executable, "-c",
             "import socket; s = socket.socket(socket.AF_UNIX); s.bind('harness-core')"],
            cwd=base, check=True,
        )
    else:
        _notify_config(base, "harness-core")
        directory.chmod(0 if broken == "no-access" else 0o600)
    try:
        result = _run(DISCORD_SCRIPT, ["Broken directory"], config_env, "body")
        assert result.returncode == 2, f"{broken} core directory must refuse, not use old config"
        assert result.stdout == ""
        assert result.stderr == (
            "notify_config_invalid: invalid notify configuration directory "
            f"{directory}: {directory} is not a searchable directory\n"
        )
        assert not Path(config_env["CURL_MARKER"]).exists(), "broken core directory posted"
        marker = Path(config_env["JQ_MARKER"])
        reads = marker.read_text().splitlines() if marker.exists() else []
        assert str(old) not in reads, "old config was read after broken core directory"
    finally:
        if broken in ("no-access", "no-search"):
            directory.chmod(0o700)


def test_notify_config_empty_core_directory_falls_back(config_env: dict[str, str]) -> None:
    base = Path(config_env["XDG_CONFIG_HOME"])
    old = _notify_config(base, "claude-toolkit")
    (base / "harness-core").mkdir()
    result = _run(DISCORD_SCRIPT, ["Empty core"], config_env, "body")
    assert result.returncode == 0, f"empty core must preserve file-level fallback: {result.stderr}"
    assert result.stdout == "discord-notify: ok (204)\n"
    assert result.stderr == ""
    assert f"https://discord.invalid/{old.parent.name}" in Path(config_env["CURL_MARKER"]).read_text().splitlines()
    assert str(old) in Path(config_env["JQ_MARKER"]).read_text().splitlines()


def test_notify_config_core_lookup_error_refuses(config_env: dict[str, str]) -> None:
    base = Path(config_env["XDG_CONFIG_HOME"])
    old = _notify_config(base, "claude-toolkit")
    base.chmod(0o600)
    try:
        result = _run(DISCORD_SCRIPT, ["Lookup error"], config_env, "body")
        assert result.returncode == 2, "core lookup error must refuse, not use fallback"
        assert result.stdout == ""
        assert result.stderr == (
            "notify_config_invalid: invalid notify configuration directory "
            f"{base / 'harness-core'}: {base} is not a searchable directory\n"
        )
        assert not Path(config_env["CURL_MARKER"]).exists(), "core lookup error posted"
        marker = Path(config_env["JQ_MARKER"])
        reads = marker.read_text().splitlines() if marker.exists() else []
        assert str(old) not in reads, "old config was read after core lookup error"
    finally:
        base.chmod(0o700)


def test_notify_config_legacy_notice_names_core(config_env: dict[str, str]) -> None:
    legacy = Path(config_env["HOME"]) / "legacy.env"
    legacy.write_text("DISCORD_WEBHOOK_URL=https://discord.invalid/legacy\n", encoding="utf-8")
    config_env["WEBHOOK_ENV_FILE"] = str(legacy)
    result = _run(DISCORD_SCRIPT, ["Legacy"], config_env, "body")
    assert result.returncode == 0, result.stderr
    assert result.stderr == (
        f"discord-notify: deprecated: read {legacy} as data; move this configuration to "
        f"{config_env['XDG_CONFIG_HOME']}/harness-core/notify.json (schema: scripts/notify-sink.md)\n"
    ), "legacy notice must name the new harness-core location"


def test_notify_config_unsearchable_ancestor_refuses(config_env: dict[str, str]) -> None:
    ancestor = Path(config_env["XDG_CONFIG_HOME"])
    base = ancestor / "missing" / "nested" / "config"
    config_env["XDG_CONFIG_HOME"] = str(base)
    old = _notify_config(base, "claude-toolkit")
    legacy = Path(config_env["HOME"]) / "legacy.env"
    legacy.write_text("DISCORD_WEBHOOK_URL=https://discord.invalid/legacy\n", encoding="utf-8")
    config_env["WEBHOOK_ENV_FILE"] = str(legacy)
    ancestor.chmod(0o600)
    try:
        result = _run(DISCORD_SCRIPT, ["Unsearchable ancestor"], config_env, "body")
        assert result.returncode == 2, "unsearchable ancestor must refuse, not use fallback"
        assert result.stdout == ""
        assert result.stderr == (
            "notify_config_invalid: invalid notify configuration directory "
            f"{base / 'harness-core'}: {ancestor} is not a searchable directory\n"
        ), "refusal must name the primary directory and the blocking ancestor"
        assert not Path(config_env["CURL_MARKER"]).exists(), "unsearchable ancestor posted"
        marker = Path(config_env["JQ_MARKER"])
        reads = marker.read_text().splitlines() if marker.exists() else []
        assert str(old) not in reads, "old config was read after unsearchable ancestor"
    finally:
        ancestor.chmod(0o700)


def test_notify_config_healthy_core_does_not_call_python(config_env: dict[str, str]) -> None:
    core = _notify_config(Path(config_env["XDG_CONFIG_HOME"]), "harness-core")
    marker = Path(config_env["HOME"]) / "python-called"
    _write_executable(
        Path(config_env["PATH"].split(os.pathsep)[0]) / "python3",
        f"#!/bin/bash\nprintf called > {shlex.quote(str(marker))}\nexit 1\n",
    )
    result = _run(DISCORD_SCRIPT, ["No Python probe"], config_env, "body")
    assert not marker.exists(), "healthy primary must not call python3"
    assert result.returncode == 0, f"healthy primary must send without Python: {result.stderr}"
    assert result.stdout == "discord-notify: ok (204)\n"
    assert result.stderr == ""
    assert "https://discord.invalid/harness-core" in Path(config_env["CURL_MARKER"]).read_text().splitlines()
    assert str(core) in Path(config_env["JQ_MARKER"]).read_text().splitlines()
