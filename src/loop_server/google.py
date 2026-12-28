"""Signing in to Google: the link a person opens, and the token it ends in."""

import base64
import hashlib
import json
import time
from typing import Any
from urllib.parse import urlencode

import aiohttp

from loop_server.config import GmailClientSettings, Settings
from loop_server.people import as_person

TOKEN_URL = "https://oauth2.googleapis.com/token"
LOGIN_URL = "https://accounts.google.com/o/oauth2/v2/auth"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")

# Google has no permission for drafts alone: "compose" would also allow sending. Only gmail.py
# uses what these allow, so keep it free of any send call.
SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
)


class GoogleRefused(Exception):
    """The message is meant for the person."""


class GoogleSignIn:
    def __init__(
        self, settings: GmailClientSettings | Settings, redirect: str, token_url: str = TOKEN_URL
    ) -> None:
        self.settings = settings
        self.redirect = redirect
        self.token_url = token_url

    def link(self, state: str, verifier: str) -> str:
        return self._link(
            state, verifier, SCOPES, access_type="offline", prompt="select_account consent"
        )

    def _link(self, state: str, verifier: str, scopes: tuple[str, ...], **more: str) -> str:
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        query = {
            "client_id": self.settings.gmail_client_id,
            "redirect_uri": self.redirect,
            "response_type": "code",
            "scope": " ".join(scopes),
            "code_challenge": challenge.decode().rstrip("="),
            "code_challenge_method": "S256",
            "state": state,
            **more,
        }
        return f"{LOGIN_URL}?{urlencode(query)}"

    async def redeem(self, code: str, verifier: str) -> str:
        """A refresh token for the code that Google sent the person back with."""
        answer = await self._trade(code, verifier)
        if "refresh_token" not in answer:
            raise GoogleRefused(f"Google gave no token: {answer.get('error', 'no reason')}")
        if missing := set(SCOPES) - set(answer.get("scope", "").split()):
            raise GoogleRefused(f"Please tick every permission. Missing: {', '.join(missing)}")
        return answer["refresh_token"]

    async def _trade(self, code: str, verifier: str) -> dict[str, Any]:
        form = {
            "client_id": self.settings.gmail_client_id,
            "client_secret": self.settings.gmail_client_secret.get_secret_value(),
            "code": code,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": self.redirect,
        }
        async with (
            aiohttp.ClientSession(
                trust_env=True, timeout=aiohttp.ClientTimeout(total=30)
            ) as session,
            session.post(self.token_url, data=form) as response,
        ):
            return await response.json()


class GoogleIdentity(GoogleSignIn):
    """Only asks Google who somebody is, and keeps nothing that it gives."""

    def link(self, state: str, verifier: str) -> str:
        return self._link(state, verifier, ("openid", "email"), prompt="select_account")

    async def person(self, code: str, verifier: str) -> str:
        """The address of whoever signed in, if Google answers for it."""
        answer = await self._trade(code, verifier)
        if "id_token" not in answer:
            raise GoogleRefused(f"Google did not sign you in: {answer.get('error', 'no reason')}")
        # Not checked with Google's keys, as it came straight from Google over https.
        body = answer["id_token"].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if (
            claims["iss"] not in ISSUERS
            or claims["aud"] != self.settings.gmail_client_id
            or claims["exp"] < time.time()
        ):
            raise ValueError("Google's answer is not for this server, or too old")
        person = as_person(claims.get("email") or "")
        # Anyone can open a Google account with an address that is not Google's, and keep it when
        # the address goes to someone else. "hd" means that their organization runs the account.
        is_googles = person and person.endswith(("@gmail.com", "@googlemail.com"))
        if not person or not claims.get("email_verified") or not (is_googles or claims.get("hd")):
            raise GoogleRefused(
                "loop needs a Gmail address or an account that your company runs in Google "
                "Workspace, to be sure who you are"
            )
        return person
