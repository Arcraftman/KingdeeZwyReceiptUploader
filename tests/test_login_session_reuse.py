import json
from unittest.mock import Mock
import pytest
from KingdeeReceiptUploader.commands import login_companies as login


@pytest.fixture
def saved(tmp_path, monkeypatch):
    monkeypatch.setattr(login, "project_root", lambda: tmp_path)
    record = {"key":"company_1", "company_id":"1", "name":"test", "login_account":"account_1", "enabled":True, "session_file":"session.json"}
    state = {"company_id":"1", "dbid":"db1", "access_token":"test-token", "cookies":[], "target_url":"https://vip4-kj.kdzwy.com/"}
    (tmp_path/"session.json").write_text(json.dumps(state))
    session = Mock()
    session.headers = {}
    session.get.return_value.status_code = 200
    session.get.return_value.json.return_value = {"data":{"companyId":"1", "DBID":"db1"}}
    monkeypatch.setattr(login, "session_from_state", lambda state: session)
    return tmp_path, record, session


def test_valid_company_cookie_is_not_rewritten(saved):
    root, record, session = saved
    before = (root/"session.json").read_bytes()
    assert login.reuse_book_session(record)
    assert (root/"session.json").read_bytes() == before
    session.get.assert_called_once()
    session.close.assert_called_once()


@pytest.mark.parametrize("payload", [{"success":False}, {"data":{}}, {"data":{"companyId":"2", "DBID":"db1"}}, {"data":{"companyId":"1", "DBID":"wrong"}}])
def test_expired_or_wrong_company_session_not_reused(saved, payload):
    _, record, session = saved
    session.get.return_value.json.return_value = payload
    assert not login.reuse_book_session(record)


def test_network_failure_does_not_mean_expired_cookie(saved):
    _, record, session = saved
    session.get.side_effect = OSError("offline")
    with pytest.raises(OSError):
        login.reuse_book_session(record)
    session.close.assert_called_once()


def test_start_reuses_session_without_login_discovery_or_browser(saved, monkeypatch):
    root, record, _ = saved
    (root/"runtime/registry").mkdir(parents=True)
    (root/"config").mkdir()
    registry = root/"runtime/registry/accountbooks.json"
    registry.write_text(json.dumps({"version":2,"accountbooks":[record]}))
    (root/"config/kdzwy.json").write_text(json.dumps({"accounts":[{"key":"account_1"}]}))
    def forbidden(*args, **kwargs):
        pytest.fail("Valid session must skip login and discovery")
    monkeypatch.setattr(login, "login_account", forbidden)
    monkeypatch.setattr(login, "discover", forbidden)
    monkeypatch.setattr(login, "book_session", forbidden)
    console = Mock()
    monkeypatch.setattr(login, "console", console)
    before = registry.read_bytes()
    assert login.main(argv=["--mode","start"]) == 0
    console.assert_called_once_with([record])
    assert registry.read_bytes() == before


@pytest.mark.parametrize("refresh", [False, True])
def test_expired_or_forced_refresh_runs_login(saved, monkeypatch, refresh):
    root, record, session = saved
    (root/"runtime/registry").mkdir(parents=True)
    (root/"config").mkdir()
    (root/"runtime/registry/accountbooks.json").write_text(json.dumps({"accountbooks":[record]}))
    (root/"config/kdzwy.json").write_text(json.dumps({"accounts":[{"key":"account_1"}]}))
    if not refresh:
        session.get.return_value.status_code = 401
    log_in = Mock(return_value=(session, "https://gj.kdzwy.com", {}))
    monkeypatch.setattr(login, "login_account", log_in)
    monkeypatch.setattr(login, "discover", lambda *a: [{"companyId":"1", "companyName":"test"}])
    book = Mock(return_value=record)
    monkeypatch.setattr(login, "book_session", book)
    assert login.main(argv=["--mode","login_companies"] + (["--refresh"] if refresh else [])) == 0
    log_in.assert_called_once()
    book.assert_called_once()
    if refresh:
        session.get.assert_not_called()
