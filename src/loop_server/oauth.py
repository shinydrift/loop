"""Signing in to a service that someone connected, the way the MCP standard describes.

The library's own sign-in opens a browser on the server and waits for it. Here, people open a link
and come back to a page of loop, so only the library's readers of the service's answers are used.
"""

import base64
import hashlib
import json
import time
from collections.abc import Collection
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx2
from mcp.client.auth import OAuthFlowError
from mcp.client.auth import utils as library
from mcp.shared.auth import OAuthClientMetadata, OAuthMetadata, OAuthToken
from mcp.shared.auth_utils import check_resource_allowed, resource_url_from_server_url
from mcp.types import LATEST_PROTOCOL_VERSION

from loop_server.public import is_allowed

HELLO = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": LATEST_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "loop", "version": "1"},
    },
}
METHODS = ("none", "client_secret_post", "client_secret_basic")


class Failed(Exception):
    """The message is meant for people."""


@dataclass(frozen=True)
class Service:
    """How a service signs people in."""

    issuer: str
    metadata: OAuthMetadata
    resource: str
    scope: str | None


@dataclass(frozen=True)
class App:
    """What loop is at that sign-in. Kept from the start of a sign-in to its end, and to renew."""

    issuer: str
    authorize_url: str
    token_url: str
    names_issuer: bool
    resource: str
    scope: str | None
    redirect: str
    client_id: str
    client_secret: str | None
    method: str

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    def link(self, state: str, verifier: str) -> str:
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        query = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect,
            "state": state,
            "code_challenge": challenge.decode().rstrip("="),
            "code_challenge_method": "S256",
            "resource": self.resource,
        }
        if self.scope:
            query["scope"] = self.scope
            if "offline_access" in self.scope.split():
                query["prompt"] = "consent"
        joint = "&" if urlsplit(self.authorize_url).query else "?"
        link = f"{self.authorize_url}{joint}{urlencode(query)}"
        # These would end the link early in Slack.
        return link.replace("|", "%7C").replace(">", "%3E").replace("<", "%3C")

    def check_issuer(self, named: str | None) -> None:
        """Else another service could pass its own code off as one from here."""
        is_wrong = self.names_issuer if named is None else named != self.issuer
        if is_wrong:
            raise Failed("The answer did not come from the service that the link was for.")

    async def redeem(self, http: httpx2.AsyncClient, code: str, verifier: str) -> dict[str, Any]:
        found = await self._token(
            http,
            grant_type="authorization_code",
            code=code,
            redirect_uri=self.redirect,
            code_verifier=verifier,
        )
        if found is None:
            raise Failed("The service did not accept the sign-in.")
        return found

    async def renew(self, http: httpx2.AsyncClient, refresh_token: str) -> dict[str, Any] | None:
        """New tokens, or None if the sign-in has ended."""
        found = await self._token(http, grant_type="refresh_token", refresh_token=refresh_token)
        # Without a new one, the old one goes on working.
        return found and {"refresh_token": refresh_token, **found}

    async def _token(self, http: httpx2.AsyncClient, **form: str) -> dict[str, Any] | None:
        headers = {"Accept": "application/json"}
        form["resource"] = self.resource
        if self.method == "client_secret_basic":
            pair = f"{quote(self.client_id, safe='')}:{quote(self.client_secret or '', safe='')}"
            headers["Authorization"] = f"Basic {base64.b64encode(pair.encode()).decode()}"
        else:
            form["client_id"] = self.client_id
            if self.method == "client_secret_post":
                form["client_secret"] = self.client_secret or ""
        reply = await http.post(self.token_url, data=form, headers=headers)
        if reply.status_code in (400, 401) and _error(reply) == "invalid_grant":
            return None
        if reply.status_code != 200:
            # Never the whole answer, as it could repeat a secret.
            raise RuntimeError(f"no token: {reply.status_code} {_error(reply)}")
        token = OAuthToken.model_validate_json(reply.content)
        found: dict[str, Any] = {"access_token": token.access_token}
        if token.refresh_token:
            found["refresh_token"] = token.refresh_token
        if token.expires_in is not None:
            found["ends_at"] = time.time() + token.expires_in
        return found


def _error(reply: httpx2.Response) -> str:
    try:
        return str(reply.json().get("error"))[:60]
    except (ValueError, AttributeError):
        return "no reason"


