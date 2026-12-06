"""Bounded route-registration seam for the Workbench app factory."""

from __future__ import annotations

from typing import Any, Callable

from app_factory import AppDependencyContainer


class RouteRegistry:
    """Register route groups against one app and one dependency container."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._groups: list[str] = []

    def register(
        self,
        group: str,
        deps: AppDependencyContainer,
        factory: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        if not group.strip():
            raise ValueError("route group is required")
        if not isinstance(deps, AppDependencyContainer):
            raise TypeError("route registration requires AppDependencyContainer")
        router = factory(*args, **kwargs)
        self._app.include_router(router)
        self._groups.append(group)
        return router

    @property
    def groups(self) -> tuple[str, ...]:
        return tuple(self._groups)


__all__ = ["RouteRegistry"]
