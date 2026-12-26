"""
Google ID Token verification helper for RaahGo.
Uses Google's tokeninfo endpoint so no extra third-party package is required.
Set GOOGLE_CLIENT_ID in .env to restrict tokens strictly to your OAuth client.
"""

import logging
import os
import requests

logger = logging.getLogger(__name__)

GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"


def verify_google_id_token(id_token: str) -> dict:
    """
    Verify a Google ID token and return its claims:
    {'email', 'given_name', 'family_name', 'name', 'picture', 'sub'}.
    Raises ValueError if the token is missing, invalid, unverified, or has the wrong audience.
    """
    if not id_token or not isinstance(id_token, str):
        raise ValueError("Google ID token is required.")

    try:
        resp = requests.get(
            GOOGLE_TOKENINFO_URL,
            params={"id_token": id_token},
            timeout=5,
        )
    except Exception as e:
        logger.warning("Google token verification request failed: %s", e)
        raise ValueError("Unable to verify Google token right now. Please try again.")

    if resp.status_code != 200:
        logger.warning("Google tokeninfo rejected token (status=%s)", resp.status_code)
        raise ValueError("Invalid or expired Google token.")

    data = resp.json()

    expected_client_id = (os.getenv("GOOGLE_CLIENT_ID") or "").strip()
    if expected_client_id and data.get("aud") != expected_client_id:
        logger.warning("Google token audience mismatch (aud=%s)", data.get("aud"))
        raise ValueError("Google token does not belong to this application.")

    if str(data.get("email_verified", "")).lower() != "true":
        raise ValueError("Google email address is not verified.")

    email = (data.get("email") or "").strip().lower()
    if not email:
        raise ValueError("Google token does not contain an email address.")

    return {
        "email": email,
        "given_name": data.get("given_name", ""),
        "family_name": data.get("family_name", ""),
        "name": data.get("name", ""),
        "picture": data.get("picture", ""),
        "sub": data.get("sub", ""),
    }
