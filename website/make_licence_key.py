"""Make the licence signing key pair, once, before the first deploy.

    python website/make_licence_key.py

Prints the private key (goes into SSM as a SecureString; never commit it, never put it in the app) and
the public key (goes into the desktop app, which checks keys offline with it). Losing the private key
means new keys can't be made; keys already sold keep working. Store a copy somewhere safe offline.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from kinshelf_web.licence import new_private_key, public_key_hex  # noqa: E402

if __name__ == "__main__":
    private = new_private_key()
    print("Private key (secret):", private)
    print("Public key (for the app):", public_key_hex(private))
    print("\nStore the private key in AWS:\n"
          f"  aws ssm put-parameter --type SecureString --name /handdowndrive/licence-signing-key --value {private}")
