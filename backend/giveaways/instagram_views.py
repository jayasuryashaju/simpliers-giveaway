"""
Public Instagram endpoints backed by the configured data provider.

Flow used by the giveaway page:
  1. GET  /api/instagram/post/?url=   preview of a pasted link (thumbnail, counts)
  2. POST /api/instagram/collect/     create a giveaway and start collecting comments
     GET  /api/instagram/collect/?id= poll collection progress
  3. POST /api/instagram/draw/        draw winners once collection is ready

All URLs are fixed paths (ids go in the body or query) so they can be proxied
by Render's static rewrite rules. These endpoints spend provider credit, so
they are rate limited per visitor.
"""

import hashlib
import logging
from urllib.parse import quote, urlparse

import requests
from requests.adapters import HTTPAdapter
from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from . import collection, providers
from .models import Giveaway, log_instagram_check
from .provider_common import DataProviderError, normalize_post_url
from .serializers import GiveawaySerializer

logger = logging.getLogger(__name__)

POST_CACHE_SECONDS = 10 * 60
RATE_WINDOW_SECONDS = 60 * 60

ERROR_STATUS = {
    'invalid_url': status.HTTP_400_BAD_REQUEST,
    'not_found': status.HTTP_404_NOT_FOUND,
    'private': status.HTTP_404_NOT_FOUND,
    'rate_limit': status.HTTP_429_TOO_MANY_REQUESTS,
    'not_configured': status.HTTP_503_SERVICE_UNAVAILABLE,
    'auth': status.HTTP_503_SERVICE_UNAVAILABLE,
    'balance': status.HTTP_503_SERVICE_UNAVAILABLE,
    'upstream': status.HTTP_502_BAD_GATEWAY,
}


def _provider_error_response(error: DataProviderError) -> Response:
    if error.kind in ('auth', 'balance', 'not_configured', 'upstream'):
        logger.error("Instagram data provider problem (%s): %s", error.kind, error)  # visitors only see a generic message
    return Response(
        {'detail': collection.public_message(error), 'code': error.kind},
        status=ERROR_STATUS.get(error.kind, status.HTTP_502_BAD_GATEWAY),
    )


def _client_ip(request) -> str:
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    return (forwarded.split(',')[0].strip() if forwarded else request.META.get('REMOTE_ADDR')) or 'unknown'


def _rate_limited(request, scope: str, limit: int) -> bool:
    """Count this call against the visitor's hourly allowance; True once it is exceeded."""
    key = f'ig-rate:{scope}:{_client_ip(request)}'
    cache.add(key, 0, RATE_WINDOW_SECONDS)
    try:
        return cache.incr(key) > limit
    except ValueError:  # key expired between add() and incr()
        cache.set(key, 1, RATE_WINDOW_SECONDS)
        return False


def _too_many_requests() -> Response:
    return Response(
        {'detail': 'You have made too many requests. Please try again later.', 'code': 'rate_limit'},
        status=status.HTTP_429_TOO_MANY_REQUESTS,
    )


def is_post_cached(canonical_url: str) -> bool:
    """Return True when the active provider has a cached snapshot for this post."""
    return cache.get(f'ig-post:{providers.active_name()}:{canonical_url}') is not None


def _cached_post(canonical_url: str, refresh: bool = False):
    """Post details, cached briefly so a preview followed by a draw costs one lookup."""
    key = f'ig-post:{providers.active_name()}:{canonical_url}'
    post = None if refresh else cache.get(key)
    if post is None:
        post = providers.get_post(canonical_url)
        cache.set(key, post, POST_CACHE_SECONDS)
    return post


