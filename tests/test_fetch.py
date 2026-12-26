import json
import shlex
import subprocess
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest
from conftest import recorded
from test_sources_flow import flowing, read

from fsup import cli, fetch
from fsup.runner import first_line

SECRET, TOKEN = "acme+secret/&=1", "acme.token-1"
GRANT = {"access_token": TOKEN, "token_type": "Bearer", "expires_in": 900}
STATE = b'{ "orders": [ {"id": 41} ],\n  "note": "caf\xc3\xa9" }\n'


class Answers(BaseHTTPRequestHandler):
    def answer(self):
        site = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        site.seen.append((self.command, self.path, self.headers, body))
        said = site.answers.get(self.path, (404, "{}"))
        if said is None:
            site.over.wait(10)
            return
        status, text = said
        self.send_response(status)
        if status // 100 == 3:
            self.send_header("Location", f"{site.url}/elsewhere")
        self.end_headers()
        self.wfile.write(text if isinstance(text, bytes) else text.encode())

    do_GET = do_POST = answer

    def log_message(self, *args):  # pylint: disable=arguments-differ
        pass


@pytest.fixture
def site(fake):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Answers)
    server.daemon_threads = True
    server.url = f"http://127.0.0.1:{server.server_port}"
    server.seen, server.over = [], threading.Event()
    server.answers = {"/token": (200, json.dumps(GRANT)), "/state": (200, STATE), "/elsewhere": (200, json.dumps(GRANT))}
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield server
    server.over.set()
    server.shutdown()
    server.server_close()


def argv(site, url=None, token_url=None, client="acme-reader"):
    options = ["--token-url", token_url or f"{site.url}/token", "--audience", "https://app.example.com", "--client", client, "--keychain", "acme-orders"]
    return ["fetch", url or f"{site.url}/state", *options]


def paths(site):
    return [path for _, path, _, _ in site.seen]


def failure(site, capfd, **changes):
    args = argv(site, **changes)
    assert cli.main(args) == 1
    out, err = capfd.readouterr()
    with pytest.raises(fetch.FetchError) as e:
        fetch.get(args[1], *args[3::2])
    for text in (err, "".join(traceback.format_exception(e.value))):
        assert SECRET not in text and TOKEN not in text
    assert out == "" and err.count("\n") == 1 and first_line(err) == err.strip()
    return err.strip()


def test_fetch_prints_the_answer_as_it_came(site, fake, capfdbinary):
    assert cli.main(argv(site)) == 0
    assert capfdbinary.readouterr() == (STATE, b"")
    (method, path, headers, body), (method_2, path_2, headers_2, _) = site.seen
    assert (method, path, headers["Content-Type"]) == ("POST", "/token", "application/x-www-form-urlencoded")
    assert parse_qs(body) == {
        "grant_type": ["client_credentials"],
        "client_id": ["acme-reader"],
        "client_secret": [SECRET],
        "audience": ["https://app.example.com"],
    }
    assert (method_2, path_2, headers_2["Authorization"]) == ("GET", "/state", f"Bearer {TOKEN}")
    assert fake.argvs() == [["security", "find-generic-password", "-s", "acme-orders", "-a", "acme-reader", "-w"]]


@pytest.mark.parametrize(
    "path, status, text, line",
    [
        ("/token", 401, '{"error": "invalid_client", "error_description": "no such client"}', "token: HTTP 401 invalid_client"),
        ("/token", 401, json.dumps({"error": SECRET}), "token: HTTP 401"),
        ("/token", 401, json.dumps({"error": f"bad secret {SECRET}"}), "token: HTTP 401"),
        ("/token", 500, "<html>down</html>", "token: HTTP 500"),
        ("/token", 200, '{"error": "access_denied"}', "token: HTTP 200 access_denied"),
        ("/token", 200, "<html>sign in</html>", "token: HTTP 200 without a usable access_token"),
        ("/token", 200, "[]", "token: HTTP 200 without a usable access_token"),
        ("/token", 200, json.dumps({"access_token": f"{TOKEN}\r\nX-Acme: 1"}), "token: HTTP 200 without a usable access_token"),
        ("/token", 200, json.dumps({"access_token": f"{TOKEN}\u2713"}), "token: HTTP 200 without a usable access_token"),
        ("/state", 403, '{"error": "forbidden"}', "fetch: HTTP 403"),
        ("/state", 200, "<html>sign in</html>", "fetch: HTTP 200, but the answer is not JSON"),
        ("/state", 204, "", "fetch: HTTP 204, but the answer is not JSON"),
        ("/state", 200, json.dumps({"authorization": f"Bearer {TOKEN}"}), "fetch: HTTP 200, but the answer holds the token"),
    ],
)
def test_a_failure_is_one_line_that_names_its_step(site, capfd, path, status, text, line):
    site.answers[path] = (status, text)
    assert failure(site, capfd) == line


