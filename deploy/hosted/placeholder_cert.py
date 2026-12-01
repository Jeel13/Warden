"""A temporary certificate at the path Let's Encrypt will use, so nginx can start and answer the HTTP-01 challenge.

  python placeholder_cert.py <letsencrypt-dir> <domain> [--rehearsal-ca]

Writes live/<domain>/{fullchain,privkey}.pem and a `.warden-placeholder` marker only if no certificate exists there.
`hosted.sh cert-init` removes the placeholder right before certbot issues the real certificate.
With --rehearsal-ca (local rehearsal only) the leaf is signed by a fresh local CA whose certificate is written to
<letsencrypt-dir>/rehearsal-ca.pem, so the rehearsal can verify TLS exactly as a browser would (the CA key is
discarded). Runs in the backend image (pinned `cryptography`), with no network."""
import datetime
import os
import sys
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    root, domain = sys.argv[1], sys.argv[2].lower()
    rehearsal = "--rehearsal-ca" in sys.argv
    if not domain or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789.-" for c in domain) or "." not in domain:
        print("refusing: not a domain name")
        return 2
    live = os.path.join(root, "live", domain)
    if os.path.exists(os.path.join(live, "fullchain.pem")):
        print(f"certificate for {domain} already present (unchanged)")
        return 0
    os.makedirs(live, mode=0o755, exist_ok=True)
    now = datetime.datetime.now(datetime.UTC)
    key = ec.generate_private_key(ec.SECP256R1())
    builder = (x509.CertificateBuilder().subject_name(name(domain)).public_key(key.public_key())
               .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
               .not_valid_after(now + datetime.timedelta(days=30 if not rehearsal else 90))
               .add_extension(x509.SubjectAlternativeName([x509.DNSName(domain)]), critical=False)
               .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
               .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False))
    chain = []
    if rehearsal:
        ca_key = ec.generate_private_key(ec.SECP256R1())
        ca_name = name("Warden local rehearsal CA (not trusted anywhere)")
        ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
              .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
              .not_valid_after(now + datetime.timedelta(days=90))
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True, content_commitment=False,
                                           key_encipherment=False, data_encipherment=False, key_agreement=False,
                                           encipher_only=False, decipher_only=False), critical=True)
              .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
              .sign(ca_key, hashes.SHA256()))
        leaf = (builder.issuer_name(ca_name)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
                .sign(ca_key, hashes.SHA256()))
        chain = [ca]
        with open(os.path.join(root, "rehearsal-ca.pem"), "wb") as f:
            f.write(ca.public_bytes(serialization.Encoding.PEM))
    else:
        leaf = builder.issuer_name(name(domain)).sign(key, hashes.SHA256())
    old = os.umask(0o077)
    try:
        with open(os.path.join(live, "privkey.pem"), "wb") as f:
            f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    finally:
        os.umask(old)
    with open(os.path.join(live, "fullchain.pem"), "wb") as f:
        f.write(leaf.public_bytes(serialization.Encoding.PEM) + b"".join(c.public_bytes(serialization.Encoding.PEM) for c in chain))
    open(os.path.join(live, ".warden-placeholder"), "w").close()
    print(f"placeholder certificate for {domain} created" + (" (signed by the local rehearsal CA)" if rehearsal else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
