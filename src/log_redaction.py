"""Sanitize call arguments and results before encoding or truncation."""

import re

_MASK = "[redacted]"
# Prefer dropping a suspicious free-text value to guessing where a secret ends.
# This includes errors and rejected command lines, before any size truncation.
_CREDENTIAL = (
    r"password|passwd|passphrase|secret|credential|api[ _-]?key|private[ _-]?key|"
    r"access[ _-]?key|token|authorization|cookie|密码|口令|密钥|私钥|令牌|凭据"
)
_SECRET = re.compile(
    _CREDENTIAL + r"|auth[ _-]?key|(?:^|[_.-])(?:pwd|auth|key|session[_-]?id)$",
    re.IGNORECASE,
)
_CONNECTION = {"host", "hostname", "port", "user", "username", "proxy", "host_key"}
_TEXT = re.compile(
    r"-----\s*(?:begin|end) [^-\r\n]*private key|"
    r"(?:bearer|basic)\s+\S+|"
    r"sk-[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9]{20,}|github_pat_\w{20,}|"
    r"akia[a-z0-9]{16}|eyj[\w-]+\.[\w-]+\.[\w-]+|"
    r"\[(?:servers|projects)\.[\w.-]+\]|"
    rf"(?:{_CREDENTIAL}|pwd|username|hostname|host|auth)"
    r"(?:[_.-][\w.-]{1,64}|key|id)?[\"']?\s*[:=：]|"
    rf"setenv\s+[\w.-]{{0,64}}(?:{_CREDENTIAL}|pwd|auth)\s+\S+|"
    r"key[\"']?\s*[:=]\s*[\"']|"
    r"-{1,2}(?=\w)[\w.-]{0,48}"
    rf"(?:{_CREDENTIAL}|pwd|auth|key|username|user|host)"
    r"(?:[_.-][\w.-]{1,64})?(?:\s|=)|"
    r"-[pu]\s+\S+|(?:ssh|scp|sftp)(?:\.exe)?\s+(?:-\S+|[\w-]+\.[\w.-]+)",
)
_USERINFO = re.compile(
    r"://[^\s/]*@|\b[^\s:@/]{1,128}:[^\s@/]{1,256}@[a-z0-9.-]+|"
    r"\b[\w.-]{1,64}@[\w.-]+(?::\d+)?\b",
    re.IGNORECASE,
)
_PRIVATE_FILE = re.compile(
    r"(?:^|[/\\])(?:servers\.toml|projects\.toml|\.env(?:\..*)?|"
    r"\.netrc|_netrc|\.git-credentials|\.npmrc|\.pypirc|"
    r"credentials?(?:\..*)?|secrets?(?:\..*)?|id_(?:rsa|dsa|ecdsa|ed25519)|"
    r"(?:ssh[_-]?config|known_hosts|authorized_keys|kubeconfig)|"
    r"[^/\\]*\.(?:pem|pfx|p12|key|ppk)|call-log\.jsonl)$|"
    r"(?:^|[/\\])\.(?:ssh|aws|kube|codex)[/\\]",
    re.IGNORECASE,
)
_PATH_FIELDS = {
    "path",
    "paths",
    "snapshot_path",
    "left",
    "right",
    "config_path",
    "dataset_manifest",
    "artifact_paths",
    "verify_paths",
    "local_path",
    "remote_path",
    "file",
    "filename",
}


def _private_path(data):
    if not isinstance(data, dict):
        return False
    for key, value in data.items():
        if key not in _PATH_FIELDS:
            continue
        for name in value if isinstance(value, (tuple, list)) else (value,):
            if isinstance(name, str) and _PRIVATE_FILE.search(name):
                return True
    return False


def _clean(value):
    if isinstance(value, dict):
        if _private_path(value):
            return _MASK
        # search_config returns {key: "train.lr", value: ...}. Check the
        # field name before retaining either the label or the associated value.
        for label in ("key", "field", "name"):
            if label == "name" and value.keys().isdisjoint(
                ("value", "before", "after")
            ):
                continue
            name = value.get(label)
            if isinstance(name, str) and (
                _SECRET.search(name) or name.lower().split(".")[-1] in _CONNECTION
            ):
                return _MASK
        safe = {}
        for key, item in value.items():
            key = str(key)
            field_name = key == "key" and "value" in value
            sensitive = key.lower() in _CONNECTION or (
                _SECRET.search(key) and not field_name
            )
            safe[_clean(key)] = _MASK if sensitive else _clean(item)
        return safe
    if isinstance(value, (list, tuple)):
        items = []
        hide_next = False
        for part in value:
            items.append(_MASK if hide_next else _clean(part))
            hide_next = False
            if isinstance(part, str) and part.startswith("-") and "=" not in part:
                flag = part.lstrip("-").lower()
                hide_next = (
                    flag in _CONNECTION
                    or flag in ("p", "u")
                    or bool(_SECRET.search(flag))
                )
            elif isinstance(part, str) and part.lower() in ("bearer", "basic"):
                hide_next = True
        return items
    if value is None or isinstance(value, (int, float, bool)):
        return value
    text = str(value)
    if ("@" in text and _USERINFO.search(text)) or _TEXT.search(text.lower()):
        return _MASK
    return text
