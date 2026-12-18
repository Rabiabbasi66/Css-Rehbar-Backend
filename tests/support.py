from firebase_admin import auth as firebase_auth


def make_claims(
    uid: str = "user-1",
    email: str = "student@example.com",
    name: str = "Test Student",
    email_verified: bool = True,
    provider: str = "password",
    **extra,
) -> dict:
    claims = {
        "uid": uid,
        "email": email,
        "name": name,
        "email_verified": email_verified,
        "firebase": {"sign_in_provider": provider},
    }
    claims.update(extra)
    return claims


class TokenVerifier:
    def __init__(self) -> None:
        self._results: dict[str, object] = {}
        self.calls: list[str] = []

    def allow(self, token: str, claims: dict) -> None:
        self._results[token] = claims

    def fail(self, token: str, exc: Exception) -> None:
        self._results[token] = exc

    def __call__(self, token: str) -> dict:
        self.calls.append(token)
        if token not in self._results:
            raise firebase_auth.InvalidIdTokenError("Unknown test token")
        result = self._results[token]
        if isinstance(result, Exception):
            raise result
        return result
