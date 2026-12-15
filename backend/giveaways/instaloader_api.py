"""
Python Instagram client powered by `instaloader` for post metadata and comments.

Replaces external paid APIs (Social Fetch, HikerAPI, Bright Data) with direct
Python requests via `instaloader`. Public posts can be previewed anonymously
when Instagram permits it; reading comments requires an Instagram `sessionid`
cookie configured from the admin dashboard (or `INSTAGRAM_SESSION_ID`).
"""

import logging
from datetime import timezone as dt_timezone
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import unquote

import instaloader
from instaloader import exceptions as il_exc

from .provider_common import (
    COMMENTS_PER_REQUEST,
    POST_URL_RE,
    DataProviderError,
    normalize_post_url,
    not_found_error,
)

logger = logging.getLogger(__name__)

PAGE_SIZE = COMMENTS_PER_REQUEST
REQUEST_TIMEOUT_SECONDS = 30.0


def _clean_session_id(raw: str) -> str:
    value = (raw or '').strip()
    if value.lower().startswith('sessionid='):
        value = value.split('=', 1)[1].strip()
    return value.strip('\'"')


def _extract_user_id(session_id: str) -> str:
    decoded = unquote(session_id)
    head = decoded.split(':', 1)[0].strip()
    return head if head.isdigit() else ''


def _build_loader(session_id: str = '') -> instaloader.Instaloader:
    loader = instaloader.Instaloader(
        download_pictures=False,
        download_videos=False,
        download_video_thumbnails=False,
        download_geotags=False,
        download_comments=False,
        save_metadata=False,
        compress_json=False,
        quiet=True,
        max_connection_attempts=2,
        request_timeout=REQUEST_TIMEOUT_SECONDS,
    )
    cleaned = _clean_session_id(session_id)
    if cleaned:
        cookies = loader.context._session.cookies
        # Overwrite Instaloader's default empty ('') domain cookies rather than
        # adding a second .instagram.com cookie alongside the empty one.
        cookies.set('sessionid', cleaned)
        user_id = _extract_user_id(cleaned)
        if user_id:
            cookies.set('ds_user_id', user_id)
        loader.context.username = user_id or 'instagram_session'
    return loader


def _extract_shortcode(post_url_or_code: str) -> str:
    raw = (post_url_or_code or '').strip()
    match = POST_URL_RE.search(raw)
    if match:
        return match.group(1)
    if raw and '/' not in raw and ' ' not in raw:
        return raw
    raise DataProviderError(
        'That does not look like an Instagram post or reel link. '
        'Use a link like https://www.instagram.com/p/XXXXXXXXXXX/',
        kind='invalid_url',
    )


def _map_exception(exc: il_exc.InstaloaderException) -> DataProviderError:
    msg = str(exc) or exc.__class__.__name__
    lower = msg.lower()

    if isinstance(exc, il_exc.PrivateProfileNotFollowedException):
        return DataProviderError('This account is private, so its comments cannot be read.', kind='private')
    if isinstance(exc, (il_exc.QueryReturnedNotFoundException, il_exc.ProfileNotExistsException)):
        return not_found_error()
    if isinstance(exc, il_exc.TooManyRequestsException) or '429' in lower or 'wait a few minutes' in lower:
        return DataProviderError('Instagram is rate limiting requests right now. Try again in a moment.', kind='rate_limit')
    if isinstance(
        exc,
        (
            il_exc.LoginRequiredException,
            il_exc.BadCredentialsException,
            il_exc.LoginException,
            il_exc.TwoFactorAuthRequiredException,
        ),
    ):
        return DataProviderError(f'Instagram session login is required or expired. {msg}'.strip(), kind='auth')
    if isinstance(exc, il_exc.QueryReturnedForbiddenException):
        return DataProviderError(f'Instagram rejected the session (403 Forbidden). {msg}'.strip(), kind='auth')
    if isinstance(exc, il_exc.BadResponseException):
        if '404' in lower or 'not found' in lower:
            return not_found_error()
        return DataProviderError(f'Could not read Instagram post data: {msg}'.strip(), kind='upstream')
    if '401' in lower or 'login' in lower or 'checkpoint' in lower or 'challenge' in lower:
        return DataProviderError(f'Instagram session is invalid or needs verification. {msg}'.strip(), kind='auth')
    if '404' in lower or 'not found' in lower:
        return not_found_error()
    return DataProviderError(f'Instagram fetch error: {msg}'.strip(), kind='upstream')


