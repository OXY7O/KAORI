"""Bounded public CA upload shared by domain storage forms."""

from flask import request


def submitted_storage_ca() -> bytes | None:
    """Read one bounded public CA file; never trust its filename or store it separately."""
    if set(request.files) - {'ca_file'} or len(request.files.getlist('ca_file')) > 1:
        raise ValueError('Invalid storage CA file.')
    upload = request.files.get('ca_file')
    if upload is None:
        return None
    limit = 1024 * 1024
    content = upload.stream.read(limit + 1)
    if not upload.filename and not content:
        return None
    if not upload.filename or not content or len(content) > limit:
        raise ValueError('Invalid storage CA file.')
    return content
