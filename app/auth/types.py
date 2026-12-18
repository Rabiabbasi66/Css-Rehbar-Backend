from dataclasses import dataclass


@dataclass(frozen=True)
class TokenIdentity:
    uid: str
    email: str
    name: str
    email_verified: bool
    provider: str
