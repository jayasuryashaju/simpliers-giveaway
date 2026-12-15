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

import logging

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from . import collection, providers
from .models import Giveaway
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
        try:
            canonical = normalize_post_url(request.query_params.get('url', ''))
        except DataProviderError as exc:
            return _provider_error_response(exc)

        # ?refresh=1 (the "Reload Post" button) skips the cache and so counts against the limit.
        refresh = request.query_params.get('refresh') == '1'
        if (refresh or cache.get(f'ig-post:{providers.active_name()}:{canonical}') is None) and _rate_limited(
            request, 'preview', settings.INSTAGRAM_PREVIEW_LIMIT_PER_HOUR
        ):
            return _too_many_requests()
        try:
            post = _cached_post(canonical, refresh=refresh)
        except DataProviderError as exc:
            return _provider_error_response(exc)

        max_comments = providers.max_comments()
        return Response({
            'url': post['url'],
            'code': post['code'],
            'media_type': post['media_type'],
            'caption': post['caption'],
            'thumbnail_url': post['thumbnail_url'],
            'owner_username': post['owner_username'],
            'owner_avatar_url': post['owner_avatar_url'],
            'comment_count': post['comment_count'],
            'like_count': post['like_count'],
            'comments_disabled': post['comments_disabled'],
            'max_comments': max_comments,
            'will_fetch': min(post['comment_count'], max_comments),
        })


class InstagramCollectView(APIView):
    """
    HTTP Method: POST, GET
    URL Route: /api/instagram/collect/
    Description: POST creates a giveaway for a public post and starts collecting
                 its comments in the background. GET ?id= reports progress.
    Access: Public, rate limited
    """

    def post(self, request) -> Response:
        try:
            canonical = normalize_post_url(str(request.data.get('url', '')))
        except DataProviderError as exc:
            return _provider_error_response(exc)
        if not providers.is_configured():
            return _provider_error_response(DataProviderError('not configured', kind='not_configured'))
        if _rate_limited(request, 'draw', settings.INSTAGRAM_DRAW_LIMIT_PER_HOUR):
            return _too_many_requests()

        try:
            post = _cached_post(canonical)
        except DataProviderError as exc:
            return _provider_error_response(exc)
        if post['comments_disabled']:
            return Response({'detail': 'Comments are turned off for this post.', 'code': 'no_comments'}, status=status.HTTP_400_BAD_REQUEST)
        if post['comment_count'] == 0:
            return Response({'detail': 'This post has no comments to draw from.', 'code': 'no_comments'}, status=status.HTTP_400_BAD_REQUEST)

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
