"""Pluggable recruitment channel adapters for AutoResume (V1: Boss直聘 + Career Portals)."""

from app.channels.base import ChannelAdapter, ChannelRegistry
from app.channels.boss_adapter import BossAdapter
from app.channels.portal_adapter import UniversalPortalAdapter

__all__ = [
    "BossAdapter",
    "ChannelAdapter",
    "ChannelRegistry",
    "UniversalPortalAdapter",
]
