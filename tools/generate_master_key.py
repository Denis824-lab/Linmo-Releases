"""Генератор мастер-ключей для Lingo.

Запуск:
    python tools/generate_master_key.py --note "Друг Вася"
    python tools/generate_master_key.py --count 5
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import secrets
import string


def generate_master_key(secret: str, note: str = "") -> str:
    """Сгенерировать один мастер-ключ."""
    payload = secrets.token_hex(8).upper()
    formatted = "-".join(payload[i:i+4] for i in range(0, 16, 4))
    code = f"LINGO-{formatted}"

    mac = hmac.new(secret.encode(), code.encode(), hashlib.sha256).hexdigest()
    short_mac = mac[:16].upper()
    mac_parts = "-".join(short_mac[i:i+4] for i in range(0, 16, 4))

    return f"LINGO-{formatted}"


def main():
    parser = argparse.ArgumentParser(description="Generate Lingo master keys")
    parser.add_argument("--secret", help="Master secret (or MASTER_SECRET env var)")
    parser.add_argument("--note", default="", help="Note for this key")
    parser.add_argument("--count", type=int, default=1, help="Number of keys to generate")
    args = parser.parse_args()

    secret = args.secret or os.environ.get("MASTER_SECRET", "")
    if not secret:
        print("Error: Set MASTER_SECRET env var or use --secret")
        return

    for i in range(args.count):
        key = generate_master_key(secret, args.note)
        print(key)


if __name__ == "__main__":
    main()
