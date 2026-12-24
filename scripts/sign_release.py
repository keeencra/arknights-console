"""Offline Windows publisher. Never distribute the DPAPI-protected signing key."""

import argparse
import hashlib
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.services.skland import protect


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--initialize", action="store_true")
    parser.add_argument("archive", nargs="?", type=Path)
    args = parser.parse_args()
    keyfile = args.key.absolute()
    if args.initialize and not args.archive:
        key = Ed25519PrivateKey.generate()
        keyfile.parent.mkdir(exist_ok=True, parents=True)
        with keyfile.open("xb") as out:
            out.write(protect(key.private_bytes_raw()))
        print(key.public_key().public_bytes_raw().hex())
        return
    if args.initialize or not args.archive or not keyfile.is_file():
        parser.error("Supply the existing key and the verified ZIP")
    from core import __version__
    from core.services.update_package import PUBLIC_KEY, signed_bytes
    from core.services.updates import _package_name

    archive = args.archive.resolve(strict=True)
    if archive.name != _package_name(__version__):
        raise ValueError("Expected the release ZIP for this source version")
    key = Ed25519PrivateKey.from_private_bytes(protect(keyfile.read_bytes(), decrypt=True))
    if key.public_key().public_bytes_raw().hex() != PUBLIC_KEY:
        raise ValueError("Signing key does not match the client")
    with archive.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if Path(str(archive) + ".sha256").read_text("ascii").strip() != f"{digest}  {archive.name}":
        raise ValueError("Checksum mismatch")
    message = signed_bytes(archive.name, digest)
    signature = key.sign(message)
    key.public_key().verify(signature, message)
    target = Path(str(archive) + ".sig")
    if target.exists():
        if target.read_bytes() != signature:
            raise ValueError("Different signature exists")
    else:
        with target.open("xb") as out:
            out.write(signature)
    print("Signed", archive.name, digest)


if __name__ == "__main__":
    main()
