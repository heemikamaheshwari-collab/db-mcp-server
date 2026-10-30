"""Who is making a request. Built by the doors from a verified login (Phase 4)."""

from dataclasses import dataclass

from backend.core.policy import Role


@dataclass(frozen=True)
class User:
    username: str
    role: Role

    def __str__(self) -> str:
        return f"{self.username} ({self.role.name})"