def check_access_key(access_key: str) -> Dict[str, Any]:
    """Validate an Instagram `sessionid` cookie via Instaloader's `test_login()`."""
    session_id = _clean_session_id(access_key)
    if not session_id:
        raise DataProviderError('Enter an Instagram session ID first.', kind='not_configured')
    if not _extract_user_id(session_id):
        raise DataProviderError(
            'That does not look like a valid Instagram sessionid cookie.',
            kind='auth',
        )

    loader = _build_loader(session_id)
    try:
        username = loader.test_login()
    except il_exc.InstaloaderException as exc:
        raise _map_exception(exc) from exc
    except Exception as exc:
        raise DataProviderError(f'Could not verify Instagram session: {exc}', kind='upstream') from exc

    if not username:
        raise DataProviderError(
            'Instagram did not accept that sessionid cookie. Copy a fresh sessionid from an active Instagram login.',
            kind='auth',
        )
    return {'remaining': None, 'unit': 'session', 'detail': f'Logged in as @{username}'}


def _iso_utc(dt) -> str:
    if not dt:
        return ''
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=dt_timezone.utc)
    return dt.isoformat()


def _node_user(post: Any) -> Dict[str, Any]:
    node = getattr(post, '_node', None) or {}
    user = node.get('user')
    if isinstance(user, dict) and user:
        return user
    owner = node.get('owner')
    return owner if isinstance(owner, dict) else {}


def get_post(url: str, access_key: str = '') -> Dict[str, Any]:
    """Fetch public post or reel metadata using `instaloader`."""
    canonical = normalize_post_url(url)
    shortcode = _extract_shortcode(canonical)
    loader = _build_loader(access_key)

    try:
        post = instaloader.Post.from_shortcode(loader.context, shortcode)
    except il_exc.InstaloaderException as exc:
        raise _map_exception(exc) from exc
    except Exception as exc:
        raise DataProviderError(f'Could not fetch Instagram post: {exc}', kind='upstream') from exc

    node = getattr(post, '_node', None) or {}
    user = _node_user(post)

    if user.get('is_private'):
        raise DataProviderError('This account is private, so its comments cannot be read.', kind='private')

    owner_username = (user.get('username') or getattr(post, 'owner_username', '') or '').strip()
    owner_name = (user.get('full_name') or '').strip()
    owner_avatar_url = (
        user.get('profile_pic_url')
        or user.get('profile_pic_url_hd')
        or ''
    )

    is_video = bool(getattr(post, 'is_video', False))
    product_type = str(node.get('product_type') or '').lower()
    kind = 'clips' if (is_video or product_type == 'clips') else 'feed'
    comments_disabled = bool(
        node.get('comments_disabled') or node.get('commenting_disabled_for_viewer')
    )

    return {
        'media_id': str(getattr(post, 'mediaid', '') or node.get('id') or node.get('pk') or ''),
        'comments_ref': shortcode,
        'code': getattr(post, 'shortcode', '') or shortcode,
        'url': canonical,
        'media_type': 'video' if is_video else 'image',
        'caption': (getattr(post, 'caption', None) or '')[:500],
        'thumbnail_url': getattr(post, 'url', None) or node.get('display_url') or '',
        'owner_username': owner_username,
        'owner_name': owner_name,
        'is_verified': bool(user.get('is_verified', False)),
        'published_at': _iso_utc(getattr(post, 'date_utc', None)),
        'kind': kind,
        'owner_avatar_url': owner_avatar_url,
        'comment_count': int(getattr(post, 'comments', 0) or 0),
        'like_count': int(getattr(post, 'likes', 0) or 0),
        'comments_disabled': comments_disabled,
    }


