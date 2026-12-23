"""Revision backends for modified generated assets (P4 / SVN / Git)."""

from .adapter import RevisionClientAdapter
from .detect import describe_backends, detect_file_backends, resolve_scan_backend
from .git_backend import GitRevisionBackend
from .models import TrackedAsset, VcsConflictError, VcsKind, VcsUnavailableError
from .p4_backend import P4RevisionBackend
from .svn_backend import SvnRevisionBackend

__all__ = [
    "GitRevisionBackend",
    "P4RevisionBackend",
    "RevisionClientAdapter",
    "SvnRevisionBackend",
    "TrackedAsset",
    "VcsConflictError",
    "VcsKind",
    "VcsUnavailableError",
    "describe_backends",
    "detect_file_backends",
    "resolve_scan_backend",
]
