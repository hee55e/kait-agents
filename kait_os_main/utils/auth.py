import hashlib
import base64
import secrets
import string

def generate_pkce(length: int = 64) -> tuple[str, str]:
    """
    PKCE(Proof Key for Code Exchange)를 위한 Verifier와 Challenge 생성
    
    Returns:
        (code_verifier, code_challenge)
    """
    # 1. code_verifier 생성 (URL-safe characters)
    chars = string.ascii_letters + string.digits + "-._~"
    verifier = "".join(secrets.choice(chars) for _ in range(length))
    
    # 2. code_challenge 생성 (SHA256 hashing -> Base64URL encoding)
    sha256_hash = hashlib.sha256(verifier.encode("utf-8")).digest()
    challenge = base64.urlsafe_b64encode(sha256_hash).decode("utf-8").replace("=", "")
    
    return verifier, challenge
