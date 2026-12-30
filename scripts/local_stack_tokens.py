#!/usr/bin/env python3
"""Sign in to a dfo-apis local stack as an account, for scripts/local-stack-journeys.sh.

    local_stack_tokens.py keys DIR           write a new signing key and its public key set
    local_stack_tokens.py mint DIR SUBJECT   print an account token, valid for ten minutes

`DIR/signing-key.json` is the private JWK the website reads as `DFO_TOKEN_SIGNING_KEY`, and
`DIR/keys.json` the public key set dfo-apis reads as `DFO_TOKEN_KEYS_FILE`. Both sides, and
this script, take `DFO_TOKEN_ISSUER`. Run it in the environment of a dfo-apis checkout, which
holds PyJWT and cryptography.
"""

import json
import os
import secrets
import sys
import time
from pathlib import Path

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm

AUDIENCE = "api.developmentfinance.org"
# The longest life dfo-apis accepts.
LIFETIME_S = 600
KEY_ID = "local-stack-journeys"


def write_keys(directory: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    named = {"kid": KEY_ID, "alg": "ES256", "use": "sig"}
    private = ECAlgorithm.to_jwk(key, as_dict=True)
    public = ECAlgorithm.to_jwk(key.public_key(), as_dict=True)
    (directory / "signing-key.json").write_text(json.dumps(private | named))
    (directory / "keys.json").write_text(json.dumps({"keys": [public | named]}))


def minted(directory: Path, subject: str) -> str:
    """An account token for `subject`, with the claims the website signs."""
    private = json.loads((directory / "signing-key.json").read_text())
    now = int(time.time())
    claims = {
        "iss": os.environ["DFO_TOKEN_ISSUER"],
        "aud": AUDIENCE,
        "sub": subject,
        "tier": "user",
        "scope": "builds components",
        "iat": now,
        "exp": now + LIFETIME_S,
        "jti": secrets.token_urlsafe(16),
    }
    key = jwt.PyJWK(private, algorithm="ES256").key
    return jwt.encode(claims, key, algorithm="ES256", headers={"kid": KEY_ID})


def main() -> int:
    match sys.argv[1:]:
        case ["keys", directory]:
            write_keys(Path(directory))
        case ["mint", directory, subject]:
            print(minted(Path(directory), subject))
        case _:
            print(__doc__, file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
