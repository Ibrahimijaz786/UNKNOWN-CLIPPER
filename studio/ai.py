"""Talking to the AI service. You bring your own key, and choose the service and model in the dashboard
(the AI page) or in .env. Dashboard settings are kept in a private per-account vault; the legacy
ai.json file is used only for server/local scope and intentional server-level work.

    UNKNOWN_CLIPPER_AI_PROVIDER   gemini | openai | xai | groq | openrouter | anthropic | ollama | custom
    UNKNOWN_CLIPPER_AI_MODELS     one or more model ids, comma separated, tried in this order
    UNKNOWN_CLIPPER_AI_KEY        your key (or UNKNOWN_CLIPPER_AI_KEY_FILE, a file holding it)
    UNKNOWN_CLIPPER_AI_BASE_URL   only for "custom" (any service that speaks the OpenAI chat format), or to override

Every service is asked for the same thing: JSON that follows a small schema. Gemini takes the schema directly.
The others are told the schema in the prompt and asked for a JSON object, which works with any chat model.

One picture can also be shown (`see`), which is how the webcam is looked for on a gaming stream. A model that
cannot look at pictures answers with something else, and that is simply taken as "it did not look".

Gemini can also listen to sound (`hear`, `word_times`): a decided clip then gets its exact cut and its captions from
the audio itself. Every other service returns None there, and the local speech-to-text result is used as it is.
These optional .env settings only apply while the service is the one .env names:
    UNKNOWN_CLIPPER_AI_AUDIO_MODELS   models that listen (default: the usual models)
    UNKNOWN_CLIPPER_AI_FIX_MODELS     cheaper models for proofreading captions (default: the usual models)
    UNKNOWN_CLIPPER_AI_FIX_THINKING   Gemini thinking budget (a number) or level (a word) for those
    UNKNOWN_CLIPPER_AI_TIMING_MODEL   Gemini speech-to-text model that times every word in any language (off when empty)"""
import base64
import hashlib
import json
import os
import re
import threading

import httpx

from . import config, ctx

# name -> (label shown on the pages, address, how it is spoken to, where to get a key, an example model id)
PROVIDERS = {
    "gemini": ("Gemini", "https://generativelanguage.googleapis.com/v1beta/models", "gemini", "https://aistudio.google.com/apikey", "gemini-2.5-flash"),
    "openai": ("OpenAI", "https://api.openai.com/v1", "openai", "https://platform.openai.com/api-keys", "gpt-4o-mini"),
    "xai": ("Grok", "https://api.x.ai/v1", "openai", "https://console.x.ai", "grok-4"),
    "groq": ("Groq", "https://api.groq.com/openai/v1", "openai", "https://console.groq.com/keys", "llama-3.3-70b-versatile"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1", "openai", "https://openrouter.ai/keys", "google/gemini-2.5-flash"),
    "tokenharbor": ("Token Harbor", "https://tokenharbor.ai/v1", "openai", "https://tokenharbor.ai/dashboard/api-keys", "deepseek-v4.1-flash:free"),
    "anthropic": ("Claude", "https://api.anthropic.com/v1", "anthropic", "https://console.anthropic.com", ""),
    "deepseek": ("DeepSeek", "https://api.deepseek.com/v1", "openai", "https://platform.deepseek.com/api_keys", "deepseek-chat"),
    "mistral": ("Mistral", "https://api.mistral.ai/v1", "openai", "https://console.mistral.ai/api-keys", "mistral-small-latest"),
    "together": ("Together AI", "https://api.together.xyz/v1", "openai", "https://api.together.ai/settings/api-keys", ""),
    "fireworks": ("Fireworks AI", "https://api.fireworks.ai/inference/v1", "openai", "https://fireworks.ai/account/api-keys", ""),
    "cerebras": ("Cerebras", "https://api.cerebras.ai/v1", "openai", "https://cloud.cerebras.ai", ""),
    "nvidia": ("NVIDIA", "https://integrate.api.nvidia.com/v1", "openai", "https://build.nvidia.com", ""),
    "moonshot": ("Moonshot (Kimi)", "https://api.moonshot.ai/v1", "openai", "https://platform.moonshot.ai/console/api-keys", ""),
    "qwen": ("Qwen (Alibaba)", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "openai", "https://bailian.console.alibabacloud.com", "qwen-plus"),
    "lmstudio": ("LM Studio (on this machine)", "http://127.0.0.1:1234/v1", "openai", "https://lmstudio.ai", ""),
    "ollama": ("Ollama (on this machine)", "http://127.0.0.1:11434/v1", "openai", "https://ollama.com", "llama3.1"),
    "custom": ("Custom (OpenAI-compatible)", "", "openai", "", ""),
}
ALIASES = {"google": "gemini", "grok": "xai", "claude": "anthropic", "local": "ollama"}
NO_KEY = {"ollama", "lmstudio", "custom"}       # a model running on your own machine needs no key

# How much a model may say about one picture. The answer itself is one short line ("CAM x=..% y=..%"), so
# the room here is for a model that thinks before it answers: a thinking model can spend a few hundred
# tokens working out what it is looking at, and a limit set just above the visible answer cuts the answer
# off entirely, leaving no text at all for the caller to read.
SEE_TOKENS = 3000

# ---------------------------------------------------------------- the settings in use
_lock = threading.Lock()
_saved = {}                         # owner -> {"at": mtime, "data": parsed vault}
_LOCAL_OWNER = "u_local"            # the no-accounts, single-user installation


def _owner():
    """The private-vault owner for this context; None means the legacy server/local vault.

    Web requests and ``ctx.bind`` background jobs already carry a user id.  Keeping the old
    ``u_local`` owner on the server file preserves the single-user, no-sign-in installation.
    """
    uid = ctx.uid_or_none()
    return None if not uid or uid == _LOCAL_OWNER else uid


def _unbound_account() -> bool:
    """Accounts-on code without a user must not silently inherit the legacy admin vault."""
    return bool(config.ACCOUNTS and ctx.uid_or_none() is None and not ctx.in_server_scope())


def _file_for(owner=None):
    if owner is None:
        return config.DATA_DIR / "ai.json"
    # Never put an account id or other untrusted text in a path.  The hash also
    # makes the file name safe if an older installation used unusual ids.
    digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()[:20]
    return config.DATA_DIR / f"ai-user-{digest}.json"


def _file():
    return _file_for(_owner())


def _empty_vault():
    return {"active": "", "fallbacks": [], "providers": {}}


def _migrate_legacy(owner):
    """Give an existing admin their old server vault once, without sharing it with standard users.

    Earlier versions stored one vault in ``ai.json`` and only admins could edit it.  Copying it to
    an admin's private file preserves that admin's existing setup.  A standard user never inherits
    it, and a later edit in either file is independent.
    """
    if not owner:
        return
    f = _file_for(owner)
    legacy = config.DATA_DIR / "ai.json"
    if f.exists() or not legacy.exists() or legacy == f:
        return
    try:
        from . import auth
        user = auth.get_user(owner)
        if not user or not user.is_admin:
            return
        raw = legacy.read_bytes()
        if not raw.strip():
            return
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        f.write_bytes(raw)
        try:
            os.chmod(f, 0o600)
        except OSError:
            pass
        _saved.pop(owner, None)
    except Exception:
        # If the account database is unavailable, fail closed: do not share the
        # legacy key with this account.  The next request can try again.
        return


def _from_dashboard() -> dict:
    """What was saved for this owner, read again only when their file changes."""
    if _unbound_account():
        return {}
    owner = _owner()
    _migrate_legacy(owner)
    f = _file()
    try:
        at = f.stat().st_mtime_ns
    except OSError:
        at = 0
    cached = _saved.get(owner)
    if cached is None or cached["at"] != at:
        try:
            data = json.loads(f.read_text(encoding="utf-8")) if at else {}
        except (OSError, ValueError):
            data = {}
        _saved[owner] = {"at": at, "data": data if isinstance(data, dict) else {}}
    return _saved[owner]["data"]


def _vault() -> dict:
    """Every saved service for this owner: {active, fallbacks, providers}.

    Switching service keeps every other service's keys and models, and several keys can be saved
    per service: calls rotate to the next key when one is refused.  The old one-service file shape
    is read too.  A signed-in user with no private vault starts empty; only the legacy server/local
    scope falls back to the ``.env`` service, so one account's key is never inherited by another.
    With accounts enabled, an unbound call is empty unless it explicitly entered ``ctx.as_server()``.
    """
    if _unbound_account():
        return _empty_vault()
    d = _from_dashboard()
    if isinstance(d.get("providers"), dict):
        provs = {}
        for pid, pr in (d.get("providers") or {}).items():
            pid = ALIASES.get(str(pid).strip().lower(), str(pid).strip().lower())
            if pid not in PROVIDERS or not isinstance(pr, dict):
                continue
            provs[pid] = {"keys": [str(x) for x in (pr.get("keys") or []) if str(x).strip()],
                          "models": [str(m) for m in (pr.get("models") or []) if str(m).strip()],
                          "base_url": str(pr.get("base_url") or "").rstrip("/"),
                          "usable": pr.get("usable") if isinstance(pr.get("usable"), dict) else {}}
        active = ALIASES.get(str(d.get("active") or "").strip().lower(), str(d.get("active") or "").strip().lower())
        if active not in provs:
            active = next(iter(provs), "")
        fbs = []
        for x in d.get("fallbacks") or []:
            x = ALIASES.get(str(x).strip().lower(), str(x).strip().lower())
            if x in PROVIDERS and x != active and x not in fbs:
                fbs.append(x)
        return {"active": active, "fallbacks": fbs, "providers": provs}
    p = ALIASES.get(str(d.get("provider") or "").strip().lower(), str(d.get("provider") or "").strip().lower())
    if p in PROVIDERS:   # the old single-service file
        return {"active": p, "fallbacks": [], "providers": {p: {
            "keys": [str(d["key"])] if str(d.get("key") or "").strip() else [],
            "models": [str(m) for m in (d.get("models") or []) if str(m).strip()],
            "base_url": str(d.get("base_url") or "").rstrip("/")}}}
    if _owner() is not None:
        return _empty_vault()
    ep = ALIASES.get(str(config.AI_PROVIDER or "").strip().lower(), str(config.AI_PROVIDER or "").strip().lower())
    if ep in PROVIDERS:  # nothing saved yet in the server/local scope: what .env says
        ek = config.ai_key()
        return {"active": ep, "fallbacks": [], "providers": {ep: {
            "keys": [ek] if ek else [], "models": list(config.AI_MODELS),
            "base_url": (config.AI_BASE_URL or "").rstrip("/")}}}
    return _empty_vault()


def _write_vault(v: dict) -> None:
    if _unbound_account():
        raise ctx.NoUser("Sign in or enter an explicit server scope before changing AI settings")
    owner = _owner()
    with _lock:
        f = _file_for(owner)
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps({"active": v["active"], "fallbacks": v["fallbacks"], "providers": v["providers"]}, indent=1), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)        # each vault is private to its owner
        except OSError:
            pass
        tmp.replace(f)
        _saved.pop(owner, None)


