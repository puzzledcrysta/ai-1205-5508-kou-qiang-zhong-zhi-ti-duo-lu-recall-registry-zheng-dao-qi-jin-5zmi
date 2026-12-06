"""M2: Mechanical taper, geometry RBF kernel, and bone-density compatibility recall channel."""

from .contracts import TaperQuerySpec, TaperSpecHit
from .service import TaperSpecChannelService

__all__ = [
    "TaperQuerySpec",
    "TaperSpecHit",
    "TaperSpecChannelService",
]
