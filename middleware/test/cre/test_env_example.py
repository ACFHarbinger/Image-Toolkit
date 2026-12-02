"""The root .env.example lists every CRE setting with its real default."""

from __future__ import annotations

from pathlib import Path

from middleware.src.cre.core.config import Settings

_ENV_EXAMPLE = Path(__file__).resolve().parents[3] / ".env.example"


def _aliases() -> dict[str, str]:
    """validation_alias -> field name for every Settings field."""
    out = {}
    for name, field in Settings.model_fields.items():
        alias = field.validation_alias
        assert isinstance(alias, str), f"{name}: expected a plain env alias, got {alias!r}"
        out[alias] = name
    return out


def _entries() -> dict[str, str]:
    entries = {}
    for raw in _ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        assert sep, f"not a KEY=value line: {raw!r}"
        entries[key.strip()] = value.strip()
    return entries


def test_every_setting_is_listed():
    missing = set(_aliases()) - set(_entries())
    assert not missing, f".env.example is missing {sorted(missing)}"


def test_no_stale_keys():
    stale = set(_entries()) - set(_aliases())
    assert not stale, f".env.example lists keys Settings no longer reads: {sorted(stale)}"


def test_values_are_the_defaults():
    aliases = _aliases()
    for key, value in _entries().items():
        default = Settings.model_fields[aliases[key]].default
        expected = "" if default is None else str(default)
        assert value == expected, f"{key}={value!r}, Settings default is {expected!r}"


def test_api_key_is_an_empty_placeholder():
    assert _entries()["ANTHROPIC_API_KEY"] == ""


def test_file_loads_through_settings(monkeypatch):
    for alias in _aliases():
        monkeypatch.delenv(alias, raising=False)

    cfg = Settings(_env_file=str(_ENV_EXAMPLE))

    for alias, name in _aliases().items():
        default = Settings.model_fields[name].default
        got = getattr(cfg, name)
        assert got == default or (default is None and got == ""), alias
