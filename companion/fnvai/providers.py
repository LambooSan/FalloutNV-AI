"""Providers: where models live. An address, the key that goes with it, and how the server is handled.

Roles and rotation slots name a provider by id (`provider: openrouter`) instead of repeating its address
and key. Built-in providers cover the known cloud services and a model server on this computer;
`providers:` in config.yaml adds servers of the player's own and may change a built-in's settings.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, fields

# Not provider ids: what `provider:` said before the catalog existed.
INLINE = "openai_compatible"  # the address and key are written in the model's own settings
MOCK = "mock"                 # answers without any model
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


@dataclass
class Provider:
    name: str
    base_url: str
    api_key_env: str = ""          # the variable (or keys.yaml entry) holding the key; "" = none needed
    # LM Studio / Bionic: load the models used here with this context, reload them if the server unloaded
    # them or loaded them with its own default, and free GPU memory taken by other chat models.
    autoload: bool = False
    context_length: int = 8192
    unload_other_models: bool = True
    builtin: bool = False


# What a provider decides for every model it serves: copied into each model that names it.
SERVED = ("base_url", "api_key_env", "autoload", "context_length", "unload_other_models")

BUILTIN = {
    "openrouter": Provider("OpenRouter", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY", builtin=True),
    "openai": Provider("OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY", builtin=True),
    "anthropic": Provider("Anthropic", "https://api.anthropic.com/v1", "ANTHROPIC_API_KEY", builtin=True),
    "gemini": Provider("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY",
                       builtin=True),
    "deepseek": Provider("DeepSeek", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY", builtin=True),
    "groq": Provider("Groq", "https://api.groq.com/openai/v1", "GROQ_API_KEY", builtin=True),
    "mistral": Provider("Mistral", "https://api.mistral.ai/v1", "MISTRAL_API_KEY", builtin=True),
    "local": Provider("Этот компьютер (LM Studio / Bionic)", "http://localhost:11434/v1", autoload=True, builtin=True),
}
_SETTINGS = {f.name for f in fields(Provider)} - {"builtin"}


def check_id(provider_id: str) -> str:
    if not _ID.match(provider_id or "") or provider_id in (INLINE, MOCK):
        raise ValueError(f"not a provider id: {provider_id!r} (latin letters, digits, - and _)")
    return provider_id


def catalog(own: dict | None) -> dict[str, Provider]:
    """The built-in providers with the player's `providers:` on top: new servers, changed built-ins."""
    result = {pid: Provider(**asdict(p)) for pid, p in BUILTIN.items()}
    for pid, settings in (own or {}).items():
        check_id(pid)
        settings = dict(settings or {})
        unknown = set(settings) - _SETTINGS
        if unknown:
            raise ValueError(f"providers.{pid}: unknown settings {', '.join(sorted(unknown))}")
        if pid in result:
            result[pid] = Provider(**{**asdict(result[pid]), **settings, "builtin": True})
        else:
            if not settings.get("base_url"):
                raise ValueError(f"providers.{pid} needs a base_url")
            result[pid] = Provider(**{"name": pid, **settings})
    return result


def own(providers: dict[str, Provider | dict]) -> dict:
    """What config.yaml keeps of a catalog: the player's servers, and only what differs in a built-in."""
    result = {}
    for pid, provider in providers.items():
        settings = {k: v for k, v in (asdict(provider) if isinstance(provider, Provider) else provider).items()
                    if k in _SETTINGS}
        if pid in BUILTIN:
            builtin = asdict(BUILTIN[pid])
            settings = {k: v for k, v in settings.items() if v != builtin[k] and k != "name"}
            if settings:
                result[pid] = settings
        else:
            result[check_id(pid)] = settings
    return result


def by_address(providers: dict[str, Provider], base_url: str) -> str:
    """The id of the provider at this address, or ""."""
    url = (base_url or "").rstrip("/")
    return next((pid for pid, p in providers.items() if p.base_url.rstrip("/") == url), "")


def service_keys() -> dict[str, str]:
    """Known services' addresses and their key variables."""
    return {p.base_url: p.api_key_env for p in BUILTIN.values() if p.api_key_env}
