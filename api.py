import hashlib
import hmac
import json
import os
import time
from typing import Literal
from urllib.parse import parse_qsl

import requests
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing")
if not SUPABASE_URL or not SUPABASE_SERVICE_ROLE_KEY:
    raise RuntimeError("SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY is missing")

DB_HEADERS = {
    "apikey": SUPABASE_SERVICE_ROLE_KEY,
    "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
    "Content-Type": "application/json",
}

app = FastAPI(title="NickGen 3 Sync API", version="3.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://flozy-pixi22.github.io",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

STYLES = {
    "clean": {
        "starts": ["v", "n", "l", "r", "a", "e", "k"],
        "middle": ["ae", "io", "y", "el", "ari", "ev"],
        "ends": ["n", "r", "s", "v", "o", "i", "en"],
    },
    "dark": {
        "starts": ["x", "z", "v", "k", "r", "n"],
        "middle": ["yx", "or", "az", "ir", "ex", "ark"],
        "ends": ["x", "z", "r", "th", "on", "ix"],
    },
    "pro": {
        "starts": ["q", "v", "k", "z", "t", "w"],
        "middle": ["ex", "ar", "ix", "yn", "or", "ev"],
        "ends": ["x", "n", "k", "r", "z", "is"],
    },
}
DEFAULTS = {
    "style": "random", "length": 6, "digits": False,
    "favorites": [], "history": [],
}


def db_request(method, path, *, params=None, payload=None, prefer=None):
    headers = dict(DB_HEADERS)
    if prefer:
        headers["Prefer"] = prefer
    try:
        response = requests.request(
            method, f"{SUPABASE_URL}/rest/v1/{path}",
            headers=headers, params=params, json=payload, timeout=15,
        )
    except requests.RequestException as exc:
        raise HTTPException(status_code=503, detail="Database is temporarily unavailable") from exc
    if not response.ok:
        raise HTTPException(status_code=502, detail="Database request failed")
    return response.json() if response.text else None


def validate_init_data(init_data: str) -> int:
    if not init_data or len(init_data) > 10_000:
        raise HTTPException(status_code=401, detail="Missing Telegram authorization")
    values_list = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    values = {}
    for key, value in values_list:
        if key in values:
            raise HTTPException(status_code=401, detail="Invalid Telegram authorization")
        values[key] = value
    received_hash = values.pop("hash", None)
    if not received_hash:
        raise HTTPException(status_code=401, detail="Missing Telegram signature")
    data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(values.items()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
    calculated_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated_hash, received_hash):
        raise HTTPException(status_code=401, detail="Telegram signature is invalid")
    try:
        auth_date = int(values.get("auth_date", "0"))
        user = json.loads(values.get("user", "{}"))
        user_id = int(user["id"])
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=401, detail="Telegram user data is invalid") from exc
    now = int(time.time())
    if auth_date <= 0 or auth_date > now + 60 or now - auth_date > 86_400:
        raise HTTPException(status_code=401, detail="Telegram session expired. Reopen the app.")
    return user_id


def current_user(authorization: str | None = Header(default=None)) -> int:
    if not authorization or not authorization.startswith("tma "):
        raise HTTPException(status_code=401, detail="Open NickGen from Telegram")
    return validate_init_data(authorization[4:].strip())


def get_state(user_id: int) -> dict:
    rows = db_request(
        "GET", "nickgen_users",
        params={
            "select": "user_id,style,length,digits,favorites,history,legacy_imported",
            "user_id": f"eq.{user_id}", "limit": "1",
        },
    )
    if not rows:
        save_state(user_id, dict(DEFAULTS))
        return dict(DEFAULTS)
    row = rows[0]
    return {
        "style": row.get("style", "random"),
        "length": int(row.get("length", 6)),
        "digits": bool(row.get("digits", False)),
        "favorites": (row.get("favorites") or [])[:100],
        "history": (row.get("history") or [])[:50],
    }


def save_state(user_id: int, state: dict) -> None:
    clean = {
        "user_id": int(user_id),
        "style": state.get("style", "random") if state.get("style") in ("clean", "dark", "pro", "random") else "random",
        "length": max(3, min(10, int(state.get("length", 6)))),
        "digits": bool(state.get("digits", False)),
        "favorites": list(dict.fromkeys(x for x in state.get("favorites", []) if isinstance(x, str)))[:100],
        "history": [x for x in state.get("history", []) if isinstance(x, str)][:50],
    }
    db_request(
        "POST", "nickgen_users?on_conflict=user_id", payload=clean,
        prefer="resolution=merge-duplicates,return=minimal",
    )


