"""Mask credentials in text before it is sent to a model.

This is a safety net for secrets hard-coded in source, not a guarantee: files known to
hold credentials (``.env``, keys, ...) are never read in the first place. Masking never
adds or removes a line, so line numbers stay valid.
"""

from __future__ import annotations

import re

MASK = "[MASKED SECRET]"

_TOKENS = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_-]{16,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_-]{30,}|hf_[A-Za-z0-9]{20,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})"
)
_PEM = re.compile(
    r"(-----BEGIN [A-Z ]*PRIVATE KEY-----)(.*?)(-----END [A-Z ]*PRIVATE KEY-----)", re.DOTALL
)
# The password runs to the last ``@`` before the path, so one containing ``@`` is covered.
_URL_PASSWORD = re.compile(r"(://[^\s:/@'\"]+:)([^\s/'\"]+)(@)")
_AUTH_HEADER = re.compile(r"\b((?:Basic|Bearer)\s+)(?=[\w+/.-]*[\d=])[\w+/.=-]{16,}")
_NAME = r"[\w-]*(?:api[_-]?key|secret|token|passwd|password|passphrase|private[_-]?key|credential)[\w-]*"
# Names that say where a secret is, or talk about one, rather than holding it.
_ABOUT = re.compile(
    r"(?i)(?:url|uri|path|file|dir|endpoint|env|env_var|name|field|header|type|regex|pattern"
    r"|message|msg|error|label|help|hint|title|description|placeholder|prompt)$"
)
# Only these may hold a passphrase with spaces; "tokenizer": "Splits text" must survive.
_PASSPHRASE = re.compile(r"(?i)passw|passphrase|secret")
_QUOTED = re.compile(
    rf"(?i)(\b({_NAME})\\?[\"']?\]?\s*(?::\s*[A-Za-z_][\w.\[\] |]*?=|==|!=|:=|=>|[:=])"
    r"\s*[bru]?\\?([\"']))((?:(?!\3)[^\n\\]){8,})(?=\\?\3)"
)
_YAML = re.compile(rf"(?im)(\b({_NAME}):[ \t]+)([A-Za-z0-9+/=_.!@#$%^&*-]{{8,}})(?=[ \t]*$)")
# ``NAME=value`` as in shell, Dockerfile and ini files. The prefix allows numbered views.
_ASSIGNED = re.compile(
    rf"(?im)^((?:[ \t]*\d+[ \t]*[|│█])?[ \t]*(?:(?:export|ENV|ARG|-)[ \t]+)?({_NAME})([ \t]*=[ \t]*))"
    r"([A-Za-z0-9+/=_.!@#$%^&*~-]{8,})(?=[ \t]*$)"
)
# Values that name a secret rather than being one: ACCESS_TOKEN, x-api-key, a variable.
_IDENTIFIER = re.compile(r"[A-Z]+(?:_[A-Z0-9]+)+|[a-z]+(?:_[a-z]+)+|[a-z]+(?:-[a-z]+)+")
# Templates, placeholders, and addresses.
_TEMPLATE = re.compile(r".*(?:\$\{[^}]*\}|\{\{.*\}\}|\{[\w.]*\}).*|<.*>|\$\w+|\w+://.*")


def _is_secret(name: str, value: str) -> bool:
    if _ABOUT.search(name) or _IDENTIFIER.fullmatch(value) or _TEMPLATE.fullmatch(value):
        return False
    return not any(c.isspace() for c in value) or bool(_PASSPHRASE.search(name))


def _quoted(match: re.Match[str]) -> str:
    return match[1] + MASK if _is_secret(match[2], match[4]) else match[0]


def _yaml(match: re.Match[str]) -> str:
    value = match[3]
    # Without a digit, mixed case reads as a type or variable (``token: AccessToken``).
    plausible = any(c.isdigit() for c in value) or (value.isalpha() and value.islower())
    return match[1] + MASK if plausible and _is_secret(match[2], value) else match[0]


def _assigned(match: re.Match[str]) -> str:
    name, equals, value = match[2], match[3], match[4]
    # Lower-case names are usually code, unless written like a config file entry.
    config_style = name.isupper() or (equals == "=" and any(c.isdigit() for c in value))
    code = re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+|[\d_.]+|(?:\.{0,2}|~)/.*", value)
    if not config_style or code or not _is_secret(name, value):
        return match[0]
    return match[1] + MASK


def mask_secrets(text: str) -> str:
    text = _PEM.sub(lambda m: m[1] + MASK + "\n" * m[2].count("\n") + m[3], text)
    text = _TOKENS.sub(MASK, text)
    text = _URL_PASSWORD.sub(
        lambda m: m[0] if _TEMPLATE.fullmatch(m[2]) else m[1] + MASK + m[3], text
    )
    text = _AUTH_HEADER.sub(rf"\1{MASK}", text)
    text = _QUOTED.sub(_quoted, text)
    text = _YAML.sub(_yaml, text)
    return _ASSIGNED.sub(_assigned, text)