async def find_service(
    http: httpx2.AsyncClient, url: str, internal: Collection[str]
) -> Service | None:
    """None if it does not say how, so people need a key."""

    async def get(address: str) -> httpx2.Response | None:
        if not is_allowed(address, internal):
            return None
        try:
            return await http.send(library.create_oauth_metadata_request(address))
        except httpx2.HTTPError:
            return None

    headers = {"Accept": "application/json, text/event-stream"}
    first = await http.post(url, json=HELLO, headers=headers)
    if first.is_redirect:
        where = first.headers.get("location", "elsewhere")
        raise Failed(f"This address leads on to {where}. Use the address where it ends.")
    named = library.extract_resource_metadata_from_www_auth(first)
    about = None
    for address in library.build_protected_resource_metadata_discovery_urls(named, url):
        reply = await get(address)
        if reply and (about := await library.handle_protected_resource_response(reply)):
            break
    resource = resource_url_from_server_url(url)
    if about:
        if not check_resource_allowed(resource, str(about.resource)):
            raise Failed("The service names another address than this one for its sign-in.")
        resource = str(about.resource)
    issuer = str(about.authorization_servers[0]) if about else None
    for address in library.build_oauth_authorization_server_metadata_discovery_urls(issuer, url):
        reply = await get(address)
        _, metadata = await library.handle_auth_metadata_response(reply) if reply else (True, None)
        if metadata is None:
            continue
        if issuer and not library.issuers_match(str(metadata.issuer), issuer):
            raise Failed("The service's sign-in names itself differently than the service does.")
        for one in (metadata.authorization_endpoint, metadata.token_endpoint):
            if not is_allowed(str(one), internal):
                raise Failed("The service's sign-in is not at a safe address.")
        methods = metadata.code_challenge_methods_supported
        if methods is not None and "S256" not in methods:
            raise Failed("The service's sign-in lacks a protection that loop needs (PKCE).")
        asked = library.extract_scope_from_www_auth(first)
        scope = library.get_client_metadata_scopes(
            asked, about, metadata, ["authorization_code", "refresh_token"]
        )
        return Service(str(metadata.issuer), metadata, resource, scope)
    return None


def about_loop(redirect: str, scope: str | None = None, method: str = "none"):
    """What loop tells a service about itself."""
    return OAuthClientMetadata(
        client_name="loop",
        redirect_uris=[redirect],
        token_endpoint_auth_method=method,
        application_type="web" if redirect.startswith("https") else "native",
        scope=scope,
    )


async def become_known(
    http: httpx2.AsyncClient,
    service: Service,
    redirect: str,
    page: str | None,
    internal: Collection[str],
) -> App | None:
    """page: where the service can read about loop, if that is on the internet. None if someone has
    to set up an app there by hand."""
    metadata = service.metadata
    if library.should_use_client_metadata_url(metadata, page):
        return as_app(service, redirect, page)
    endpoint = metadata.registration_endpoint
    if not endpoint or not is_allowed(str(endpoint), internal):
        return None
    known = metadata.token_endpoint_auth_methods_supported or ["client_secret_basic"]
    method = next((one for one in METHODS if one in known), "none")
    request = library.create_client_registration_request(
        metadata, about_loop(redirect, service.scope, method), service.issuer
    )
    reply = await http.send(request)
    if reply.status_code not in (200, 201):
        # Some let only the apps they know register.
        return None
    try:
        made = await library.handle_registration_response(reply)
    except OAuthFlowError:
        return None
    given = made.token_endpoint_auth_method or (
        "client_secret_basic" if made.client_secret else "none"
    )
    if given not in METHODS:
        return None
    return as_app(service, redirect, made.client_id, made.client_secret, given)


def as_app(
    service: Service,
    redirect: str,
    client_id: str,
    client_secret: str | None = None,
    method: str | None = None,
) -> App:
    metadata = service.metadata
    if method is None:
        known = metadata.token_endpoint_auth_methods_supported or ["client_secret_basic"]
        with_secret = "client_secret_basic" if METHODS[2] in known else "client_secret_post"
        method = with_secret if client_secret else "none"
    return App(
        issuer=service.issuer,
        authorize_url=str(metadata.authorization_endpoint),
        token_url=str(metadata.token_endpoint),
        names_issuer=bool(metadata.authorization_response_iss_parameter_supported),
        resource=service.resource,
        scope=service.scope,
        redirect=redirect,
        client_id=client_id,
        client_secret=client_secret,
        method=method,
    )
