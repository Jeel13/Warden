"""Create a .env for local evaluation from .env.example: every CHANGE_ME value is replaced with a fresh random
secret, and a fresh Ed25519 identity key pair is generated. Never overwrites an existing file. Prints no values.
Usage (Docker only, through demo/setup-env.sh): python generate_env.py <example> <target>"""
import base64
import os
import secrets
import sys
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def main() -> int:
    example, target = sys.argv[1], sys.argv[2]
    if os.path.exists(target):
        print(f"refusing: {target} already exists (nothing changed)")
        return 1
    key = Ed25519PrivateKey.generate()
    signing = base64.b64encode(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                 serialization.NoEncryption())).decode()
    verify = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                            serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
    special = {"MERCHANTHUB_IDENTITY_SIGNING_KEY": signing, "MERCHANTHUB_IDENTITY_VERIFY_KEY": verify}
    lines, filled = [], []
    for line in open(example):
        stripped = line.strip()
        if "=" in stripped and not stripped.startswith("#"):
            name, value = stripped.split("=", 1)
            if "CHANGE_ME" in value:
                if name in special:
                    value = special[name]
                elif name.startswith("MERCHANTHUB_DEMO_CUSTOMER_"):
                    value = secrets.token_urlsafe(12)  # 16 characters: typed by hand on the consent page
                else:
                    value = secrets.token_urlsafe(32)  # 43 characters (production minimum is 32)
                filled.append(name)
                line = f"{name}={value}\n"
        lines.append(line)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.writelines(lines)
    print(f"created {os.path.basename(target)} (mode 600) with fresh values for: {', '.join(filled)}")
    print("Find your sign-in details with:  grep -E '^(ADMIN_USERNAME|ADMIN_PASSWORD|MERCHANTHUB_DEMO_CUSTOMER_001_PASSWORD)=' .env")
    return 0


if __name__ == "__main__":
    sys.exit(main())