def generate_one(state: dict) -> str:
    style = state["style"]
    for _ in range(500):
        chosen = __import__("random").choice(list(STYLES)) if style == "random" else style
        data = STYLES[chosen]
        pick = __import__("random").choice
        nick = pick(data["starts"]) + pick(data["middle"]) + pick(data["ends"])
        while len(nick) < state["length"]:
            nick += pick(data["middle"])
        nick = nick[:state["length"]]
        if state["digits"]:
            nick += str(__import__("random").randint(1, 99))
        nick = nick.capitalize()
        if nick not in state["history"]:
            return nick
    return nick


class SettingsUpdate(BaseModel):
    style: Literal["clean", "dark", "pro", "random"]
    length: int = Field(ge=3, le=10)
    digits: bool


class GenerateRequest(BaseModel):
    count: int = Field(default=1, ge=1, le=10)


class FavoriteRequest(BaseModel):
    nick: str = Field(min_length=1, max_length=16)
    saved: bool


class LegacyImportRequest(BaseModel):
    state: dict = Field(default_factory=dict)


@app.post("/api/import-legacy")
def import_legacy(body: LegacyImportRequest, user_id: int = Depends(current_user)):
    rows = db_request(
        "GET", "nickgen_users",
        params={
            "select": "user_id,style,length,digits,favorites,history,legacy_imported",
            "user_id": f"eq.{user_id}", "limit": "1",
        },
    )
    if rows and bool(rows[0].get("legacy_imported", False)):
        return get_state(user_id)

    incoming = body.state if isinstance(body.state, dict) else {}
    if rows:
        current = get_state(user_id)
        old_favorites = incoming.get("favorites", [])
        old_history = incoming.get("history", [])
        if not isinstance(old_favorites, list): old_favorites = []
        if not isinstance(old_history, list): old_history = []
        current["favorites"] = list(dict.fromkeys(
            [x for x in current["favorites"] if isinstance(x, str)]
            + [x for x in old_favorites if isinstance(x, str)]
        ))[:100]
        current["history"] = list(dict.fromkeys(
            [x for x in current["history"] if isinstance(x, str)]
            + [x for x in old_history if isinstance(x, str)]
        ))[:50]
        if current["style"] == "random" and incoming.get("style") in ("clean", "dark", "pro", "random"):
            current["style"] = incoming["style"]
        if current["length"] == 6 and isinstance(incoming.get("length"), int) and 3 <= incoming["length"] <= 10:
            current["length"] = incoming["length"]
        if not current["digits"]:
            current["digits"] = bool(incoming.get("digits", False))
    else:
        current = dict(DEFAULTS)
        if incoming.get("style") in ("clean", "dark", "pro", "random"):
            current["style"] = incoming["style"]
        if isinstance(incoming.get("length"), int) and 3 <= incoming["length"] <= 10:
            current["length"] = incoming["length"]
        current["digits"] = bool(incoming.get("digits", False))
        if isinstance(incoming.get("favorites"), list):
            current["favorites"] = list(dict.fromkeys(x for x in incoming["favorites"] if isinstance(x, str)))[:100]
        if isinstance(incoming.get("history"), list):
            current["history"] = list(dict.fromkeys(x for x in incoming["history"] if isinstance(x, str)))[:50]

    save_state(user_id, current)
    db_request(
        "POST", "nickgen_users?on_conflict=user_id",
        payload={"user_id": user_id, "legacy_imported": True},
        prefer="resolution=merge-duplicates,return=minimal",
    )
    return current


@app.get("/api/health")
def health():
    return {"ok": True, "service": "NickGen 3 Sync API"}


@app.get("/api/state")
def read_state(user_id: int = Depends(current_user)):
    return get_state(user_id)


@app.post("/api/settings")
def update_settings(body: SettingsUpdate, user_id: int = Depends(current_user)):
    state = get_state(user_id)
    state.update(body.model_dump())
    save_state(user_id, state)
    return state


@app.post("/api/generate")
def generate(body: GenerateRequest, user_id: int = Depends(current_user)):
    state = get_state(user_id)
    generated = []
    for _ in range(body.count):
        nick = generate_one(state)
        generated.append(nick)
        state["history"].insert(0, nick)
        state["history"] = state["history"][:50]
    save_state(user_id, state)
    return {"nicks": generated, "state": state}


@app.post("/api/favorites")
def update_favorite(body: FavoriteRequest, user_id: int = Depends(current_user)):
    state = get_state(user_id)
    if body.saved:
        if body.nick not in state["favorites"]:
            state["favorites"].insert(0, body.nick)
        state["favorites"] = state["favorites"][:100]
    else:
        state["favorites"] = [x for x in state["favorites"] if x != body.nick]
    save_state(user_id, state)
    return state


@app.delete("/api/history")
def clear_history(user_id: int = Depends(current_user)):
    state = get_state(user_id)
    state["history"] = []
    save_state(user_id, state)
    return state
