"""Bungie OAuth flow for the terminal.

Bungie requires an HTTPS redirect URL, so this spins up a local HTTPS server on
port 7777 using a self-signed certificate (generated once via the system
`openssl`). The browser warns about the certificate — that's expected; proceed
past it. If the local server can't run, the flow falls back to pasting the
redirected URL manually.

Tokens are persisted under the GhostGPT home directory.
"""

import http.server
import secrets
import shutil
import ssl
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any

import httpx

from ghostgpt.config import settings

BUNGIE_AUTH_URL = "https://www.bungie.net/en/OAuth/Authorize"
BUNGIE_TOKEN_URL = "https://www.bungie.net/platform/app/oauth/token/"
CALLBACK_PORT = 7777


def _token_file() -> Path:
    return settings.ghostgpt_home / "tokens.json"


def _tls_dir() -> Path:
    return settings.ghostgpt_home / "tls"


def load_tokens() -> dict[str, Any] | None:
    path = _token_file()
    if path.exists():
        import json

        return json.loads(path.read_text())
    return None


def save_tokens(tokens: dict[str, Any]) -> None:
    import json

    path = _token_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(tokens, indent=2))


def is_token_expired(tokens: dict[str, Any]) -> bool:
    return time.time() >= tokens.get("expires_at", 0) - 60


async def refresh_access_token(tokens: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient() as client:
        r = await client.post(
            BUNGIE_TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": tokens["refresh_token"],
                "client_id": settings.bungie_client_id,
                "client_secret": settings.bungie_client_secret,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        r.raise_for_status()
        data = r.json()

    tokens["access_token"] = data["access_token"]
    tokens["refresh_token"] = data.get("refresh_token", tokens["refresh_token"])
    tokens["expires_at"] = int(time.time()) + data["expires_in"]
    save_tokens(tokens)
    return tokens


def _tls_context() -> ssl.SSLContext | None:
    cert, key = _tls_dir() / "cert.pem", _tls_dir() / "key.pem"
    if not (cert.exists() and key.exists()):
        if shutil.which("openssl") is None:
            return None
        _tls_dir().mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048",
                "-keyout", str(key), "-out", str(cert),
                "-days", "825", "-nodes", "-subj", "/CN=localhost",
            ],
            capture_output=True,
        )
        if result.returncode != 0:
            return None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile=cert, keyfile=key)
    return context


def _wait_for_oauth_code(expected_state: str, timeout: float = 180.0) -> str | None:
    tls = _tls_context()
    if tls is None:
        return None

    code_holder: dict[str, str] = {}
    done = threading.Event()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            if params.get("code") and params.get("state") == expected_state:
                code_holder["code"] = params["code"]
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(
                    b"<html><body style='font-family:sans-serif;padding:2rem'>"
                    b"<h2>Authentication successful!</h2>"
                    b"<p>You can close this tab and return to the terminal.</p>"
                    b"</body></html>"
                )
                done.set()
            else:
                self.send_response(400)
                self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    try:
        server = http.server.HTTPServer(("localhost", CALLBACK_PORT), _Handler)
    except OSError:
        return None
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    done.wait(timeout=timeout)
    server.shutdown()
    return code_holder.get("code")


def _manual_code_entry(expected_state: str) -> str:
    print(
        "\nCouldn't capture the redirect automatically.\n"
        "After authorizing, your browser was sent to a localhost URL (it may show\n"
        "an error page — that's fine). Copy the FULL URL and paste it here."
    )
    pasted = input("Redirect URL: ").strip()
    params = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(pasted).query))
    if params.get("state") != expected_state:
        raise RuntimeError("State mismatch — possible stale or tampered redirect. Try again.")
    if "code" not in params:
        raise RuntimeError("No authorization code in that URL. Try again.")
    return params["code"]


async def authenticate() -> dict[str, Any]:
    """Full OAuth dance: open browser, capture callback, exchange code, resolve
    the Destiny membership."""
    from ghostgpt.bungie_service import BungieService

    state = secrets.token_hex(16)
    auth_url = (
        f"{BUNGIE_AUTH_URL}"
        f"?client_id={settings.bungie_client_id}"
        f"&response_type=code"
        f"&state={state}"
    )

    print("\nOpening Bungie login in your browser...")
    print(f"If it doesn't open automatically, visit:\n  {auth_url}\n")
    print(
        "Note: the browser may warn about a self-signed localhost certificate —\n"
        "choose Advanced -> Proceed."
    )
    webbrowser.open(auth_url)

    code = _wait_for_oauth_code(state) or _manual_code_entry(state)

    async with httpx.AsyncClient() as client:
        r = await client.post(
            BUNGIE_TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": settings.bungie_client_id,
                "client_secret": settings.bungie_client_secret,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        r.raise_for_status()
        token_data = r.json()

    tokens: dict[str, Any] = {
        "access_token": token_data["access_token"],
        "refresh_token": token_data["refresh_token"],
        "expires_at": int(time.time()) + token_data["expires_in"],
    }

    async with BungieService(tokens["access_token"], settings.bungie_api_key) as service:
        memberships_response = await service.get_memberships()

    all_memberships = memberships_response.get("destinyMemberships", [])
    primary_id = memberships_response.get("primaryMembershipId")
    membership = None
    if primary_id:
        membership = next((m for m in all_memberships if m["membershipId"] == primary_id), None)
    if not membership and all_memberships:
        membership = all_memberships[0]
    if not membership:
        raise RuntimeError("No Destiny 2 membership found on this account.")

    tokens["membership_type"] = membership["membershipType"]
    tokens["membership_id"] = membership["membershipId"]
    tokens["display_name"] = membership.get("bungieGlobalDisplayName", "Guardian")

    save_tokens(tokens)
    print(f"Authenticated as {tokens['display_name']}.\n")
    return tokens