def get_user_profile(username: str, access_key: str = '') -> Dict[str, str]:
    """Fetch an Instagram user's public profile details (username, full_name, avatar_url)."""
    clean = (username or '').strip().lstrip('@')
    if not clean or any(ch.isspace() for ch in clean) or '/' in clean:
        raise DataProviderError('Invalid Instagram username.', kind='invalid_url')

    loader = _build_loader(access_key)
    try:
        profile = instaloader.Profile.from_username(loader.context, clean)
    except il_exc.InstaloaderException as exc:
        raise _map_exception(exc) from exc
    except Exception as exc:
        raise DataProviderError(f'Could not fetch Instagram user @{clean}: {exc}', kind='upstream') from exc

    return {
        'username': (getattr(profile, 'username', '') or clean).strip(),
        'full_name': (getattr(profile, 'full_name', '') or '').strip(),
        'avatar_url': (getattr(profile, 'profile_pic_url', '') or '').strip(),
    }


def _comment_author_fields(comment: Any) -> tuple[str, str]:
    node = getattr(comment, '_node', None) or {}
    iphone = node.get('iphone_struct') or {}
    user = iphone.get('user') if isinstance(iphone, dict) else None
    if not isinstance(user, dict):
        owner = node.get('owner')
        user = owner if isinstance(owner, dict) else {}

    username = (user.get('username') or '').strip()
    avatar_url = user.get('profile_pic_url') or ''

    if not username:
        owner_obj = getattr(comment, 'owner', None)
        if owner_obj is not None:
            username = (getattr(owner_obj, 'username', '') or '').strip()
            if not avatar_url:
                owner_node = getattr(owner_obj, '_node', None) or {}
                avatar_url = owner_node.get('profile_pic_url') or ''

    return username, avatar_url


def iter_comment_pages(
    comments_ref: str,
    max_comments: int,
    access_key: str = '',
) -> Iterator[List[Dict[str, Any]]]:
    """
    Yield lists of normalized top-level comments via `instaloader` until
    exhausted or `max_comments` have been yielded.
    """
    session_id = _clean_session_id(access_key)
    if not session_id:
        raise DataProviderError(
            'Instagram session ID is not set. Add an Instagram sessionid in the admin dashboard.',
            kind='not_configured',
        )

    shortcode = _extract_shortcode(comments_ref)
    loader = _build_loader(session_id)

    try:
        post = instaloader.Post.from_shortcode(loader.context, shortcode)
        comments_iter = post.get_comments()
    except il_exc.InstaloaderException as exc:
        raise _map_exception(exc) from exc
    except Exception as exc:
        raise DataProviderError(f'Could not fetch Instagram comments: {exc}', kind='upstream') from exc

    seen = set()
    yielded = 0
    batch: List[Dict[str, Any]] = []

    try:
        for comment in comments_iter:
            if yielded >= max_comments:
                break
            username, avatar_url = _comment_author_fields(comment)
            comment_id = str(getattr(comment, 'id', '') or '')
            if not username or (comment_id and comment_id in seen):
                continue
            if comment_id:
                seen.add(comment_id)

            batch.append({
                'pk': comment_id,
                'username': username,
                'avatar_url': avatar_url,
                'text': getattr(comment, 'text', '') or '',
                'created_at': _iso_utc(getattr(comment, 'created_at_utc', None)),
            })
            yielded += 1

            if len(batch) >= PAGE_SIZE:
                yield batch
                batch = []
    except il_exc.InstaloaderException as exc:
        if batch:
            yield batch
        raise _map_exception(exc) from exc
    except Exception as exc:
        if batch:
            yield batch
        raise DataProviderError(f'Could not read Instagram comments: {exc}', kind='upstream') from exc

    if batch:
        yield batch
