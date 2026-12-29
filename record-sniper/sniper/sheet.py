"""Sync with the private Google Sheet web app (see sheet/SETUP.md). SHEET_URL contains a secret key: never log it."""
from __future__ import annotations

import json

from .http import HttpError, request, safe_error
from .models import WantItem
from .wantlist import want_from_row


class SheetError(Exception):
    pass


def _call(url: str, **kw) -> dict:
    try:
        raw = request(url, **kw)
    except HttpError as e:
        raise SheetError(safe_error(e)) from None
    try:
        data = json.loads(raw)
    except ValueError:
        raise SheetError("did not get data back - check SHEET_URL, and that the web app's access is 'Anyone'") from None
    if not data.get("ok"):
        raise SheetError(str(data.get("error", "request refused")))
    return data


def fetch_wants(url: str) -> list[WantItem]:
    data = _call(url, params={"api": "wantlist"})
    wants = [want_from_row(row) for row in data.get("wants", [])]
    return [w for w in wants if w]


def report(url: str, prices: list[dict], deals: list[dict]) -> None:
    _call(url, method="POST", data={"prices": prices, "deals": deals})
