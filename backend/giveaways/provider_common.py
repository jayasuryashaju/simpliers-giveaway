"""
Pieces shared by the Instagram data provider.

A provider module exposes the same small interface, so the rest of the app
never needs to know how Instagram is fetched:

    check_access_key(access_key)               -> {'remaining', 'unit', 'detail'}
    get_post(url, access_key)                  -> normalized post dict
    get_user_profile(username, access_key)     -> {'username', 'full_name', 'avatar_url'}
    iter_comment_pages(ref, max_comments, key) -> yields lists of normalized comments
"""

import re
from typing import Optional

DEFAULT_MAX_COMMENTS = 100
HARD_MAX_COMMENTS = 20000
COMMENTS_PER_REQUEST = 15

# https://www.instagram.com/p/<code>/, /reel/<code>/, /reels/<code>/, /tv/<code>/
POST_URL_RE = re.compile(r'instagram\.com/(?:[\w.]+/)?(?:p|reel|reels|tv)/([A-Za-z0-9_-]+)', re.IGNORECASE)


class DataProviderError(Exception):
    """
    A failure talking to an Instagram data provider. `kind` says what went
    wrong so callers can show a suitable message: not_configured, invalid_url,
    auth, balance, not_found, private, no_comments, rate_limit or upstream.
    """

    def __init__(self, message: str, kind: str = 'upstream', status_code: Optional[int] = None):
        super().__init__(message)
        self.kind = kind
        self.status_code = status_code


def normalize_post_url(url: str) -> str:
    """Canonical `https://www.instagram.com/p/<code>/` for a pasted post/reel link."""
    match = POST_URL_RE.search((url or '').strip())
    if not match:
        raise DataProviderError(
            'That does not look like an Instagram post or reel link. '
            'Use a link like https://www.instagram.com/p/XXXXXXXXXXX/',
            kind='invalid_url',
        )
    return f'https://www.instagram.com/p/{match.group(1)}/'


def not_found_error() -> DataProviderError:
    return DataProviderError('Post not found. It may be private, deleted, or the link is wrong.', kind='not_found')
