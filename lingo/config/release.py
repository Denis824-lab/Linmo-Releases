"""Release-channel policy kept outside feature implementations."""

from __future__ import annotations


def release_channel() -> str:
    try:
        from lingo.config import secrets as config
    except ImportError:
        from lingo.config import secrets_example as config
    return str(getattr(config, "RELEASE_CHANNEL", "production")).strip().lower()


def is_beta_build() -> bool:
    return release_channel() == "beta"
