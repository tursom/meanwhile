"""Independent v8-draft verification boundary. Never import a source frontend here."""

from .errors import Diagnostic, VerifierError
from .verifier import verify

__all__ = ['verify', 'VerifierError', 'Diagnostic']