def test_a_secret_sent_back_as_the_error_word_is_not_shown(site, capfd, monkeypatch):
    monkeypatch.setattr(fetch, "keychain", lambda service, client: "acme-plain-secret")
    site.answers["/token"] = (401, '{"error": "acme-plain-secret"}')
    assert failure(site, capfd) == "token: HTTP 401"


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("path, step", [("/token", "token"), ("/state", "fetch")])
def test_a_redirect_is_a_failure_and_never_followed(site, capfd, path, step, status):
    site.answers[path] = (status, "{}")
    assert failure(site, capfd) == f"{step}: HTTP {status} redirect, not followed"
    assert "/elsewhere" not in paths(site) and ("/state" in paths(site)) == (step == "fetch")


@pytest.mark.parametrize(
    "url",
    [
        "http://app.example.com/state",
        "http://localhost@app.example.com/state",
        "http://localhost:80@app.example.com/state",
        "http://localhost.example.com/state",
        "ftp://localhost/state",
        "file:///etc/hosts",
        "app.example.com/state",
    ],
)
def test_a_url_that_is_not_https_is_refused_before_the_secret_is_read(site, fake, capfd, url):
    assert failure(site, capfd, url=url) == "fetch: the URL must be https"
    assert failure(site, capfd, token_url=url) == "token: the URL must be https"
    assert not fake.argvs() and not site.seen


def test_a_proxy_for_http_never_gets_the_secret(site, capfd, monkeypatch):
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("http_proxy", f"{site.url}/proxy")
    assert cli.main(argv(site)) == 0
    assert paths(site) == ["/token", "/state"]


def test_a_secret_the_keychain_does_not_have(site, capfd, monkeypatch):
    assert failure(site, capfd, client="nobody") == "Keychain: The specified item could not be found in the keychain."
    monkeypatch.setenv("PATH", "")
    assert failure(site, capfd) == "Keychain: security: No such file or directory"
    assert not site.seen


@pytest.mark.parametrize("path, step", [("/token", "token"), ("/state", "fetch")])
def test_a_host_that_does_not_answer(site, capfd, monkeypatch, path, step):
    assert fetch.KEYCHAIN_TIMEOUT + 2 * fetch.HTTP_TIMEOUT < 30
    monkeypatch.setattr(fetch, "HTTP_TIMEOUT", 0.2)
    site.answers[path] = None
    assert failure(site, capfd) == f"{step}: timed out"


def test_a_missing_option_is_one_line(capfd):
    with pytest.raises(SystemExit) as e:
        cli.main(["fetch", "https://app.example.com/state", "--token-url", "https://auth.example.com/token", "--client", "acme-reader"])
    assert e.value.code == 2
    assert capfd.readouterr().err == "fsup fetch: the following arguments are required: --audience, --keychain\n"


async def test_a_flow_reads_through_fetch(site):
    site.answers["/state"] = (200, recorded("flow_faults.json"))
    cfg = flowing(read=shlex.join([sys.executable, "-m", "fsup.cli", *argv(site)]))
    feed = await read("units", cfg, process="shop/guard")
    assert feed.error is None and len(feed.rows) == 6
    site.answers["/token"] = (401, '{"error": "invalid_client"}')
    feed = await read("units", cfg, process="shop/guard")
    assert feed.stale() == "failed: token: HTTP 401 invalid_client"


def test_fetch_starts_without_textual():
    code = "import sys, fsup.cli, fsup.fetch; sys.exit('textual' in sys.modules or 'rich' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0
