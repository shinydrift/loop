"""Signing in to Microsoft: the link a person opens, and the tokens it ends in."""

import base64
import hashlib
import time
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

import aiohttp

from loop_server.config import Settings

LOGIN = "https://login.microsoftonline.com"
API = "https://graph.microsoft.com/v1.0"

# Microsoft does have a permission for drafts that does not allow sending. Never ask for Mail.Send.
MAIL = "Mail.ReadWrite"
SCOPES = ("offline_access", "User.Read", MAIL)


class MicrosoftRefused(Exception):
    """The message is meant for the person."""


class MicrosoftSignIn:
    def __init__(
        self, settings: Settings, redirect: str, login: str = LOGIN, api: str = API
    ) -> None:
        self.settings = settings
        self.redirect = as_microsoft_takes_it(redirect)
        self.site = f"{login}/{settings.outlook_tenant}/oauth2/v2.0"
        self.api = api

    def link(self, state: str, verifier: str) -> str:
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        query = {
            "client_id": self.settings.outlook_client_id,
            "redirect_uri": self.redirect,
            "response_type": "code",
            "response_mode": "query",
            "scope": " ".join(SCOPES),
            "code_challenge": challenge.decode().rstrip("="),
            "code_challenge_method": "S256",
            "state": state,
            "prompt": "select_account",
        }
        return f"{self.site}/authorize?{urlencode(query)}"

    async def redeem(self, code: str, verifier: str) -> dict[str, Any]:
        """The tokens for the code that Microsoft sent the person back with."""
        answer = await self._trade(
            grant_type="authorization_code",
            code=code,
            code_verifier=verifier,
            redirect_uri=self.redirect,
        )
        if "refresh_token" not in answer or "access_token" not in answer:
            raise MicrosoftRefused(f"Microsoft gave no token: {answer.get('error', 'no reason')}")
        # Written with or without the address of the API before it.
        if MAIL.lower() not in {
            one.rpartition("/")[2].lower() for one in answer.get("scope", "").split()
        }:
            raise MicrosoftRefused("Microsoft did not allow loop to read mail and save drafts")
        return answer

    async def renew(self, refresh_token: str) -> dict[str, Any] | None:
        """New tokens, or None if the sign-in has ended."""
        answer = await self._trade(grant_type="refresh_token", refresh_token=refresh_token)
        if answer.get("error") == "invalid_grant":
            return None
        if "access_token" not in answer:
            # Such as when the secret of the app has run out. People need not sign in again then.
            raise RuntimeError(f"Microsoft did not renew a sign-in: {answer.get('error')}")
        # It can leave out the new refresh token. The old one goes on working.
        return {"refresh_token": refresh_token, **answer}

    async def addresses(self, token: str) -> list[str]:
        """Of whoever signed in, with that of their inbox first."""
        headers = {"Authorization": f"Bearer {token}"}
        async with _session() as session:
            url = f"{self.api}/me?$select=mail,userPrincipalName"
            async with session.get(url, headers=headers) as reply:
                reply.raise_for_status()
                found = addresses_in(await reply.json())
            url = f"{self.api}/me/mailFolders/inbox?$select=id"
            async with session.get(url, headers=headers) as reply:
                if reply.status == 404:
                    raise MicrosoftRefused("That account has no Outlook inbox")
                reply.raise_for_status()
        return found

    async def _trade(self, **values: str) -> dict[str, Any]:
        form = {
            "client_id": self.settings.outlook_client_id,
            "client_secret": self.settings.outlook_client_secret.get_secret_value(),
            "scope": " ".join(SCOPES),
            **values,
        }
        async with _session() as session, session.post(f"{self.site}/token", data=form) as reply:
            if reply.status >= 500:
                reply.raise_for_status()
            answer = await reply.json()
        # As a moment in time, because it is read much later.
        if "access_token" in answer:
            answer["ends_at"] = time.time() + float(answer["expires_in"])
        return answer


def addresses_in(account: dict[str, Any]) -> list[str]:
    """Personal accounts often have only the second."""
    return [one for name in ("mail", "userPrincipalName") if (one := account.get(name))]


def as_microsoft_takes_it(redirect: str) -> str:
    """Its page for apps takes http only for "localhost", and not for the same by its number."""
    parts = urlsplit(redirect)
    if parts.scheme == "http" and parts.hostname == "127.0.0.1":
        port = f":{parts.port}" if parts.port else ""
        parts = parts._replace(netloc=f"localhost{port}")
    return urlunsplit(parts)


def _session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=30))
