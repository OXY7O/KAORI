"""Dependency-free maximum for the approved one-use read-only attempt.

The signed measurement freshness remains independent and is not extended.
The deployment host imports this without loading Flask or the application.
"""

MAX_READ_ONLY_ATTEMPT_SECONDS = 90
