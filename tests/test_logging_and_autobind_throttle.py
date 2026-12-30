from __future__ import annotations

import asyncio
import importlib
import sys
import types
from pathlib import Path

import pytest

from qzone_bridge.astrbot_logging import _StandaloneLogger
from qzone_bridge.controller import QzoneDaemonController


def _load_main_module(monkeypatch: pytest.MonkeyPatch):
    import tests.test_security_hardening as tsh

    tsh._install_astrbot_stubs(monkeypatch)
    sys.modules.pop("main", None)
    return importlib.import_module("main")


def test_open_daemon_log_file_rotates_oversized_log(tmp_path: Path) -> None:
    controller = QzoneDaemonController(plugin_root=tmp_path, data_dir=tmp_path / "data")
    log_path = controller._daemon_log_path()
    log_path.write_bytes(b"x" * (6 * 1024 * 1024))

    opened_path, handle = controller._open_daemon_log_file()
    try:
        assert opened_path == log_path
    finally:
        handle.close()

    backup = log_path.with_name("daemon.log.1")
    assert backup.exists()
    assert backup.stat().st_size == 6 * 1024 * 1024
    assert log_path.stat().st_size == 0


def test_standalone_logger_caps_stderr_file_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log_path = tmp_path / "daemon.log"
    monkeypatch.setenv("QZONE_DAEMON_LOG_MAX_BYTES", "1024")
    logger = _StandaloneLogger("test_cap")
    with log_path.open("a+", encoding="utf-8", buffering=1) as handle:
        monkeypatch.setattr(sys, "stderr", handle)
        for i in range(60):
            logger.info("line %s " + ("A" * 80), i)
    assert log_path.stat().st_size <= 2048


def test_aiocqhttp_capture_auto_bind_failure_has_cooldown_and_throttles_warnings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main = _load_main_module(monkeypatch)
    plugin = object.__new__(main.QzoneStablePlugin)
    plugin.settings = types.SimpleNamespace(
        auto_bind_cookie=True,
        auto_start_daemon=False,
        cookie_domain="user.qzone.qq.com",
        read_prob=0.0,
        ignore_groups=set(),
    )
    plugin._auto_bind_bootstrap_task = None
    plugin._auto_bind_bootstrap_succeeded = False
    plugin._cookie_lock = None

    fetch_calls = []
    warnings = []

    class _Bot:
        async def get_cookies(self, domain=""):
            fetch_calls.append(domain)
            return {}

    class _Event:
        bot = _Bot()

    plugin._capture_onebot_client = lambda event=None: _Bot()
    plugin._prewarm_daemon_if_cookie_ready = lambda trigger: asyncio.sleep(0)

    class _Controller:
        async def get_status(self, probe_daemon=False):
            return {"cookie_count": 0, "needs_rebind": True}

    plugin.controller = _Controller()
    async def fake_fetch_cookie_text(bot, domain=""):
        fetch_calls.append(domain)
        return ""

    monkeypatch.setattr(main, "fetch_cookie_text", fake_fetch_cookie_text)
    monkeypatch.setattr(main, "AUTO_BIND_RETRY_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(
        main.logger,
        "warning",
        lambda msg, *args, **kwargs: warnings.append(str(msg) % args if args else str(msg)),
    )

    async def scenario():
        for _ in range(5):
            await plugin.qzone_capture_aiocqhttp_client(_Event())
            task = plugin._auto_bind_bootstrap_task
            if task is not None:
                await task

    asyncio.run(scenario())

    assert len(fetch_calls) == main.AUTO_BIND_RETRY_ATTEMPTS
    assert len(warnings) == 1