def _bounded_int(value, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


class InstagramPostView(APIView):
    """
    HTTP Method: GET
    URL Route: /api/instagram/post/?url=<instagram post link>
    Description: Preview details of a public post (owner, caption, thumbnail,
                 comment count) so the host can confirm it is the right one.
    Access: Public, rate limited
    """

    def get(self, request) -> Response:
        raw_url = request.query_params.get('url', '')
        try:
            canonical = normalize_post_url(raw_url)
        except DataProviderError as exc:
            log_instagram_check(request, 'post_lookup', post_url=raw_url, status='failed', error_code=exc.kind, error_detail=str(exc))
            return _provider_error_response(exc)

        # ?refresh=1 (the "Reload Post" button) skips the cache and so counts against the limit.
        refresh = request.query_params.get('refresh') == '1'
        was_cached = (not refresh) and is_post_cached(canonical)
        if (refresh or not was_cached) and _rate_limited(
            request, 'preview', settings.INSTAGRAM_PREVIEW_LIMIT_PER_HOUR
        ):
            log_instagram_check(request, 'post_lookup', post_url=canonical, status='failed', error_code='rate_limit', error_detail='Rate limited')
            return _too_many_requests()
        try:
            post = _cached_post(canonical, refresh=refresh)
        except DataProviderError as exc:
            log_instagram_check(request, 'post_lookup', post_url=canonical, status='failed', error_code=exc.kind, error_detail=str(exc))
            return _provider_error_response(exc)

        log_instagram_check(request, 'post_lookup', post_url=canonical, post=post, status='success', from_cache=was_cached)

        max_comments = providers.max_comments()
        return Response({
            'url': post['url'],
            'code': post['code'],
            'media_type': post['media_type'],
            'caption': post['caption'],
            'thumbnail_url': proxied_media_url(post['thumbnail_url']),
            'owner_username': post['owner_username'],
            'owner_avatar_url': proxied_media_url(post['owner_avatar_url']),
            'comment_count': post['comment_count'],
            'like_count': post['like_count'],
            'comments_disabled': post['comments_disabled'],
            'max_comments': max_comments,
            'will_fetch': min(post['comment_count'], max_comments),
        })


ALLOWED_MEDIA_HOST_SUFFIXES = ('.cdninstagram.com', '.fbcdn.net', '.instagram.com')
MAX_PROXY_IMAGE_BYTES = 3 * 1024 * 1024
AVATAR_CACHE_MAX_BYTES = 350 * 1024
AVATAR_CACHE_SECONDS = 30 * 60

_DEFAULT_REQUESTS_GET = requests.get
_HTTP_SESSION = requests.Session()
_HTTP_ADAPTER = HTTPAdapter(pool_connections=32, pool_maxsize=32)
_HTTP_SESSION.mount('https://', _HTTP_ADAPTER)
_HTTP_SESSION.mount('http://', _HTTP_ADAPTER)


def _is_allowed_media_url(raw_url: str) -> bool:
    try:
        parsed = urlparse((raw_url or '').strip())
    except ValueError:
        return False
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
        return False
    host = parsed.hostname.lower()
    return any(host == s.lstrip('.') or host.endswith(s) for s in ALLOWED_MEDIA_HOST_SUFFIXES)


def proxied_media_url(url: str) -> str:
    """
    Wrap Instagram/Facebook CDN image URLs through our same-origin proxy so
    browsers do not block them via `Cross-Origin-Resource-Policy: same-origin`.
    """
    raw = (url or '').strip()
    if not raw or raw.startswith('/'):
        return raw
    try:
        host = (urlparse(raw).hostname or '').lower()
    except ValueError:
        return raw
    if any(host.endswith(suffix) for suffix in ('.cdninstagram.com', '.fbcdn.net')):
        return f'/backend-api/instagram/avatar/?u={quote(raw, safe="")}'
    return raw


class InstagramAvatarProxyView(APIView):
    """
    HTTP Method: GET
    URL Route: /api/instagram/avatar/?u=<https://scontent-...cdninstagram.com/...>
    Description: Same-origin image proxy for Instagram CDN thumbnails/avatars so
                 browsers are not blocked by Instagram's CORP: same-origin header.
    Access: Public (restricted strictly to Instagram/Meta CDN hosts)
    """

    def get(self, request) -> HttpResponse:
        target = request.query_params.get('u', '')
        if not _is_allowed_media_url(target):
            return Response({'detail': 'Invalid media URL.'}, status=status.HTTP_400_BAD_REQUEST)

        cache_key = f'ig-avatar:{hashlib.sha256(target.encode("utf-8")).hexdigest()}'
        cached = cache.get(cache_key)
        if isinstance(cached, tuple) and len(cached) == 2:
            cached_type, cached_body = cached
            response = HttpResponse(cached_body, content_type=cached_type)
            response['Cache-Control'] = 'public, max-age=3600'
            response['Cross-Origin-Resource-Policy'] = 'cross-origin'
            return response

        fetcher = requests.get if requests.get is not _DEFAULT_REQUESTS_GET else _HTTP_SESSION.get
        try:
            upstream = fetcher(target, timeout=10, stream=True)
        except requests.RequestException:
            return Response({'detail': 'Could not load image.'}, status=status.HTTP_502_BAD_GATEWAY)
        if not upstream.ok:
            return Response({'detail': 'Image unavailable.'}, status=status.HTTP_404_NOT_FOUND)
        content_type = (upstream.headers.get('Content-Type') or '').split(';')[0].strip().lower()
        if not content_type.startswith('image/'):
            return Response({'detail': 'Not an image.'}, status=status.HTTP_400_BAD_REQUEST)

        chunks = []
        total = 0
        for chunk in upstream.iter_content(chunk_size=32768):
            total += len(chunk)
            if total > MAX_PROXY_IMAGE_BYTES:
                return Response({'detail': 'Image too large.'}, status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
            chunks.append(chunk)

        body = b''.join(chunks)
        if len(body) <= AVATAR_CACHE_MAX_BYTES:
            cache.set(cache_key, (content_type, body), AVATAR_CACHE_SECONDS)

        response = HttpResponse(body, content_type=content_type)
        response['Cache-Control'] = 'public, max-age=3600'
        response['Cross-Origin-Resource-Policy'] = 'cross-origin'
        return response


class InstagramCollectView(APIView):
    """
    HTTP Method: POST, GET
    URL Route: /api/instagram/collect/
    Description: POST creates a giveaway for a public post and starts collecting
                 its comments in the background. GET ?id= reports progress.
    Access: Public, rate limited
    """

    def post(self, request) -> Response:
        raw_url = str(request.data.get('url', ''))
        try:
            canonical = normalize_post_url(raw_url)
        except DataProviderError as exc:
            log_instagram_check(request, 'collect_start', post_url=raw_url, status='failed', error_code=exc.kind, error_detail=str(exc))
            return _provider_error_response(exc)
        if not providers.is_configured():
            log_instagram_check(request, 'collect_start', post_url=canonical, status='failed', error_code='not_configured', error_detail='Not configured')
            return _provider_error_response(DataProviderError('not configured', kind='not_configured'))
        if _rate_limited(request, 'draw', settings.INSTAGRAM_DRAW_LIMIT_PER_HOUR):
            log_instagram_check(request, 'collect_start', post_url=canonical, status='failed', error_code='rate_limit', error_detail='Rate limited')
            return _too_many_requests()

        was_cached = is_post_cached(canonical)
        try:
            post = _cached_post(canonical)
        except DataProviderError as exc:
            log_instagram_check(request, 'collect_start', post_url=canonical, status='failed', error_code=exc.kind, error_detail=str(exc))
            return _provider_error_response(exc)
        if post['comments_disabled']:
            log_instagram_check(request, 'collect_start', post_url=canonical, post=post, status='failed', error_code='no_comments', error_detail='Comments disabled', from_cache=was_cached)
            return Response({'detail': 'Comments are turned off for this post.', 'code': 'no_comments'}, status=status.HTTP_400_BAD_REQUEST)
        if post['comment_count'] == 0:
            log_instagram_check(request, 'collect_start', post_url=canonical, post=post, status='failed', error_code='no_comments', error_detail='No comments', from_cache=was_cached)
            return Response({'detail': 'This post has no comments to draw from.', 'code': 'no_comments'}, status=status.HTTP_400_BAD_REQUEST)

        log_instagram_check(request, 'collect_start', post_url=canonical, post=post, status='success', from_cache=was_cached)

        max_comments = providers.max_comments()
        giveaway = Giveaway.objects.create(
            title=str(request.data.get('title') or f"Instagram Giveaway - {timezone.now():%Y-%m-%d}")[:255],
            platform='instagram',
            post_url=canonical,
            account_username=post['owner_username'],
            winner_count=_bounded_int(request.data.get('winner_count'), 1, 1, 50),
            substitute_count=_bounded_int(request.data.get('substitute_count'), 1, 0, 20),
            min_mentions=_bounded_int(request.data.get('min_mentions'), 0, 0, 10),
            keyword_filter=str(request.data.get('keyword_filter') or '')[:100],
            allow_duplicates=bool(request.data.get('allow_duplicates', False)),
            collection_status='collecting',
            expected_entries=min(post['comment_count'], max_comments),
            collection_updated_at=timezone.now(),
        )
        collection.start_collection(giveaway.id, post['comments_ref'], max_comments)
        return Response(_progress(giveaway), status=status.HTTP_201_CREATED)

    def get(self, request) -> Response:
        try:
            giveaway = Giveaway.objects.get(pk=int(request.query_params.get('id', '')), platform='instagram')
        except (Giveaway.DoesNotExist, TypeError, ValueError):
            return Response({'detail': 'Giveaway not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(_progress(giveaway))


def _progress(giveaway: Giveaway) -> dict:
    state = collection.effective_status(giveaway)
    error = giveaway.collection_error
    if state == 'failed' and not error:
        error = 'Collecting comments took too long. Please try again.'
    return {
        'id': giveaway.id,
        'status': state,
        'collected': giveaway.total_entries_count,
        'expected': giveaway.expected_entries,
        'eligible': giveaway.eligible_entries_count,
        'certificate_code': giveaway.certificate_code,
        'error': error if state == 'failed' else '',
    }


class InstagramDrawView(APIView):
    """
    HTTP Method: POST
    URL Route: /api/instagram/draw/
    Description: Draws winners for a giveaway whose comments have been collected.
                 Body: {"id": <giveaway id>}. Same response shape as
                 /api/giveaways/<id>/draw/.
    Access: Public
    """

    def post(self, request) -> Response:
        try:
            giveaway = Giveaway.objects.get(pk=int(request.data.get('id')), platform='instagram')
        except (Giveaway.DoesNotExist, TypeError, ValueError):
            return Response({'detail': 'Giveaway not found.'}, status=status.HTTP_404_NOT_FOUND)

        state = collection.effective_status(giveaway)
        if state == 'collecting':
            return Response({'detail': 'Comments are still being collected.', 'code': 'collecting'}, status=status.HTTP_409_CONFLICT)
        if state == 'failed':
            return Response({'detail': giveaway.collection_error or 'Collecting comments failed.'}, status=status.HTTP_400_BAD_REQUEST)
        if giveaway.status == 'completed':
            return Response({'detail': 'This giveaway has already been drawn.', 'code': 'already_drawn'}, status=status.HTTP_409_CONFLICT)

        winners, substitutes = giveaway.execute_draw()
        return Response({
            'message': 'Draw completed successfully',
            'giveaway': GiveawaySerializer(giveaway).data,
            'winners_count': len(winners),
            'substitutes_count': len(substitutes),
        })
