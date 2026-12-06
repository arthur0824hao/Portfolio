"""Small dependency container used by the Workbench app factory seam."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class AppDependencyContainer:
    """Explicit runtime dependencies shared by route registration groups."""

    values: Mapping[str, Any]

    def require(self, name: str) -> Any:
        if name not in self.values:
            raise KeyError(f"missing app dependency: {name}")
        return self.values[name]


__all__ = ["AppDependencyContainer"]