def _profile_ok(pid, pr) -> bool:
    """A saved service that can actually be asked: models chosen, an address, and a key (unless it needs none)."""
    return bool(pr and pr.get("models") and (pr.get("base_url") or PROVIDERS[pid][1]) and (pr.get("keys") or pid in NO_KEY))


def _profile_keys(pid, pr):
    """Keys belonging to this profile only; never borrow the active profile's key."""
    if pr and pr.get("keys"):
        return list(pr["keys"])
    if pr is not None and pid in NO_KEY:
        return [""]
    return []


def redact(text, *extra_secrets) -> str:
    """Remove every saved key for this owner from text before it is shown or logged.

    Provider responses can echo the authorization value.  The explicit secrets cover a key being tested
    before it is saved; the vault keys cover fallback providers and older saved keys too.
    """
    out = str(text or "")
    secrets = [str(s) for s in extra_secrets if s is not None and str(s)]
    try:
        for profile in _vault()["providers"].values():
            secrets.extend(str(s) for s in profile.get("keys") or [] if s)
    except Exception:
        # Redaction must never hide the original error by causing another failure.
        pass
    for secret in sorted(set(secrets), key=len, reverse=True):
        out = out.replace(secret, "<key>")
    return out


def _chain() -> list:
    """The services to try, in order, with no ticking needed: the active one first, then any saved
    fallbacks, then every other saved service -- each with its own key(s) and models. Saving a key for
    a service is the only step a human ever takes; after that the service is in the chain."""
    v = _vault()
    out, seen = [], set()
    for pid in [v["active"], *v["fallbacks"], *v["providers"]]:
        if pid in seen:
            continue
        seen.add(pid)
        pr = v["providers"].get(pid)
        if pr and _profile_ok(pid, pr):
            out.append({"provider": pid, "keys": list(pr["keys"]), "models": list(pr["models"]),
                        "base_url": pr["base_url"] or PROVIDERS[pid][1]})
    return out


def current() -> dict:
    """The active service, its models, address and first key: what the dashboard saved, or else what .env says.
    Every other saved service keeps its own place in the vault (see _vault) for when this one doesn't answer."""
    v = _vault()
    pr = v["providers"].get(v["active"]) or {"keys": [], "models": [], "base_url": ""}
    return {"provider": v["active"], "models": list(pr["models"]), "base_url": pr["base_url"],
            "key": pr["keys"][0] if pr["keys"] else ""}


def provider() -> str:
    return current()["provider"]


def models() -> list:
    """Every model to try, in order: the active service's models first, then each fallback service's.
    Asking tries them in this order, so a service that doesn't answer hands over to the next one.

    Note this flattens (provider, model) pairs to bare names and de-duplicates by name alone, so the
    same model id saved under two providers (e.g. "llama3.1" on Ollama and LM Studio) appears once.
    Callers that actually dispatch requests should use :func:`model_chain`/:func:`routed_models`,
    which keep the provider attached to each model."""
    out = []
    for prof in _chain():
        for m in prof["models"]:
            if m not in out:
                out.append(m)
    return out


def model_chain() -> list:
    """[(provider, model), ...] in failover order. Unlike :func:`models`, the same model id saved
    under two providers stays as two entries, each still attached to its own provider (and so to its
    own key and address): this is the list a real AI call should walk."""
    out, seen = [], set()
    for prof in _chain():
        for m in prof["models"]:
            pair = (prof["provider"], m)
            if pair not in seen:
                seen.add(pair)
                out.append(pair)
    return out


def _profile_by_provider(pid):
    """The callable profile for one provider id, or its saved (possibly incomplete) profile.

    Returns None when the provider was never saved at all (and is not a known provider)."""
    pid = ALIASES.get(str(pid or "").strip().lower(), str(pid or "").strip().lower())
    if pid not in PROVIDERS:
        return None
    for prof in _chain():
        if prof["provider"] == pid:
            return prof
    pr = (_vault()["providers"] or {}).get(pid)
    if pr:
        return {"provider": pid, "keys": list(pr.get("keys") or []), "models": list(pr.get("models") or []),
                "base_url": pr.get("base_url") or PROVIDERS[pid][1]}
    return None


def routed_models(names=None) -> list:
    """[(provider, model), ...] to try, in order, with each model attached to its provider.

    With no names: every model in failover order (the same walk as :func:`model_chain`).
    With names (the UNKNOWN_CLIPPER_AI_AUDIO_MODELS / _FIX_MODELS lists): a name saved under a
    provider routes to that provider; a name found nowhere routes to the first provider in the
    failover chain (historically the active one), so an env-only model still goes to the service
    the .env settings belong to instead of being silently dropped."""
    if names is None:
        return model_chain()
    chain = _chain()
    fallback = chain[0]["provider"] if chain else provider()
    out, seen = [], set()
    for m in names:
        m = str(m or "").strip()
        if not m:
            continue
        prof = _profile_for_model(m)
        pair = ((prof or {}).get("provider") or fallback, m)
        if pair not in seen:
            seen.add(pair)
            out.append(pair)
    return out


