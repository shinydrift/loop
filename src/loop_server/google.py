"""Signing in to Google: the link a person opens, and the token it ends in."""

import base64
import hashlib
from urllib.parse import urlencode

import aiohttp

from loop_server.config import GmailClientSettings, Settings

TOKEN_URL = "https://oauth2.googleapis.com/token"
LOGIN_URL = "https://accounts.google.com/o/oauth2/v2/auth"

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
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        query = {
            "client_id": self.settings.gmail_client_id,
            "redirect_uri": self.redirect,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "code_challenge": challenge.decode().rstrip("="),
            "code_challenge_method": "S256",
            "state": state,
            "access_type": "offline",
            "prompt": "select_account consent",
        }
        return f"{LOGIN_URL}?{urlencode(query)}"

    async def redeem(self, code: str, verifier: str) -> str:
        """A refresh token for the code that Google sent the person back with."""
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
            answer = await response.json()
        if "refresh_token" not in answer:
            raise GoogleRefused(f"Google gave no token: {answer.get('error', 'no reason')}")
        if missing := set(SCOPES) - set(answer.get("scope", "").split()):
            raise GoogleRefused(f"Please tick every permission. Missing: {', '.join(missing)}")
        return answer["refresh_token"]
