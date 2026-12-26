import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
FIELD_TYPES = {"text", "date", "number", "signature"}
REVIEW = {"exceptions", "always"}
CHECKS = {
    "date_order": {"before", "after"}, "not_past": {"field"},
    "sections": {"required"}, "limits": {"limit", "result"},
    "filled": {"columns"}, "different": {"a", "b"},
}


class ConfigError(ValueError):
    pass


def _int(name, default):
    return int(os.getenv(name) or default)


def _float(name):
    return float(os.environ[name]) if os.getenv(name) else None


def load_env():
    """Read NAME=value lines from .env. What is already set in the environment wins."""
    path = Path(os.getenv("CHUNKTRAIL_ENV_FILE") or ROOT / ".env")
    if path.exists():
        for line in path.read_text("utf-8").splitlines():
            name, eq, value = line.partition("=")
            if eq and not name.lstrip().startswith("#"):
                os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(
        os.getenv("CHUNKTRAIL_DATA", ROOT / "data")))
    # "name:role:key" entries separated by commas. Empty means demo mode.
    keys: str = field(default_factory=lambda: os.getenv("CHUNKTRAIL_KEYS", ""))
    max_upload_mb: int = field(default_factory=lambda: _int("CHUNKTRAIL_MAX_UPLOAD_MB", 200))
    max_pages: int = field(default_factory=lambda: _int("CHUNKTRAIL_MAX_PAGES", 0))  # 0: no limit
    requests_per_minute: int = field(default_factory=lambda: _int("CHUNKTRAIL_RPM", 900))
    uploads_per_minute: int = field(default_factory=lambda: _int("CHUNKTRAIL_UPLOADS_PM", 60))
    inbox: str = field(default_factory=lambda: os.getenv("CHUNKTRAIL_INBOX", ""))
    webhook_url: str = field(default_factory=lambda: os.getenv("CHUNKTRAIL_WEBHOOK_URL", ""))
    webhook_secret: str = field(default_factory=lambda: os.getenv("CHUNKTRAIL_WEBHOOK_SECRET", ""))
    # "exceptions": approve by rule when every check passes. "always": a person decides.
    review: str = field(default_factory=lambda: os.getenv("CHUNKTRAIL_REVIEW", "exceptions"))
    webhook_attempts: int = field(default_factory=lambda: _int("CHUNKTRAIL_WEBHOOK_ATTEMPTS", 5))

    # The AI service. "off": nothing leaves this server. "azure" or "openai": see README.
    ai: str = field(default_factory=lambda: os.getenv("CHUNKTRAIL_AI") or "off")
    ai_endpoint: str = ""
    ai_key: str = field(default="", repr=False)
    ai_chat_model: str = ""
    ai_embed_model: str = ""
    ai_api_version: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_API_VERSION") or "2024-10-21")
    ai_query_prefix: str = field(default_factory=lambda: os.getenv("CHUNKTRAIL_AI_QUERY_PREFIX", ""))
    ai_passage_prefix: str = field(default_factory=lambda: os.getenv("CHUNKTRAIL_AI_PASSAGE_PREFIX", ""))
    ai_temperature: float | None = field(default_factory=lambda: _float("CHUNKTRAIL_AI_TEMPERATURE"))
    # Search with words and meaning: passages found by word for each one found by meaning.
    ai_word_places: int = field(default_factory=lambda: max(1, _int("CHUNKTRAIL_AI_WORD_PLACES", 3)))
    ai_timeout: int = field(default_factory=lambda: _int("CHUNKTRAIL_AI_TIMEOUT", 60))
    ai_attempts: int = field(default_factory=lambda: _int("CHUNKTRAIL_AI_ATTEMPTS", 3))
    ai_breaker_failures: int = field(default_factory=lambda: _int("CHUNKTRAIL_AI_BREAKER_FAILURES", 5))
    ai_breaker_seconds: int = field(default_factory=lambda: _int("CHUNKTRAIL_AI_BREAKER_SECONDS", 30))
    ai_parallel: int = field(default_factory=lambda: _int("CHUNKTRAIL_AI_PARALLEL", 4))
    ai_requests_per_minute: int = field(default_factory=lambda: _int("CHUNKTRAIL_AI_RPM", 30))
    ai_daily_tokens: int = field(default_factory=lambda: _int("CHUNKTRAIL_AI_DAILY_TOKENS", 0))  # 0: no limit
    # Prices per million tokens, in your currency. Costs are shown only when they are set.
    ai_price_in: float | None = field(default_factory=lambda: _float("CHUNKTRAIL_AI_PRICE_IN"))
    ai_price_out: float | None = field(default_factory=lambda: _float("CHUNKTRAIL_AI_PRICE_OUT"))
    ai_price_embed: float | None = field(default_factory=lambda: _float("CHUNKTRAIL_AI_PRICE_EMBED"))
    ai_currency: str = field(default_factory=lambda: os.getenv("CHUNKTRAIL_AI_CURRENCY") or "USD")

    def __post_init__(self):
        if self.ai not in ("off", "azure", "openai"):
            raise ConfigError("CHUNKTRAIL_AI must be off, azure or openai.")
        if self.ai != "off":
            family, address = (("AZURE_OPENAI", "AZURE_OPENAI_ENDPOINT") if self.ai == "azure"
                               else ("OPENAI", "OPENAI_BASE_URL"))
            self.ai_endpoint = self.ai_endpoint or os.getenv(address) or (
                "" if self.ai == "azure" else "https://api.openai.com/v1")
            self.ai_key = self.ai_key or os.getenv(f"{family}_API_KEY", "")
            self.ai_chat_model = self.ai_chat_model or os.getenv(f"{family}_MODEL", "")
            self.ai_embed_model = self.ai_embed_model or os.getenv(f"{family}_EMBEDDING_MODEL", "")
            if not self.ai_endpoint or not self.ai_key or not (self.ai_chat_model or self.ai_embed_model):
                raise ConfigError(f"CHUNKTRAIL_AI={self.ai} needs {address}, {family}_API_KEY and at least one "
                                  f"of {family}_MODEL and {family}_EMBEDDING_MODEL.")
        if self.review not in REVIEW:
            raise ConfigError(f"CHUNKTRAIL_REVIEW must be one of {sorted(REVIEW)}.")