def model_map() -> dict:
    """An audit of the provider -> model mapping in use right now: every saved service with its
    models, address, key count and whether calls can actually reach it, plus plain-words warnings
    for the mismatches that silently misroute calls (the same model id under two providers, saved
    services that are not callable, env-only model lists that belong to no saved service)."""
    v = _vault()
    chain = _chain()
    chain_ids = [p["provider"] for p in chain]
    by_model = {}
    for p in chain:
        for m in p["models"]:
            by_model.setdefault(m, []).append(p["provider"])
    rows = []
    for pid, pr in v["providers"].items():
        rows.append({"provider": pid, "label": PROVIDERS[pid][0], "how": PROVIDERS[pid][2],
                     "models": list(pr.get("models") or []),
                     "base_url": pr.get("base_url") or PROVIDERS[pid][1],
                     "nkeys": len(pr.get("keys") or []),
                     "ready": pid in chain_ids,
                     "role": "active" if pid == v["active"] else "fallback" if pid in chain_ids else "saved"})
    warnings = []
    for m, pids in sorted(by_model.items()):
        if len(pids) > 1:
            warnings.append(f"Model \"{m}\" is saved under more than one provider ({', '.join(pids)}). "
                            f"Calls now keep each copy with its own provider, but anything that shows or "
                            f"asks by bare model name can only reach the first ({pids[0]}).")
    if not chain:
        warnings.append("No provider is ready: no saved service has both a model and a key, so AI calls cannot be made.")
    elif v["active"] and v["active"] not in chain_ids:
        warnings.append(f"The active provider ({PROVIDERS.get(v['active'], ('',))[0] or v['active']}) is not ready, "
                        f"so calls start with {PROVIDERS[chain_ids[0]][0]} instead.")
    for pid, pr in v["providers"].items():
        if pr.get("models") and pid not in chain_ids:
            why = "no key saved" if not pr.get("keys") and pid not in NO_KEY else "no address set" if not (pr.get("base_url") or PROVIDERS[pid][1]) else "not set up"
            warnings.append(f"{PROVIDERS[pid][0]} has models saved but cannot be called ({why}).")
    if _env_is_current():
        known = {m for p in chain for m in p["models"]}
        for env_name in ("UNKNOWN_CLIPPER_AI_AUDIO_MODELS", "UNKNOWN_CLIPPER_AI_FIX_MODELS", "UNKNOWN_CLIPPER_AI_TIMING_MODEL"):
            for m in _env_list(env_name):
                if m not in known:
                    warnings.append(f"{env_name} names \"{m}\", which is not saved under any provider; it will be "
                                    f"sent to the active provider ({label() or provider()}).")
        if _env_list("UNKNOWN_CLIPPER_AI_TIMING_MODEL") and provider() != "gemini":
            warnings.append("UNKNOWN_CLIPPER_AI_TIMING_MODEL is set, but the active provider is not Gemini, so word timing is off.")
    return {"providers": rows, "chain": chain_ids, "warnings": warnings}


def key() -> str:
    return current()["key"]


def label() -> str:
    return PROVIDERS.get(provider(), ("",))[0]


def base_url() -> str:
    c = current()
    return c["base_url"] or PROVIDERS.get(c["provider"], ("", ""))[1]


def ready() -> bool:
    return bool(_chain())


def public() -> dict:
    """What the settings page may see. The keys themselves never leave the server: only whether there are keys, and
    their last four characters so the owner can tell which key each is. `vault` lists every saved service with its
    models and key hints; `chain` is the order calls are tried in."""
    v = _vault()
    c = current()
    dash = _from_dashboard()
    return {"provider": c["provider"], "models": c["models"], "base_url": c["base_url"], "has_key": bool(c["key"]),
            "key_hint": c["key"][-4:] if len(c["key"]) >= 12 else "", "ready": ready(), "label": label(),
            "saved_here": bool(dash.get("provider") or isinstance(dash.get("providers"), dict)),
            "vault": {"active": v["active"], "fallbacks": v["fallbacks"],
                      "providers": {pid: {"models": pr["models"], "base_url": pr["base_url"],
                                          "key_hints": [x[-4:] if len(x) >= 4 else "" for x in pr["keys"]],
                                          "nkeys": len(pr["keys"])} for pid, pr in v["providers"].items()}},
            "chain": [prof["provider"] for prof in _chain()],
            "model_map": model_map(),
            "providers": [{"id": k, "label": v0[0], "address": v0[1], "needs_key": k not in NO_KEY, "key_url": v0[3], "example": v0[4]}
                          for k, v0 in PROVIDERS.items()]}


def save(provider_id: str, model_ids, address: str = "", new_key=None, fallbacks=None) -> dict:
    """Save one service's choice from the dashboard, and make it the active one. A key pasted here is added to
    that service's saved keys; every other service keeps its keys and models untouched, so switching back
    later needs no re-pasting. `fallbacks`: the services to try next, in order, when this one doesn't answer."""
    p = ALIASES.get(str(provider_id or "").strip().lower(), str(provider_id or "").strip().lower())
    if p not in PROVIDERS:
        raise ValueError("Choose one of the AI services in the list.")
    if isinstance(model_ids, str):
        model_ids = model_ids.split(",")
    ms = [str(m).strip()[:120] for m in (model_ids or []) if str(m).strip()][:5]
    if not ms:
        raise ValueError("Enter the model to use.")
    if any(not re.fullmatch(r"[\w.\-:/@]+", m) for m in ms):
        raise ValueError("A model id has letters, digits and . - : / only.")
    address = str(address or "").strip().rstrip("/")[:300]
    if address and not re.fullmatch(r"https?://[^\s]+", address):
        raise ValueError("The address has to start with http:// or https://")
    v = _vault()
    prof = v["providers"].setdefault(p, {"keys": [], "models": [], "base_url": ""})
    if not address and prof["base_url"]:
        address = prof["base_url"]   # re-saving a service keeps the address already saved for it
    if p == "custom" and not address:
        raise ValueError("A custom service needs its address, for example http://127.0.0.1:1234/v1")
    k = str(new_key or "").strip()[:400]
    if k and k not in prof["keys"]:
        prof["keys"].append(k)   # added to this service's saved keys, never replacing the others
    if not prof["keys"] and p not in NO_KEY:
        raise ValueError("Paste the key for this service.")
    prof["models"] = ms
    prof["base_url"] = address
    v["active"] = p
    if fallbacks is not None:
        fbs = []
        for x in fallbacks or []:
            x = ALIASES.get(str(x).strip().lower(), str(x).strip().lower())
            if x in PROVIDERS and x != p and x not in fbs:
                fbs.append(x)
        v["fallbacks"] = fbs
    _write_vault(v)
    return public()


def remove_key(provider_id=None, index=None) -> dict:
    """Forget saved key(s) for one service: one key by its place in the list (`index`), or every key of that
    service when no index is given. The service and its models stay chosen, and other services are untouched.
    With no service named, the active one. (A service with a saved profile never falls back to a .env key.)"""
    v = _vault()
    p = ALIASES.get(str(provider_id or v["active"] or "").strip().lower(), str(provider_id or v["active"] or "").strip().lower())
    pr = v["providers"].get(p)
    if pr:
        if isinstance(index, int) and 0 <= index < len(pr["keys"]):
            pr["keys"].pop(index)
        else:
            pr["keys"] = []
    _write_vault(v)
    clear_problem()
    return public()


def list_models(provider_id=None, address=None, with_key=None) -> list:
    """The model ids this key can actually use, so the settings page shows only those: every model is tested
    once when the key is first seen, the proven list is remembered in the vault, and later visits reuse it."""
    c = current()
    p = ALIASES.get(str(provider_id or c["provider"]).lower(), str(provider_id or c["provider"]).lower())
    if p not in PROVIDERS:
        raise ValueError("Choose one of the AI services in the list.")
    _prof = _vault()["providers"].get(p) or {}
    k = str(with_key or "").strip() or ((_prof.get("keys") or [""])[0]) or (c["key"] if c["provider"] == p else "")
    base = str(address or "").strip().rstrip("/") or (_prof.get("base_url") or "") or (c["base_url"] if c["provider"] == p else "") or PROVIDERS[p][1]
    if not base:
        raise ValueError("Enter the service's address first.")
    how = PROVIDERS[p][2]
    if how == "gemini":
        r = httpx.get(base, params={"pageSize": 200}, headers={"x-goog-api-key": k}, timeout=10)
    elif how == "anthropic":
        r = httpx.get(f"{base}/models", params={"limit": 200}, headers={"x-api-key": k, "anthropic-version": "2023-06-01"}, timeout=20)
    else:
        r = httpx.get(f"{base}/models", headers={"Authorization": f"Bearer {k}"} if k else {}, timeout=20)
    if r.status_code != 200:
        raise AIError(f"HTTP {r.status_code} {redact(r.text[:200], k)}")
    data = r.json()
    if how == "gemini":
        found = []
        for m in data.get("models", []):
            if "generateContent" not in (m.get("supportedGenerationMethods") or []):
                continue
            mid = m.get("name", "").split("/")[-1]
            low_id = mid.lower()
            if mid and low_id != "aqa" and not any(t in low_id for t in ("-tts", "-image", "imagen-", "veo-", "lyria-", "embedding")):
                found.append(mid)
    else:
        rows = data if isinstance(data, list) else data.get("data", [])
        found = [m.get("id", "") for m in rows if isinstance(m, dict)]
    found = sorted({m for m in found if m and _writes_text(m)}, key=_rank)[:400]
    if k or p in NO_KEY:
        return _usable_any(p, found, base, k, (_prof.get("models") or ()))
    return []        # no key, nothing proven: no model can honestly be called usable


