"""Radar Command Center web UI — a pure-ASGI app served by uvicorn (``watchhound ui``).

Only :func:`create_app` is re-exported: the ``app`` name on this package must keep
pointing at the :mod:`watchhound.web.app` submodule (the CLI imports it that way).
"""

from __future__ import annotations

from .app import create_app

__all__ = ["create_app"]
