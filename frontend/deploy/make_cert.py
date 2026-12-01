"""Create a self-signed TLS certificate for local evaluation (127.0.0.1 and localhost) if none exists.
Runs on demand in the backend image (which has `cryptography`). The key never leaves the named volume."""
import datetime
import ipaddress
import os
import sys
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

target = sys.argv[1] if len(sys.argv) > 1 else "/tls"
cert_path, key_path = os.path.join(target, "cert.pem"), os.path.join(target, "key.pem")
if os.path.exists(cert_path) and os.path.exists(key_path) and "--force" not in sys.argv:
    print("tls: certificate already present")
    sys.exit(0)
key = ec.generate_private_key(ec.SECP256R1())
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "warden-local-evaluation")])
now = datetime.datetime.now(datetime.UTC)
cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=90))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256()))
old = os.umask(0o077)
try:
    with open(key_path, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
finally:
    os.umask(old)
with open(cert_path, "wb") as f:
    f.write(cert.public_bytes(serialization.Encoding.PEM))
print("tls: self-signed certificate created (90 days, 127.0.0.1 and localhost)")