def _usable_any(pid, found, base, k, saved=()) -> list:
    """The models this key can actually use -- tested once, then remembered.

    Every service lists models a key cannot use (paid-only ones answer 402, ones not enabled for the key
    answer 403/404). The first time a key is seen (with an address), EVERY model on the list is asked for
    one tiny answer with that key alone, asked directly and never through the failover order. Answers the
    asking itself rate-limited are asked again one at a time, slowly, so a burst cannot disguise a refused
    model as merely busy. The proven list is written into the vault against the key's fingerprint (never
    the key itself); every later visit reuses it as-is, minus anything the service has since delisted, and
    asks nothing. A new key, or a new address, is tested the same way, once."""
    import time
    from concurrent.futures import ThreadPoolExecutor, wait
    fingerprint = hashlib.sha256(k.encode()).hexdigest()
    remembered = ((_vault()["providers"].get(pid) or {}).get("usable") or {}).get(fingerprint) or {}
    if remembered.get("base") == base and isinstance(remembered.get("models"), list):
        listed = set(found)
        return [m for m in remembered["models"] if m in listed]
    cands = []
    for m in list(saved or ()) + list(found):
        if m in found and m not in cands:
            cands.append(m)
    prof = {"keys": [k] if k else [], "models": list(found), "base_url": base}

    def ask(m):
        """ok = answered; busy = overloaded or too slow to judge (may answer again); limited = rate-limited
        just now, judge it again slowly; down = refused for this key (no access, no credit, no such model)."""
        for attempt in (1, 2):
            try:
                _ask_profile(pid, prof, m, 'Answer with a JSON array that holds the single string "ok".',
                             {"type": "ARRAY", "items": {"type": "STRING"}}, timeout=6, tries=1)
                return "ok"
            except Busy:
                return "busy"
            except Exception as e:  # noqa: BLE001 - the verdict is read off the failure below
                if attempt == 1 and "429" in str(e):
                    time.sleep(2)
                    continue
                if "429" in str(e):
                    return "limited"
                return "busy" if _status_of(e, pid, m)[0] == "busy" else "down"

    pool = ThreadPoolExecutor(6)
    try:
        futs = [pool.submit(ask, m) for m in cands]
        done = wait(futs, timeout=600).done
    finally:
        pool.shutdown(wait=False, cancel_futures=True)          # stragglers are judged below, not waited for
    verdict = {m: (f.result() if f in done else "busy") for m, f in zip(cands, futs)}
    for m in [x for x in cands if verdict[x] == "limited"][:120]:
        time.sleep(0.4)                                          # one at a time: rate limits can't mask a refusal
        verdict[m] = ask(m)
    out = [m for m in found if verdict.get(m, "down") != "down"]
    if cands and not out:
        raise ValueError("This key can see the list, but no model answered with it: every model was refused "
                         "(no access to them, or out of credit). Paste a key that can use a model, or pick another service.")
    v = _vault()
    dest = v["providers"].setdefault(pid, {"keys": [], "models": [], "base_url": ""})
    dest.setdefault("usable", {})[fingerprint] = {"base": base, "at": time.time(), "models": out}
    _write_vault(v)
    return out


# Models a service lists that cannot write the text Unknown Clipper asks for: speech, pictures, video, embeddings, safety
# checks and the like. They are left out of the list so nobody picks one by mistake.
_NOT_TEXT = ("whisper", "tts", "transcribe", "speech", "audio", "realtime", "dall-e", "image", "imagen", "veo-", "sora",
             "lyria", "banana", "robotics", "embed", "moderation", "guard", "rerank", "babbage", "davinci", "-search", "computer-use", "aqa")


def _writes_text(model_id: str) -> bool:
    low = model_id.lower()
    return not any(t in low for t in _NOT_TEXT)



# NVIDIA models tested on real Unknown Clipper transcripts and proven good at clipping,
# shown first so the AI tab recommends them at the top of the model list.
_NVIDIA_CLIP_ORDER = {
    "nvidia/nemotron-3-ultra-550b-a55b": 0,
    "nvidia/nemotron-3.5-super-vl-120b-a12b": 1,
}


def _rank(model_id: str):
    """The order models are offered in: finished models before previews and experiments, the fast and inexpensive
    kinds first (what Unknown Clipper needs), and newer versions before older ones. Proven-good NVIDIA clipping models
    are offered before everything else."""
    low = model_id.lower()
    parts = set(re.split(r"[-_/:.@\s]+", low))             # whole name parts: "gemini" must not count as "mini"
    unfinished = bool(parts & {"preview", "exp", "experimental", "beta", "alpha"})
    nvidia_order = _NVIDIA_CLIP_ORDER.get(low, 99)
    cheap = 0 if "flash-lite" in low or parts & {"mini", "haiku", "nano", "small", "instant", "lite", "8b"} else \
        1 if parts & {"flash", "fast", "turbo"} else 2
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", low)[:2]] or [0.0]
    return (unfinished, nvidia_order, cheap, [-n for n in nums], low)
def recommended(found: list) -> str:
    """The model to suggest from a service's list: the first one in the order above."""
    return found[0] if found else ""


def _ask_profile(pid, pr, model, prompt, schema, timeout=60, tries=None):
    """Ask one saved service's model with that service's own key(s) and address (keys rotate when one is
    refused). Used by the targeted test and the status lights, which must never dispatch one service's
    probe through another service -- the bug that made one provider's light blame another's model."""
    how = PROVIDERS[pid][2]
    base = pr["base_url"] or PROVIDERS[pid][1]
    keys = _profile_keys(pid, pr)
    if not keys:
        raise ValueError("Save a key for this AI service first.")
    last = None
    for k in keys:
        try:
            if how == "gemini":
                return _gemini(model, prompt, schema, timeout=timeout, tries=tries, key_override=k, base_override=base)
            return {"openai": _openai, "anthropic": _anthropic}[how](model, prompt, schema, timeout=timeout, tries=tries, pid=pid, key_override=k, base_override=base)
        except Exception as e:  # noqa: BLE001 - a refused key hands over to this service's next key
            last = e
            if isinstance(e, Busy) or not _key_refused(e) or k == keys[-1]:
                raise
    raise last


def test(provider_id=None, model_id=None) -> dict:
    """One tiny request to prove a key, an address and a model work. By default the active service's first
    model; when a service (and model) is named -- as the AI page's Save test does with the ones chosen there --
    that service's own key(s) and model are asked, never another service's through the failover order."""
    v = _vault()
    pid = ALIASES.get(str(provider_id or v["active"] or "").strip().lower(), str(provider_id or v["active"] or "").strip().lower())
    pr = v["providers"].get(pid)
    if not pr or not _profile_ok(pid, pr):
        raise ValueError("Save a service, a model and a key first.")
    model = str(model_id or "").strip() or pr["models"][0]
    prompt, schema = 'Answer with a JSON array that holds the single string "ok".', {"type": "ARRAY", "items": {"type": "STRING"}}
    import time
    for attempt in (1, 2):
        try:
            out, sent, wrote = _ask_profile(pid, pr, model, prompt, schema, timeout=60)
            break
        except Exception as e:
            if is_busy(e) or "HTTP 429" in str(e):
                if attempt == 1:
                    time.sleep(20 if "HTTP 429" in str(e) else 2)
                    continue
                clear_problem()                 # the service answered: the key is fine, the model is just busy
                return {"ok": True, "busy": True, "provider": pid, "model": model, "tokens": 0, "answer": ""}
            note_problem(e)                     # the warning on the pages says why
            raise
    clear_problem()
    return {"ok": True, "provider": pid, "model": model, "tokens": sent + wrote, "answer": str(out)[:80]}


_status_cache: dict = {}   # (owner, provider) -> (when, {state, detail}); never share status between accounts
STATUS_TTL = 90


def _status_key(pid: str):
    # Keep None (the server/local scope) distinct from every account id.
    return (_owner(), pid)


def _status_of(e, pid, model="") -> tuple:
    """(light, words) for a failed probe: amber when the service may answer again shortly (busy, rate
    limited, timed out), red when it won't until something changes (key refused, no credit, unknown
    model, unreachable)."""
    text, low = str(e or ""), str(e or "").lower()
    if isinstance(e, Busy) or is_busy(e):
        return "busy", "Busy or overloaded right now"
    if "429" in text or "too many" in low or "rate limit" in low or "quota" in low:
        return "busy", "Rate limited right now"
    if isinstance(e, httpx.ReadTimeout) or "timed out" in low or "timeout" in low:
        return "busy", "Not answering (timed out)"
    if isinstance(e, Unreadable):
        return "busy", "Answered, but the answer was empty or unreadable"
    why = explain(e, pid, model)
    if _key_refused(e) or "404" in text or "not found" in low:
        return "down", (why or "Key refused, or the model isn't available to it")[:110]
    if "connect" in low or "refused" in low or "getaddrinfo" in low or "nodename" in low or "name resolution" in low or "unreachable" in low:
        return "down", "Can't reach the service"
    return "down", (why or "Not answering")[:110]


