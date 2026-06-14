"""Tiny plugin registry: name -> implementation class, per interface (§18.2).

Implementations self-register with @register("name", Interface); the composition
root resolves the configured name to a class. Adding a variant is additive.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Callable, TypeVar

_REGISTRY: dict[type, dict[str, type]] = defaultdict(dict)

T = TypeVar("T")


def register(name: str, interface: type) -> Callable[[type], type]:
    def deco(cls: type) -> type:
        _REGISTRY[interface][name] = cls
        return cls

    return deco


def get(interface: type, name: str) -> type:
    try:
        return _REGISTRY[interface][name]
    except KeyError as exc:
        have = list(_REGISTRY[interface])
        raise KeyError(
            f"No implementation '{name}' registered for {interface.__name__}; have {have}"
        ) from exc


def available(interface: type) -> list[str]:
    return list(_REGISTRY[interface])
