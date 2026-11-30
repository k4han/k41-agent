"""Built-in tool source.

Walks the configured tool packages and collects the registered descriptors.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
from collections.abc import Iterable

from langchain_core.tools import BaseTool

from agent.modules.tools.decorators import registered_descriptor
from agent.modules.tools.domain import ToolDescriptor

logger = logging.getLogger(__name__)

DEFAULT_BUILTIN_PACKAGES: tuple[str, ...] = (
    "agent.modules.tools.builtin",
)


class BuiltinToolSource:
    """Adapter that produces descriptors from decorator-registered tools."""

    name = "builtin"

    def __init__(self, packages: Iterable[str] = DEFAULT_BUILTIN_PACKAGES) -> None:
        self._packages = tuple(packages)
        self._descriptors: list[ToolDescriptor] | None = None

    def load(self) -> list[ToolDescriptor]:
        if self._descriptors is None:
            self._descriptors = self._discover_descriptors()
        return list(self._descriptors)

    async def aload(self) -> list[ToolDescriptor]:
        """Expose the shared asynchronous source interface."""
        return self.load()

    def reload(self) -> list[ToolDescriptor]:
        self._descriptors = None
        return self.load()

    def _discover_descriptors(self) -> list[ToolDescriptor]:
        """Walk configured packages and collect every BaseTool that was
        marked by ``@register_tool``.

        Module attributes remain discoverable even when imports are cached.
        """
        found: dict[int, ToolDescriptor] = {}
        for pkg_name in self._packages:
            try:
                pkg = importlib.import_module(pkg_name)
            except ImportError:
                logger.warning("Cannot import tool package %s", pkg_name)
                continue
            pkg_path = getattr(pkg, "__path__", None)
            if pkg_path is None:
                continue
            for _, modname, _ in pkgutil.walk_packages(pkg_path, prefix=pkg.__name__ + "."):
                try:
                    module = importlib.import_module(modname)
                except ImportError as exc:
                    logger.warning("Failed to import tool module %s: %s", modname, exc)
                    continue
                for attr_name in dir(module):
                    obj = getattr(module, attr_name, None)
                    if not isinstance(obj, BaseTool):
                        continue
                    if descriptor := registered_descriptor(obj):
                        found.setdefault(id(descriptor), descriptor)
        return list(found.values())


__all__ = ["BuiltinToolSource", "DEFAULT_BUILTIN_PACKAGES"]