def provider_status(force: bool = False) -> dict:
    """Every saved service, tested with one tiny call to its first model (in parallel, cached briefly):
    green when it answered, amber when it's busy or not answering right now, red when it's refused or
    unreachable, grey when nothing is saved to test. This is what the status lights on the AI page show."""
    import time as _time
    from concurrent.futures import ThreadPoolExecutor
    v = _vault()
    now = _time.time()
    chain_ids = [prof["provider"] for prof in _chain()]
    order = ([v["active"]] if v["active"] in v["providers"] else []) + [pid for pid in chain_ids if pid != v["active"]]
    order += [pid for pid in v["providers"] if pid not in order]
    roles = {cp: ("Primary" if cp == v["active"] else f"Fallback {i if chain_ids[:1] == [v['active']] else i + 1}")
             for i, cp in enumerate(chain_ids)}

    def _one(pid):
        pr = v["providers"][pid]
        row = {"provider": pid, "label": PROVIDERS[pid][0], "models": pr["models"], "nkeys": len(pr["keys"]),
               "key_hints": [x[-4:] if len(x) >= 4 else "" for x in pr["keys"]],
               "role": roles.get(pid, "Primary" if pid == v["active"] else "Saved")}
        if not _profile_ok(pid, pr):
            row.update(state="off", detail="No key saved" if not pr["keys"] and pid not in NO_KEY
                       else "No model chosen" if not pr["models"] else "Not set up")
            return row
        cache_key = _status_key(pid)
        hit = _status_cache.get(cache_key)
        if hit and not force and now - hit[0] < STATUS_TTL:
            row.update(hit[1])
            return row
        model = pr["models"][0]
        t0 = _time.time()
        try:
            _ask_profile(pid, pr, model, 'Answer with a JSON array that holds the single string "ok".',
                         {"type": "ARRAY", "items": {"type": "STRING"}}, timeout=12, tries=1)
            res = {"state": "ok", "detail": f"{model} answered in {_time.time() - t0:.1f}s"}
        except Exception as e:  # noqa: BLE001 - the light's whole job is to report this failure plainly
            state, why = _status_of(e, pid, model)
            res = {"state": state, "detail": why}
        _status_cache[cache_key] = (now, res)
        row.update(res)
        return row

    with ThreadPoolExecutor(max_workers=min(6, len(order) or 1)) as ex:
        # ThreadPoolExecutor does not propagate contextvars.  Bind the owner here so status
        # caches and redaction still belong to the account that requested the probe.
        rows = list(ex.map(ctx.bind(_one), order)) if order else []
    return {"providers": rows,
            "not_connected": [PROVIDERS[p][0] for p in PROVIDERS if p not in v["providers"]],
            "at": now}


def _watch_user() -> None:
    """One health pass in the current user's (or the explicit server/local) context."""
    r = provider_status(force=True)
    by = {row["provider"]: row["state"] for row in r["providers"]}
    act = _vault()["active"]
    if by.get(act) == "down":
        for prof in _chain():
            if prof["provider"] != act and by.get(prof["provider"]) == "ok":
                nv = _vault()
                nv["active"] = prof["provider"]
                _write_vault(nv)
                break


def _watch_once() -> None:
    """Refresh each account's own saved services without ever sharing a vault.

    With accounts enabled there is no meaningful single server owner: run one pass per enabled account
    in that account's context.  With accounts off, retain the legacy server/local vault and .env behavior.
    A database failure fails closed rather than falling back to another account's key.
    """
    if not config.ACCOUNTS:
        _watch_user()
        return
    try:
        from . import auth
        uids = auth.user_ids()
    except Exception:
        return
    for uid in uids:
        try:
            with ctx.as_user(uid):
                _watch_user()
        except Exception:
            # One broken account must not stop the other accounts' health checks.
            continue


def _status_watch() -> None:
    import time as _time
    while True:
        _time.sleep(1800)   # every 30 minutes, with nobody watching
        try:
            _watch_once()
        except Exception:  # noqa: BLE001 - the watcher must never die or take the server with it
            pass


threading.Thread(target=_status_watch, daemon=True).start()


class AIError(RuntimeError):
    """A failed AI call. `wait` is how many seconds the service asked us to wait before trying again, when it
    said so (a Retry-After header, or Gemini's retryDelay)."""
    def __init__(self, message, wait=None, daily=False):
        super().__init__(message)
        self.wait = wait
        self.daily = daily        # the limit is for the whole day, so waiting a minute won't help


class Unreadable(AIError):
    """The AI answered (and the service counts its tokens), but the answer can't be used: cut off, blocked, broken."""
    def __init__(self, message, sent=0, wrote=0):
        super().__init__(message)
        self.sent, self.wrote = sent, wrote


problem = {"text": "", "at": 0.0}       # legacy server/local problem, kept for compatibility
_problems = {}                           # owner -> the same shape, private to that account


def _problem_current():
    if _unbound_account():
        # Do not write an account-less failure into the legacy server banner.
        return {"text": "", "at": 0.0}
    owner = _owner()
    if owner is None:
        return problem
    return _problems.setdefault(owner, {"text": "", "at": 0.0})


def problem_info() -> dict:
    """A copy of the current owner's last AI failure, never another account's."""
    return dict(_problem_current())


class Busy(RuntimeError):
    """The AI on this machine was answering other live streams the whole time this one waited. Not a fault: that
    check is skipped, so it does not raise the warning on the dashboard."""



# Retry settings for read timeouts (network issues)
TRIES = 3
RATE_WAIT = (20, 40)      # seconds to wait after "too many requests", when the service doesn't say how long
BUSY_WAIT = (5, 10)       # and after the service says it is overloaded (HTTP 5xx)
MAX_WAIT = 60             # never wait longer than this for one retry
LIVE_MAX_WAIT = 15        # a live check has a short budget of its own
READ_TIMEOUT_RETRIES = 3
READ_TIMEOUT_BASE_WAIT = 5  # base seconds for exponential backoff

def _retry_on_read_timeout(func, *args, max_retries=READ_TIMEOUT_RETRIES, base_wait=READ_TIMEOUT_BASE_WAIT, **kwargs):
    """Retry a function on httpx.ReadTimeout with exponential backoff."""
    import httpx
    last_exc = None
    for attempt in range(max_retries):
        try:
            return func(*args, **kwargs)
        except httpx.ReadTimeout as e:
            last_exc = e
            if attempt < max_retries - 1:
                wait_time = base_wait * (2 ** attempt)  # 5, 10, 20...
                import time
                time.sleep(wait_time)
                continue
            raise
        except Exception:
            raise
    raise last_exc

# Ollama answers only as many questions at once as it has slots. Sending more just makes them wait inside Ollama
# until the live timeout cuts them off, and each of those looked like "couldn't reach Ollama". So a live question
# waits for a slot here, and one that cannot get a slot in time is skipped instead of failing.
_local_gate = threading.BoundedSemaphore(config.LOCAL_AI_SLOTS)


def is_busy(e) -> bool:
    """The service itself is overloaded or down for the moment (HTTP 5xx): the key and the setup are fine."""
    return bool(re.search(r"\bHTTP 5\d\d\b", str(e)))


