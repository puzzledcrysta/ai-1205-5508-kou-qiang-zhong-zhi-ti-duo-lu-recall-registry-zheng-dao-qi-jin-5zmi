"""M1: Dental implant lexical recall channel with diameter/brand alias canonicalization."""

from .contracts import FixtureAliasGroup, ImplantSkuSpec, LexicalRecallHit
from .service import FixtureLexChannelService

__all__ = [
    "ImplantSkuSpec",
    "FixtureAliasGroup",
    "LexicalRecallHit",
    "FixtureLexChannelService",
]
