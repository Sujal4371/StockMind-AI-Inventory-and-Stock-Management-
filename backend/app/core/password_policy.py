"""Password rules: 10–128 characters, not trivially guessable.

The deny-list is a short, curated list of very common passwords of 10+ characters
(shorter ones are already rejected by the length rule). Phase 10 can swap in a
breached-password check.
"""

from __future__ import annotations

MIN_LENGTH = 10
MAX_LENGTH = 128

_COMMON = frozenset(
    {
        "1234567890",
        "0123456789",
        "0987654321",
        "9876543210",
        "1111111111",
        "0000000000",
        "1234512345",
        "1q2w3e4r5t",
        "1q2w3e4r5t6y",
        "1qaz2wsx3edc",
        "zaq12wsxcde",
        "qwertyuiop",
        "qwertyuiop123",
        "qwerty12345",
        "qwerty123456",
        "asdfghjkl1",
        "asdfghjkl;",
        "zxcvbnm123",
        "password12",
        "password123",
        "password1234",
        "passwordpassword",
        "password!1",
        "p@ssword123",
        "p@ssw0rd123",
        "passw0rd123",
        "iloveyou12",
        "iloveyou123",
        "welcome123",
        "welcome1234",
        "letmein123",
        "changeme123",
        "administrator",
        "admin12345",
        "admin@1234",
        "admin@12345",
        "abcdefghij",
        "abcd123456",
        "abc1234567",
        "123456789a",
        "a123456789",
        "1234567890a",
        "monkey12345",
        "dragon12345",
        "football123",
        "baseball123",
        "sunshine123",
        "princess123",
        "superman123",
        "trustno1234",
        "india@1234",
        "india12345",
        "stockmind123",
        "stockmindai",
        "textiles123",
        "qwertyqwerty",
        "123qweasdzxc",
        "1qazxsw23edc",
        "computer123",
        "internet123",
    }
)


def password_problem(password: str, email: str | None = None) -> str | None:
    """Return a human-readable reason the password is unacceptable, or None."""
    if len(password) < MIN_LENGTH:
        return f"Password must be at least {MIN_LENGTH} characters."
    if len(password) > MAX_LENGTH:
        return f"Password must be at most {MAX_LENGTH} characters."
    lowered = password.lower()
    if lowered in _COMMON:
        return "This password is too common. Choose something less predictable."
    if len(set(password)) <= 2:
        return "Password must not be a repeated character or pattern."
    if email:
        local = email.split("@", 1)[0].lower()
        if len(local) >= 4 and local in lowered:
            return "Password must not contain your email name."
    return None