def explain(e, about: str = "", model: str = "") -> str:
    """What went wrong with an AI call, in words the owner can act on."""
    if isinstance(e, Busy):
        return ""
    text, low = str(e), str(e).lower()
    who = ALIASES.get(about, about) if about else provider()      # the service being asked about
    service = PROVIDERS.get(who, ("The AI service",))[0]
    if who == "ollama" and isinstance(e, httpx.ReadTimeout):
        # Ollama was reached and started answering: it is running, just too slow for the work given to it
        return ("Ollama is running but answers too slowly for this many recordings at once. Record fewer streams, "
                "pick a smaller model on the AI page, or allow a longer wait (UNKNOWN_CLIPPER_LIVE_AI_TIMEOUT).")
    name = model or (models() or ["?"])[0]
    m = re.match(r"HTTP (\d{3})\b", text)
    status = m.group(1) if m else ""
    if is_busy(e):
        return f"{service} is very busy right now. Try again in a minute, or pick another model."
    if status in ("401", "403") or "api key" in low or "api_key" in low or "unauthorized" in low or "permission" in low:
        return f"{service} refused the key. Paste a working key on the AI page."
    # A complaint about one request setting ("`temperature` is deprecated for this model") is not a retired model.
    refused_setting = bool(re.search(r"\b(temperature|top_p|top_k|max_tokens|stop_sequences|response_format|tool_choice|"
                                     r"frequency_penalty|presence_penalty|thinking)\b", low))
    if not refused_setting and ("no longer available" in low or "deprecated" in low or "retired" in low or "discontinued" in low):
        return f"{service} has retired \"{name}\" (or it isn't available to new keys). Open the AI page, press Find models and pick a newer model."
    if status == "404" and "not found for account" in low:
        # NVIDIA lists the model, but its function is not enabled for this account/key.
        return (f"{service} doesn't offer this model to this account, so it can't be used with this key. "
                "Pick a different model on the AI page: press Find models, choose another one and test it.")
    # Only a 404 that is about a model says the model is unknown. A 400 like "API key not found" or a stray
    # "404" inside some other message must not be reported as an unknown model.
    if (status == "404" and "model" in low) or (not status and ("404" in text or "not found" in low or "does not exist" in low or "unknown model" in low or "not_found" in low)) \
            or (status and "is not found for api version" in low):
        return f"{service} doesn't know the model \"{name}\". Open the AI page, press Find models and pick one from the list."
    if "429" in text or "quota" in low or "rate limit" in low or "exhausted" in low:
        return f"{service} says the key has hit its limit or has no credit left. Check the account with {service}, or try again later."
    if "connect" in low or "timed out" in low or "timeout" in low or "getaddrinfo" in low or "refused" in low or "nodename" in low or "servname" in low or "nameresolutionerror" in low or "name resolution" in low:
        return f"Unknown Clipper couldn't reach {service}. Check the internet connection" + (" and that Ollama is running." if who == "ollama" else ".")
    return ""


def note_problem(e):
    import time
    why = explain(e)
    if why:
        _problem_current().update(text=why, at=time.time())


def clear_problem():
    _problem_current().update(text="", at=0.0)


def asked_wait(r) -> float | None:
    """How long the service asked us to wait, in seconds, or None when it didn't say."""
    try:
        v = (r.headers.get("retry-after") or "").strip()
        if v:
            return max(0.0, float(v))
    except (ValueError, AttributeError):
        pass
    m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', getattr(r, "text", "") or "")
    return float(m.group(1)) if m else None


def _fail(r, model, secret=None):
    text = redact(r.text[:300], secret)
    limited = r.status_code in (429, 503)
    raise AIError(f"HTTP {r.status_code} {text}", wait=asked_wait(r) if limited else None,
                  daily=limited and bool(re.search(r"PerDay|per day|daily", r.text or "", re.I)))


# ---------------------------------------------------------------- the schema, said in words for chat models
def _json_schema(s):
    """Gemini's schema spelling (ARRAY, OBJECT...) as ordinary JSON Schema."""
    if isinstance(s, dict):
        return {k: (v.lower() if k == "type" and isinstance(v, str) else _json_schema(v)) for k, v in s.items()}
    if isinstance(s, list):
        return [_json_schema(x) for x in s]
    return s


def _wrapped(prompt, schema):
    return (prompt + "\n\nAnswer with JSON only, no other text and no code fences: one object with a single key "
            "\"items\", whose value follows this JSON Schema:\n" + json.dumps(_json_schema(schema)))


def _json_chunks(text: str):
    """Every balanced {...} or [...] in the text, in the order they appear."""
    out, depth, start, in_str, esc = [], 0, None, False, False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            if depth == 0:
                start = i
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0 and start is not None:
                out.append(text[start:i + 1])
                start = None
            elif depth < 0:
                depth = 0
    return out


def _parse(text):
    """The JSON in an answer, even if the model wrapped it in a code fence or a sentence.

    A model that is not careful sometimes puts a sentence in front of the JSON,
    or a second object after it, or forgets a comma. The JSON is looked for
    inside the answer rather than demanded of it."""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    out = None
    try:
        out = json.loads(text)
    except ValueError:
        for chunk in _json_chunks(text):
            try:
                out = json.loads(chunk)
                break
            except ValueError:
                continue
        if out is None:
            m = re.search(r"[\[{].*[\]}]", text, re.S)
            if not m:
                raise AIError("The AI did not answer with JSON.")
            try:
                out = json.loads(m.group(0))
            except ValueError:
                raise AIError("The AI did not answer with JSON.")
    if isinstance(out, dict) and "items" in out:
        out = out["items"]
    return out


# ---------------------------------------------------------------- one call
def _profile_for_model(model: str):
    """The saved service that has this model chosen, first in the failover order.

    Include incomplete saved profiles in the second pass.  Otherwise a model belonging to a profile with
    no key could be sent through the active profile's key merely because that profile was not in the chain.
    """
    for prof in _chain():
        if model in prof["models"]:
            return prof
    v = _vault()
    for pid, pr in v["providers"].items():
        if model in (pr.get("models") or []):
            return {"provider": pid, "keys": list(pr.get("keys") or []), "models": list(pr.get("models") or []),
                    "base_url": pr.get("base_url") or PROVIDERS[pid][1]}
    chain = _chain()
    return chain[0] if chain else None


def _key_refused(e) -> bool:
    """This key (or what it pays for) was refused, so the service's next saved key may still answer:
    a bad or expired key, a spent wallet, or this key's share of the rate limit."""
    text = str(e or "")
    if re.search(r"\bHTTP (401|402|403)\b", text):
        return True
    low = text.lower()
    return any(w in low for w in ("too many requests", "rate limit", "quota", "api key", "unauthorized",
                                  "insufficient", "no credit", "can't cover", "cannot cover",
                                  "payment required", "invalid_api_key", "invalid api key"))


def call(model: str, prompt: str, schema: dict, timeout: float | None = None, temperature: float = 0.4,
         images=None, thinking: str = "", tries=None, provider: str = None):
    """Ask one model. Returns (the parsed JSON answer, tokens sent, tokens written back).

    `timeout` is how long one answer may take. A live stream passes a short one, because a slow
    answer must not stop the recording. `images`: pictures shown with the question, as (bytes, type) pairs,
    for the models that can look at them. `thinking` is only understood by Gemini (a number is a thinking
    budget, a word a thinking level) and is left out for every other service.
    When timeout is None (non-live), config.AI_TIMEOUT is used as the default (default 600s).
    The model may belong to any saved service: that service's own keys are tried in turn when one is refused,
    and the caller (ask_ai) moves on to the next model — the next service in the failover order — when none answers."""
    # An explicit provider wins: the same model id can be saved under two services, and only the
    # named one's key/address may be used for it. Without one, the model name decides (legacy).
    prof = _profile_by_provider(provider) if provider else _profile_for_model(model)
    pid = prof["provider"] if prof else provider()
    how = PROVIDERS.get(pid, ("", "", "openai"))[2] if pid in PROVIDERS else "openai"
    # Use AI_TIMEOUT as default for non-live calls (when timeout is None)
    effective_timeout = timeout if timeout is not None else config.AI_TIMEOUT
    saved_profile = _vault()["providers"].get(pid)
    keys = _profile_keys(pid, saved_profile)
    if not keys:
        raise ValueError(f"Save a key for {pid or 'this AI service'} first.")
    if prof is not None:
        base = (saved_profile or prof).get("base_url") or PROVIDERS.get(pid, ("", ""))[1]
        if not base:
            raise ValueError(f"Set an address for {pid} first.")
    else:
        base = base_url()
    last = None
    for k in keys:
        try:
            if how == "gemini":
                result = _gemini(model, prompt, schema, effective_timeout, temperature, images=images, thinking=thinking, tries=tries, key_override=k, base_override=base)
            else:
                result = {"openai": _openai, "anthropic": _anthropic}[how](model, prompt, schema, effective_timeout, temperature, images=images, tries=tries, pid=pid, key_override=k, base_override=base)
        except Exception as e:  # noqa: BLE001 - a refused key hands over to the next saved key; anything else is the caller's to retry
            last = e
            if isinstance(e, Busy) or not _key_refused(e) or k == keys[-1]:
                raise
            continue
        clear_problem()   # AI answered: clear any earlier failure notice
        return result
    raise last


# ---------------------------------------------------------------- Gemini only: hearing sound
# Gemini can listen to a stretch of audio: that is how a decided clip gets its exact cut and its captions from the
# sound itself, and how words in languages the local speech model doesn't know get their exact times. The other
# services can't, so these return None for them and the local transcript is used as it is.
def _env_list(name: str) -> list:
    return [m.strip() for m in os.environ.get(name, "").split(",") if m.strip()]


def _env_is_current() -> bool:
    """The extra model settings in .env belong to the server/local service, not a private account vault."""
    if _owner() is not None:
        return False
    p = str(config.AI_PROVIDER or "").strip().lower()
    return provider() == ALIASES.get(p, p)


def can_hear() -> bool:
    """Can the AI in use listen to audio? Only Gemini can."""
    return ready() and provider() == "gemini"


