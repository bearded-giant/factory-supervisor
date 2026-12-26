import json
import re
import subprocess
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import HTTPHandler, HTTPSHandler, OpenerDirector, ProxyHandler, Request, getproxies

# together under the 30 s fsup doctor gives a flow's read
KEYCHAIN_TIMEOUT, HTTP_TIMEOUT = 5, 10
LOCAL = re.compile(r"(127\.0\.0\.1|localhost)(:\d+)?")
BEARER = re.compile(r"[\w.~+/-]+=*", re.ASCII)
ERROR_WORD = re.compile(r"[\w.-]{1,60}", re.ASCII)


class FetchError(Exception):
    pass


def request(step: str, url: str) -> Request:
    try:
        made = Request(url)
    except ValueError:
        made = None
    if not made or not (made.type == "https" or (made.type == "http" and LOCAL.fullmatch(made.host or ""))):
        raise FetchError(f"{step}: the URL must be https")
    return made


def keychain(service: str, client: str) -> str:
    argv = ["security", "find-generic-password", "-s", service, "-a", client, "-w"]
    try:
        found = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=KEYCHAIN_TIMEOUT, check=False, text=True, errors="replace")
    except subprocess.TimeoutExpired:
        raise FetchError(f"Keychain: no answer in {KEYCHAIN_TIMEOUT}s") from None
    except OSError as e:
        raise FetchError(f"Keychain: security: {e.strerror}") from None
    if found.returncode:
        said = found.stderr.strip().splitlines() or [f"exit {found.returncode}"]
        raise FetchError(f"Keychain: {said[-1].rpartition(': ')[2]}")
    secret = found.stdout.removesuffix("\n")
    if not secret:
        raise FetchError("Keychain: the secret is empty")
    return secret


def call(step: str, wanted: Request) -> tuple:
    opener = OpenerDirector()
    opener.addheaders = [("User-Agent", "fsup"), ("Accept", "application/json")]
    # no redirect handler: urllib's own sends Authorization on to the new host.
    # no proxy for http: such a URL is on this machine, and the secret would leave it in the clear
    for handler in (ProxyHandler({k: v for k, v in getproxies().items() if k == "https"}), HTTPHandler(), HTTPSHandler()):
        opener.add_handler(handler)
    try:
        with opener.open(wanted, timeout=HTTP_TIMEOUT) as answer:
            return answer.status, answer.read()
    except OSError as e:
        cause = getattr(e, "reason", e)
        said = getattr(cause, "verify_message", None) or getattr(cause, "strerror", None) or cause
        raise FetchError(f"{step}: {said}") from None
    except (HTTPException, ValueError) as e:
        # the text of these can quote the request or the answer
        raise FetchError(f"{step}: {type(e).__name__}") from None


def refusal(step: str, status: int, word: str = "") -> FetchError:
    return FetchError(f"{step}: HTTP {status}{' redirect, not followed' if status // 100 == 3 else ''}{word and f' {word}'}")


def token(wanted: Request, audience: str, client: str, secret: str) -> str:
    wanted.data = urlencode({"grant_type": "client_credentials", "client_id": client, "client_secret": secret, "audience": audience}).encode()
    status, body = call("token", wanted)
    try:
        said = json.loads(body)
    except ValueError:
        said = None
    said = said if isinstance(said, dict) else {}
    bearer, word = said.get("access_token"), said.get("error")
    # a server can echo what it was sent, so only a plain word without the secret is shown
    word = word if isinstance(word, str) and ERROR_WORD.fullmatch(word) and secret not in word else ""
    if status // 100 != 2 or word:
        raise refusal("token", status, word)
    # http.client quotes a header value it refuses, token and all
    if not isinstance(bearer, str) or not BEARER.fullmatch(bearer):
        raise FetchError(f"token: HTTP {status} without a usable access_token")
    return bearer


def get(url: str, token_url: str, audience: str, client: str, service: str) -> bytes:
    wanted, minting = request("fetch", url), request("token", token_url)
    bearer = token(minting, audience, client, keychain(service, client))
    wanted.add_unredirected_header("Authorization", f"Bearer {bearer}")
    status, body = call("fetch", wanted)
    if status // 100 != 2:
        raise refusal("fetch", status)
    try:
        json.loads(body)
    except ValueError:
        raise FetchError(f"fetch: HTTP {status}, but the answer is not JSON") from None
    if bearer.encode() in body:
        raise FetchError(f"fetch: HTTP {status}, but the answer holds the token")
    return body