def check_type(name, spec):
    """Validate one document type so that mistakes surface when it is saved."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", str(name)):
        raise ConfigError("Type names use lower-case letters, digits and underscores.")
    if not isinstance(spec, dict) or not isinstance(spec.get("match"), dict) or not spec["match"]:
        raise ConfigError(f"{name}: 'match' needs at least one phrase with a weight.")
    if spec.get("review", "exceptions") not in REVIEW:
        raise ConfigError(f"{name}: review must be one of {sorted(REVIEW)}.")
    for phrase, weight in spec["match"].items():
        if not isinstance(weight, (int, float)):
            raise ConfigError(f"{name}: the weight of '{phrase}' must be a number.")
    fields = spec.get("fields") or {}
    if not isinstance(fields, dict):
        raise ConfigError(f"{name}: 'fields' must be a mapping.")
    for key, f in fields.items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,60}", str(key)):
            raise ConfigError(f"{name}: field name '{key}' must be letters and digits.")
        if isinstance(f, dict) and f.get("headings"):
            f.setdefault("labels", [])      # a heading above the value is enough
        if not isinstance(f, dict) or not isinstance(f.get("labels"), list) or not (f["labels"] or f.get("headings")):
            raise ConfigError(f"{name}.{key}: 'labels' needs at least one label.")
        if not all(isinstance(x, str) for x in f.get("headings") or []):
            raise ConfigError(f"{name}.{key}: 'headings' must be a list of headings.")
        if f.get("type", "text") not in FIELD_TYPES:
            raise ConfigError(f"{name}.{key}: type must be one of {sorted(FIELD_TYPES)}.")
        try:
            re.compile(f.get("pattern", ""))
            if any(re.compile(p).groups != 1 for p in f.get("phrases") or []):
                raise ConfigError(f"{name}.{key}: each phrase needs one group in brackets, for the value.")
        except (re.error, TypeError) as exc:
            raise ConfigError(f"{name}.{key}: invalid pattern ({exc}).") from exc
    for c in spec.get("checks") or []:
        kind = c.get("type") if isinstance(c, dict) else None
        if kind not in CHECKS:
            raise ConfigError(f"{name}: check type must be one of {sorted(CHECKS)}.")
        if CHECKS[kind] - set(c):
            raise ConfigError(f"{name}: check '{kind}' needs {sorted(CHECKS[kind] - set(c))}.")
        for ref in ("before", "after", "field"):
            if ref in CHECKS[kind] and c[ref] not in fields:
                raise ConfigError(f"{name}: check '{kind}' refers to unknown field '{c[ref]}'.")


def load_doctypes(overrides=None):
    config = yaml.safe_load((ROOT / "config" / "doctypes.yaml").read_text("utf-8"))
    for name, spec in (overrides or {}).items():
        config["types"][name] = spec
    for name, spec in config["types"].items():
        check_type(name, spec)
    config["version"] = hashlib.sha256(
        json.dumps(config, sort_keys=True).encode()).hexdigest()[:12]
    return config