def audio_models() -> list:
    """The models that listen (UNKNOWN_CLIPPER_AI_AUDIO_MODELS), else the usual ones. Empty when the service can't hear."""
    if not can_hear():
        return []
    return (_env_list("UNKNOWN_CLIPPER_AI_AUDIO_MODELS") if _env_is_current() else []) or models()


def fix_models() -> list:
    """The models for small, simple jobs like proofreading captions (UNKNOWN_CLIPPER_AI_FIX_MODELS), else the usual ones."""
    return (_env_list("UNKNOWN_CLIPPER_AI_FIX_MODELS") if _env_is_current() else []) or models()


def fix_thinking() -> str:
    """How much a Gemini model thinks on those small jobs (UNKNOWN_CLIPPER_AI_FIX_THINKING); nothing for other services."""
    return os.environ.get("UNKNOWN_CLIPPER_AI_FIX_THINKING", "").strip() if provider() == "gemini" and _env_is_current() else ""


def timing_model() -> str:
    """Gemini's speech-to-text model that times each word in any language (UNKNOWN_CLIPPER_AI_TIMING_MODEL), or ""."""
    return os.environ.get("UNKNOWN_CLIPPER_AI_TIMING_MODEL", "").strip() if can_hear() and _env_is_current() else ""


def hear(model: str, prompt: str, audio: tuple, schema: dict, timeout: float | None = None, temperature: float = 0.4,
         provider: str = None):
    """Ask a Gemini model about a stretch of sound (bytes, type): (answer, tokens sent, tokens written), or None
    when the service in use can't listen.
    When timeout is None (non-live), config.AI_TIMEOUT is used as the default (default 600s).
    `provider` names the Gemini service whose key/address to use when the model is saved under a
    specific one; without it the active service's key is used, as before."""
    if not can_hear() or not audio:
        return None
    effective_timeout = timeout if timeout is not None else config.AI_TIMEOUT
    kw = {}
    if provider:
        prof = _profile_by_provider(provider)
        if prof:
            saved = (_vault()["providers"] or {}).get(prof["provider"]) or {}
            ks = _profile_keys(prof["provider"], saved)
            if ks:
                kw["key_override"] = ks[0]
            if prof.get("base_url"):
                kw["base_override"] = prof["base_url"]
    result = _gemini(model, prompt, schema, effective_timeout, temperature, audio=audio, **kw)
    clear_problem()
    return result


def word_times(audio: tuple, lang: str = "", timeout: float = None):
    """Each word said in this sound with its exact start and end, in the language it is said in, from Gemini's
    speech-to-text model (UNKNOWN_CLIPPER_AI_TIMING_MODEL): the local model only knows English. Raises when there is no
    such model (another AI service, or none set), and the local model's times are used instead.
    When timeout is None, config.AI_TIMEOUT is used as the default (default 600s)."""
    model = timing_model()
    if not model or not audio:
        return None
    effective_timeout = timeout if timeout is not None else config.AI_TIMEOUT
    tc = {"mode": {"type": "verbatim", "timestamp_granularities": ["word"]}}
    if re.fullmatch(r"[a-z]{2,3}(-[A-Za-z]{2})?", lang or ""):
        tc["language_codes"] = [lang]
    body = {"model": "models/" + _gem(model), "generation_config": {"transcription_config": tc},
            "input": [{"type": "audio", "data": base64.b64encode(audio[0]).decode(), "mime_type": audio[1]}]}
    # The timing model belongs to one saved service: use that service's own key and address, not
    # whichever service happens to be active (the bare-name lookup used to borrow the active key).
    prof = _profile_for_model(model) or {}
    pid = prof.get("provider") or provider()
    saved = (_vault()["providers"] or {}).get(pid) or {}
    ks = _profile_keys(pid, saved)
    timing_key = ks[0] if ks else key()
    timing_base = saved.get("base_url") or prof.get("base_url") or PROVIDERS.get(pid, ("", ""))[1] or base_url()
    url = os.environ.get("UNKNOWN_CLIPPER_AI_INTERACTIONS", "").strip() or timing_base.rsplit("/models", 1)[0] + "/interactions"
    r = httpx.post(url, json=body, headers={"x-goog-api-key": timing_key}, timeout=effective_timeout)
    if r.status_code != 200:
        _fail(r, model)
    data = r.json()
    u = data.get("usage") or {}
    sent = int(u.get("total_input_tokens") or 0)
    wrote = int(u.get("total_output_tokens") or 0) + int(u.get("total_thought_tokens") or 0)
    num = lambda v: float(str(v or "0").rstrip("s") or 0)                                   # noqa: E731
    found = [{"w": re.sub(r"[\x00-\x1f\x7f]+", " ", str(a.get("text") or "")).strip()[:60],
              "s": round(num(a.get("start_offset")), 2), "e": round(num(a.get("end_offset")), 2)}
             for step in data.get("steps") or [] for part in step.get("content") or [] for a in part.get("annotations") or []
             if a.get("type") == "word_info" and str(a.get("text") or "").strip()]
    clear_problem()
    return found, sent, wrote


def _gemini_text(data):
    """The text in a Gemini answer, or "" when the model answered without any: a safety block, or an
    answer cut off before it began, leaves no candidates, no content, or no parts."""
    cands = data.get("candidates") or []
    if not cands:
        return ""
    parts = (cands[0].get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts)


def see(prompt: str, image: bytes, timeout: float | None = None) -> tuple[str, int, int]:
    """Ask one model about one picture: (the answer as text, tokens in, tokens out).

    Nothing is broken by a service that cannot look at pictures, or a model that is only text: the answer
    comes back empty, or says something the caller does not understand, and the caller carries on without
    it. The picture is a JPEG, passed as base64 inside the ordinary message.
    When timeout is None, config.AI_TIMEOUT is used as the default (default 600s)."""
    routed = model_chain()
    if not ready() or not image or not routed:
        return "", 0, 0
    # The first usable (provider, model) pair decides the endpoint, its key and how it is spoken
    # to. Asking by bare model name through the *active* provider (as this used to) sent a fallback
    # provider's model to the active provider's address whenever the active service was not the
    # first ready one.
    pid, model = routed[0]
    prof = _profile_by_provider(pid) or {}
    saved = (_vault()["providers"] or {}).get(pid) or {}
    ks = _profile_keys(pid, saved)
    use_key = ks[0] if ks else ""
    use_base = prof.get("base_url") or PROVIDERS[pid][1]
    b64 = base64.b64encode(image).decode()
    how = PROVIDERS[pid][2]
    effective_timeout = timeout if timeout is not None else config.AI_TIMEOUT
    if how == "gemini":
        body = {"contents": [{"role": "user", "parts": [
            {"text": prompt},
            {"inline_data": {"mimeType": "image/jpeg", "data": b64}}]}]}
        r = httpx.post(f"{use_base}/{_gem(model)}:generateContent", json=body,
                       headers={"x-goog-api-key": use_key}, timeout=effective_timeout)
        if r.status_code != 200:
            _fail(r, model)
        data = r.json()
        text = _gemini_text(data)
        u = data.get("usageMetadata", {})
        sent = int(u.get("promptTokenCount") or 0)
        return text, sent, max(0, int(u.get("totalTokenCount") or 0) - sent)
    if how == "anthropic":
        body = {"model": model, "max_tokens": SEE_TOKENS, "messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
            {"type": "text", "text": prompt}]}]}
        r = httpx.post(f"{base_url()}/messages", json=body, timeout=effective_timeout,
                       headers={"x-api-key": key(), "anthropic-version": "2023-06-01"})
        if r.status_code != 200:
            _fail(r, model)
        data = r.json()
        text = "".join(p.get("text", "") for p in data.get("content") or [] if p.get("type") == "text")
        u = data.get("usage") or {}
        return text, int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
    headers = {"Authorization": f"Bearer {use_key}"} if use_key else {}
    body = {"model": model, "stream": False, "messages": [{"role": "user", "content": [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}}]}]}
    r = httpx.post(f"{use_base}/chat/completions", json=body, headers=headers, timeout=effective_timeout)
    if r.status_code != 200:
        _fail(r, model)
    data = _openai_body(r)
    choices = data.get("choices") or []
    text = ((choices[0].get("message") or {}).get("content") or "") if choices else ""
    u = data.get("usage") or {}
    return text, int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)


def _gem(model: str) -> str:
    """Gemini names models "models/gemini-2.5-flash"; the address already ends in /models, so only the bare id is used."""
    return model.removeprefix("models/")


