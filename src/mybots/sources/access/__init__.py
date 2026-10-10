"""Generic source access, authentication policies, and cookie pool management."""

from mybots.sources.access.material import CookieMaterialProvider, compute_profile_id
from mybots.sources.access.models import (
    AuthProfileHealth,
    AuthProfileRef,
    ProfileHealthState,
    SourceAccessFailure,
    SourceAccessFailureKind,
    SourceAuthPolicy,
)
from mybots.sources.access.parser import validate_netscape_cookie_file
from mybots.sources.access.planner import AuthAttemptPlanner
from mybots.sources.access.pool import CookieProfileRegistry, DiscoveredProfile
from mybots.sources.access.repository import AuthProfileRepository
from mybots.sources.access.service import SourceAccessService

__all__ = [
    "AuthAttemptPlanner",
    "AuthProfileHealth",
    "AuthProfileRef",
    "AuthProfileRepository",
    "CookieMaterialProvider",
    "CookieProfileRegistry",
    "DiscoveredProfile",
    "ProfileHealthState",
    "SourceAccessFailure",
    "SourceAccessFailureKind",
    "SourceAccessService",
    "SourceAuthPolicy",
    "compute_profile_id",
    "validate_netscape_cookie_file",
]
