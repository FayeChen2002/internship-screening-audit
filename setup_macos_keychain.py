#!/usr/bin/env python3
"""Prompt privately for the full API key and save one macOS Keychain item."""

import getpass
import hmac
import re
import subprocess
import sys
import warnings


SECURITY = "/usr/bin/security"
SERVICE = "codex-internship-openai"


def save_key(account, key):
    if not re.fullmatch(r"[A-Za-z0-9_.@-]+", account):
        raise ValueError("The local account name cannot be used by this setup helper.")
    if not re.fullmatch(r"sk-[A-Za-z0-9_-]{21,500}", key):
        raise ValueError("Please paste the full secret key from OpenAI API Keys.")
    # Pass the whole command over stdin so the secret is absent from argv.
    # Using a bare -w would invoke macOS's length-limited password prompt.
    command = f"add-generic-password -U -a {account} -s {SERVICE} -w {key}\n"
    subprocess.run([SECURITY, "-i"], input=command, text=True, capture_output=True,
                   timeout=60, check=False)
    saved = subprocess.run(
        [SECURITY, "find-generic-password", "-a", account, "-s", SERVICE, "-w"],
        capture_output=True, text=True, timeout=60, check=False,
    )
    if saved.returncode or not hmac.compare_digest(key, saved.stdout.rstrip("\r\n")):
        raise ValueError("Could not verify that Keychain contains the full key.")


def main():
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass("Paste the full OpenAI API key, then press Return: ").strip()
        account = subprocess.check_output(["/usr/bin/id", "-un"], text=True).strip()
        save_key(account, key)
    except getpass.GetPassWarning:
        sys.exit("Run this command in an interactive Terminal so input can be hidden.")
    except (OSError, subprocess.SubprocessError, EOFError, ValueError):
        sys.exit("Could not save and verify the full key. Check that you pasted the entire secret and your login Keychain is unlocked.")
    print("The full API key was saved and verified locally.")


if __name__ == "__main__":
    main()