def _media_parts(images=None, audio=None) -> list:
    """Pictures and sound as Gemini parts, in order, before the words."""
    parts = [{"inlineData": {"mimeType": typ, "data": base64.b64encode(raw).decode()}} for raw, typ in (images or [])]
    if audio:
        parts.append({"inlineData": {"mimeType": audio[1], "data": base64.b64encode(audio[0]).decode()}})
    return parts


def _gemini(model, prompt, schema, timeout=None, temperature=0.4, images=None, audio=None, thinking="", tries=None, key_override=None, base_override=None):
    url = f"{base_override if base_override is not None else base_url()}/{_gem(model)}:generateContent"
    headers = {"x-goog-api-key": key_override if key_override is not None else key()}
    media = _media_parts(images, audio)
    gen = {"temperature": temperature, "responseMimeType": "application/json", "responseSchema": schema}
    if thinking:                   # a number is a thinking budget (older models), a word a thinking level (newer ones)
        gen["thinkingConfig"] = {"thinkingBudget": int(thinking)} if str(thinking).isdigit() else {"thinkingLevel": str(thinking)}
    body = {"contents": [{"role": "user", "parts": media + [{"text": prompt}]}], "generationConfig": gen}
    
    def _do_post(use_plain=False):
        if use_plain:
            plain = {"contents": [{"role": "user", "parts": media + [{"text": _wrapped(prompt, schema)}]}]}
            return httpx.post(url, json=plain, headers=headers, timeout=timeout)
        return httpx.post(url, json=body, headers=headers, timeout=timeout)
    
    r = _retry_on_read_timeout(_do_post, max_retries=TRIES if tries is None else tries)
    used_plain = False
    if r.status_code in (400, 422) and "api key" not in r.text.lower() and "api_key" not in r.text.lower():
        # Models like Gemma in the Gemini list support generateContent without responseSchema.
        r = _retry_on_read_timeout(_do_post, use_plain=True, max_retries=TRIES if tries is None else tries)
        used_plain = True
    if r.status_code != 200:
        _fail(r, model, key_override if key_override is not None else key())
    data = r.json()
    u = data.get("usageMetadata", {})
    sent = int(u.get("promptTokenCount") or 0)
    wrote = max(0, int(u.get("totalTokenCount") or 0) - sent)    # the answer, and any thinking counted with it
    try:
        text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        parsed = _parse(text) if used_plain else json.loads(text)
    except (KeyError, IndexError, TypeError, ValueError, AIError) as e:
        raise Unreadable("The AI's answer could not be read.", sent, wrote) from e
    return parsed, sent, wrote


def _openai_body(r):
    """The answer, whether the service sent plain JSON or an event stream.

    Some OpenAI-compatible servers answer with a stream of events unless the
    request says otherwise, so the answer is read from whichever shape arrived.
    A model that answers with a tool call instead of a message leaves the JSON in
    the call's arguments, so that is used too."""
    try:
        data = r.json()
    except ValueError:
        data = _from_events(r.text)
    for ch in data.get("choices") or []:
        msg = ch.get("message") or {}
        if (msg.get("content") or "").strip():
            continue
        for call in msg.get("tool_calls") or []:
            args = (call.get("function") or {}).get("arguments")
            if args:
                msg["content"] = args
                break
    return data


def _from_events(text: str) -> dict:
    """Read an answer out of a server-sent event stream."""
    parts, usage, calls = [], {}, {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        chunk = line[5:].strip()
        if not chunk or chunk == "[DONE]":
            continue
        try:
            d = json.loads(chunk)
        except ValueError:
            continue
        usage = d.get("usage") or usage
        for ch in d.get("choices") or []:
            for piece in ((ch.get("message") or {}), (ch.get("delta") or {})):
                if piece.get("content"):
                    parts.append(piece["content"])
                for call in piece.get("tool_calls") or []:
                    i = call.get("index", 0)
                    calls[i] = calls.get(i, "") + ((call.get("function") or {}).get("arguments") or "")
    message = {"content": "".join(parts)}
    if not message["content"] and calls:
        message["content"] = "".join(calls.values())
    return {"choices": [{"message": message}], "usage": usage}


def _openai(model, prompt, schema, timeout=None, temperature=0.4, images=None, tries=None, pid=None, key_override=None, base_override=None):
    use_key = key_override if key_override is not None else key()
    headers = {"Authorization": f"Bearer {use_key}"} if use_key else {}
    content = _wrapped(prompt, schema)
    if images:
        content = [{"type": "text", "text": content}] + [
            {"type": "image_url", "image_url": {"url": f"data:{typ};base64," + base64.b64encode(raw).decode()}} for raw, typ in images]
    body = {"model": model, "messages": [{"role": "user", "content": content}], "stream": False}
    # Most services accept these two extras; a few models refuse one of them, so they are dropped on a refusal.
    extras = [{"temperature": temperature, "response_format": {"type": "json_object"}}, {"response_format": {"type": "json_object"}}, {}]
    if (pid or provider()) in LOCAL_THINKERS:
        # A model on this machine that "thinks" first (Qwen 3, DeepSeek R1...) can spend its whole answer allowance
        # thinking and send back nothing. Thinking is switched off and the answer gets plenty of room; a server that
        # refuses these settings is simply asked again without them.
        room = {"max_tokens": LOCAL_ANSWER_TOKENS, "reasoning_effort": "none", "think": False}
        extras = [{**room, **e} for e in extras[:2]] + extras
    budget = timeout or 180
    # Only a live call (one that passes its own short timeout) waits for a slot on Ollama; an ordinary video never does.
    gated = (pid or provider()) == "ollama" and timeout is not None
    if gated:
        import time
        # A question may wait for a slot only as long as still leaves the answer its usual time. Starting one with
        # less just gets it cut off half-way, and the half-answer slows every other stream while it runs.
        reserve = min(budget, config.LOCAL_AI_ANSWER_SECS)
        began = time.monotonic()
        if not _local_gate.acquire(timeout=max(budget - reserve, 0.01)):
            raise Busy("The AI on this machine was busy with other streams, so this check was skipped.")
        budget = max(budget - (time.monotonic() - began), reserve)
    
    def _do_post(extra):
        return httpx.post(f"{base_override if base_override is not None else base_url()}/chat/completions", json={**body, **extra}, headers=headers, timeout=budget)
    
    r = None
    try:
        for extra in extras:
            r = _retry_on_read_timeout(_do_post, extra, max_retries=TRIES if tries is None else tries)
            if r.status_code not in (400, 422):
                break
    finally:
        if gated:
            _local_gate.release()
    if r.status_code != 200:
        _fail(r, model, key_override if key_override is not None else key())
    data = _openai_body(r)
    u = data.get("usage") or {}
    sent, wrote = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
    first = (data.get("choices") or [{}])[0]
    text = _without_thinking((first.get("message") or {}).get("content"))
    if not text:
        if first.get("finish_reason") == "length":
            raise Unreadable("The model ran out of room before it answered (it may be a model that thinks first). "
                             "Choose a model that doesn't, such as qwen2.5 or llama3.1, on the AI page.", sent, wrote)
        raise Unreadable("The model sent back an empty answer.", sent, wrote)
    return _parse(text), sent, wrote


LOCAL_THINKERS = {"ollama", "lmstudio"}
LOCAL_ANSWER_TOKENS = 8192


def _without_thinking(text) -> str:
    """The answer without a model's written-out thinking (<think>...</think>), which some local models put first."""
    text = re.sub(r"(?is)<think>.*?</think>", "", str(text or ""))
    return re.sub(r"(?is)^.*</think>", "", text).strip()


def _anthropic(model, prompt, schema, timeout=None, temperature=0.4, images=None, tries=None, key_override=None, base_override=None):
    content = [{"type": "image", "source": {"type": "base64", "media_type": typ, "data": base64.b64encode(raw).decode()}}
               for raw, typ in (images or [])] + [{"type": "text", "text": _wrapped(prompt, schema)}]
    body = {"model": model, "max_tokens": 8192, "messages": [{"role": "user", "content": content}]}
    # Some models refuse temperature ("deprecated for this model"), so it is dropped on a refusal and asked again,
    # exactly as _openai does.
    effective_timeout = timeout or 180
    
    def _do_post(extra):
        return httpx.post(f"{base_override if base_override is not None else base_url()}/messages", json={**body, **extra}, timeout=effective_timeout,
                       headers={"x-api-key": key_override if key_override is not None else key(), "anthropic-version": "2023-06-01"})
    
    r = None
    for extra in ({"temperature": temperature}, {}):
        r = _retry_on_read_timeout(_do_post, extra, max_retries=TRIES if tries is None else tries)
        if r.status_code not in (400, 422):
            break
    if r.status_code != 200:
        _fail(r, model, key_override if key_override is not None else key())
    data = r.json()
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    u = data.get("usage") or {}
    return _parse(text), int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
