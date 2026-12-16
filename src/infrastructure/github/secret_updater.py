"""GitHub Actions Repository Secrets updater (libsodium sealed box) and `.env` helper."""

from __future__ import annotations

import base64
from pathlib import Path

import requests
from nacl import encoding, public


def encrypt_github_secret(public_key_b64: str, secret_value: str) -> str:
    """Encrypt a secret value using a repository's NaCl public key."""
    pub_key = public.PublicKey(public_key_b64.encode("utf-8"), encoding.Base64Encoder())
    sealed_box = public.SealedBox(pub_key)
    encrypted = sealed_box.encrypt(secret_value.encode("utf-8"))
    return base64.b64encode(encrypted).decode("utf-8")


def update_github_repo_secret(
    *,
    repository: str,
    gh_token: str,
    secret_name: str,
    secret_value: str,
) -> None:
    """Update a GitHub Actions repository secret via REST API without logging the value."""
    if "/" not in repository:
        raise ValueError(f"GITHUB_REPOSITORY must be 'owner/repo', got '{repository}'.")
    owner, repo = repository.split("/", 1)
    base_api = f"https://api.github.com/repos/{owner}/{repo}/actions/secrets"
    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    key_resp = requests.get(f"{base_api}/public-key", headers=headers, timeout=30)
    key_resp.raise_for_status()
    key_data = key_resp.json()

    encrypted_value = encrypt_github_secret(key_data["key"], secret_value)
    put_resp = requests.put(
        f"{base_api}/{secret_name}",
        headers=headers,
        json={
            "encrypted_value": encrypted_value,
            "key_id": key_data["key_id"],
        },
        timeout=30,
    )
    put_resp.raise_for_status()


def update_local_dotenv(dotenv_path: Path, key: str, new_value: str) -> None:
    """Replace or append `KEY=value` in local `.env` cleanly."""
    lines = (
        dotenv_path.read_text(encoding="utf-8").splitlines()
        if dotenv_path.exists()
        else []
    )
    replaced = False
    out_lines: list[str] = []
    for line in lines:
        if line.startswith(f"{key}="):
            out_lines.append(f"{key}={new_value}")
            replaced = True
        else:
            out_lines.append(line)
    if not replaced:
        out_lines.append(f"{key}={new_value}")
    dotenv_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
