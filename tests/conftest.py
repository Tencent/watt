# -*- coding: utf-8 -*-
"""Root pytest hooks."""

import os
import secrets
from contextlib import contextmanager
from pathlib import Path

import pytest

@pytest.fixture
def chromium_page():
    """A fresh browser for the real shell, with external requests disabled."""
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        chrome = Path(os.environ.get("ProgramFiles", ""), "Google/Chrome/Application/chrome.exe")
        if not chrome.is_file():
            chrome = Path(pw.chromium.executable_path)
        if not chrome.is_file():
            pytest.skip("No local Chrome or Playwright Chromium")
        with pw.chromium.launch(executable_path=chrome, headless=True) as browser:
            page = browser.new_page(viewport={"width": 1650, "height": 1020}, reduced_motion="reduce")
            page.set_default_timeout(8000)
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith("http://127.0.0.1:") else r.abort())
            yield page


@pytest.fixture
def open_shell(chromium_page):
    from watt.webui.server import start_static_server

    @contextmanager
    def serve(api, bus):
        token = secrets.token_urlsafe()
        server, url = start_static_server(api=api, event_bus=bus, auth_token=token)
        try:
            with chromium_page.expect_response(lambda r: "/api/events?" in r.url):
                chromium_page.goto(url + "#watt_token=" + token)
            yield chromium_page
        finally:
            chromium_page.close()
            bus.close()
            server.shutdown()
            server.server_close()

    return serve


@pytest.fixture(autouse=True, scope="session")
def _isolated_analysis_caches(tmp_path_factory):
    """Discard caches for generated test projects with the rest of the pytest data."""
    from watt.tools import wav_analysis, wwu_index

    with pytest.MonkeyPatch.context() as patch:
        cache = tmp_path_factory.mktemp("wwu-index")
        patch.setattr(wwu_index, "get_cache_dir", lambda: cache)
        audio = tmp_path_factory.mktemp("wav-analysis")
        patch.setattr(wav_analysis, "get_cache_dir", lambda: audio)
        yield


@pytest.fixture(autouse=True, scope="session")
def _isolated_mono_recovery(tmp_path_factory):
    from watt.core import mono_recovery

    with pytest.MonkeyPatch.context() as patch:
        directory = tmp_path_factory.mktemp("mono-recovery")
        patch.setattr(mono_recovery, "get_user_data_dir", lambda: directory)
        yield


@pytest.fixture(autouse=True, scope="session")
def _isolated_history_store(tmp_path_factory):
    """Redirect operation-history writes to a temp dir for the test session.

    WebRuntime history hooks fire in any test that runs a tool; without this
    they would append fake records to the real user-data history store.
    """
    try:
        import watt.core.history as history_mod
        from watt.core.history.store import HistoryStore
    except Exception:
        yield
        return
    history_mod._store = HistoryStore(base_dir=tmp_path_factory.mktemp("watt-test-history"))
    yield
    history_mod._store = None


