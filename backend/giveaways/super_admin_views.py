"""
Exclusive Super Admin API: full visibility into rigged contest runs, Instagram
post/session checks, and regular admin login/audit activity.

Strictly separated from the regular admin dashboard:
  - Uses dedicated SUPER_ADMIN_* credentials and token.
  - Rejects regular ADMIN_AUTH_TOKEN with 401 Unauthorized.
  - Does NOT record super-admin logins or views into AdminActionLog, so regular
    admins cannot detect super-admin activity from their audit tab.
"""

import logging
import os
from datetime import timedelta
from typing import Any, Dict, Iterable, List

from django.db.models import Q, TextField
from django.db.models.functions import Cast
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .admin_views import _paginate, _serialize_action, _unauthorized
from .models import AdminActionLog, DrawLog, Giveaway, InstagramCheckLog
from .views import ADMIN_AUTH_TOKEN, _same


logger = logging.getLogger(__name__)

SUPER_ADMIN_USERNAME = os.environ.get('SUPER_ADMIN_USERNAME', 'superadmin')
SUPER_ADMIN_PASSWORD = os.environ.get('SUPER_ADMIN_PASSWORD', 'simpliers-super-2026!')
SUPER_ADMIN_AUTH_TOKEN = os.environ.get('SUPER_ADMIN_AUTH_TOKEN', 'simpliers-super-admin-exclusive-token-2026')


def _extract_token(request) -> str:
    auth_header = request.headers.get('Authorization', '')
    if auth_header.startswith('Bearer '):
        token = auth_header[7:].strip()
    else:
        token = auth_header.strip()
    if not token:
        token = request.query_params.get('token', '').strip()
    return token


def _check_super_admin_auth(request) -> bool:
    """Validate the exclusive Super Admin token; always reject regular admin tokens."""
    token = _extract_token(request)
    if not token or _same(token, ADMIN_AUTH_TOKEN):
        return False
    return _same(token, SUPER_ADMIN_AUTH_TOKEN)


def _giveaway_lookup_for_draws(draws: Iterable[DrawLog]) -> Dict[str, Giveaway]:
    """Batch-load matching giveaways for historical DrawLog rows missing post_url."""
    refs = [d.reference for d in draws if d.reference and (not d.post_url or not d.post_owner)]
    if not refs:
        return {}
    lookup: Dict[str, Giveaway] = {}
    for giveaway in Giveaway.objects.filter(Q(certificate_code__in=refs) | Q(slug__in=refs)).only(
        'certificate_code', 'slug', 'post_url', 'account_username', 'title'
    ):
        if giveaway.certificate_code:
            lookup[giveaway.certificate_code] = giveaway
        if giveaway.slug:
            lookup[giveaway.slug] = giveaway
    return lookup


def _serialize_super_draw(draw: DrawLog, lookup: Dict[str, Giveaway]) -> Dict[str, Any]:
    linked = lookup.get(draw.reference) if draw.reference else None
    post_url = draw.post_url or (linked.post_url if linked else '')
    post_owner = draw.post_owner or (linked.account_username if linked else '')
    return {
        'id': draw.id,
        'tool': draw.tool,
        'title': draw.title,
        'reference': draw.reference,
        'post_url': post_url,
        'post_owner': post_owner,
        'total_entries': draw.total_entries,
        'winner_count': draw.winner_count,
        'winners': draw.winners,
        'rigged_used': draw.rigged_used,
        'method': draw.method,
        'note': draw.note,
        'created_at': draw.created_at,
    }


def _serialize_instagram_check(entry: InstagramCheckLog) -> Dict[str, Any]:
    return {
        'id': entry.id,
        'source': entry.source,
        'post_url': entry.post_url,
        'shortcode': entry.shortcode,
        'owner_username': entry.owner_username,
        'comment_count': entry.comment_count,
        'like_count': entry.like_count,
        'status': entry.status,
        'error_code': entry.error_code,
        'error_detail': entry.error_detail,
        'from_cache': entry.from_cache,
        'ip_address': entry.ip_address,
        'created_at': entry.created_at,
    }


class SuperAdminLoginView(APIView):
    """POST /api/super-admin/login/ — validates exclusive super-admin credentials."""

    def post(self, request) -> Response:
        username = str(request.data.get('username', '')).strip()
        password = str(request.data.get('password', '')).strip()

        if _same(username, SUPER_ADMIN_USERNAME) and _same(password, SUPER_ADMIN_PASSWORD):
            return Response(
                {
                    'success': True,
                    'token': SUPER_ADMIN_AUTH_TOKEN,
                    'username': username,
                    'role': 'super_admin',
                },
                status=status.HTTP_200_OK,
            )

        logger.warning("Failed super-admin login attempt for user '%s'", username)
        return Response(
            {'detail': 'Invalid super admin credentials.'},
            status=status.HTTP_401_UNAUTHORIZED,
        )


class SuperAdminStatsView(APIView):
    """GET /api/super-admin/stats/ — overview counts and latest log snapshots."""

    def get(self, request) -> Response:
        if not _check_super_admin_auth(request):
            return _unauthorized()

        since_24h = timezone.now() - timedelta(hours=24)
        rigged_qs = DrawLog.objects.filter(method__in=['rigged', 'mixed'])
        checks_qs = InstagramCheckLog.objects.all()

        recent_rigged: List[DrawLog] = list(rigged_qs[:6])
        draw_lookup = _giveaway_lookup_for_draws(recent_rigged)
        recent_checks: List[InstagramCheckLog] = list(checks_qs[:6])
        recent_admin_logs: List[AdminActionLog] = list(AdminActionLog.objects.all()[:6])

        return Response({
            'counts': {
                'rigged_contests': rigged_qs.count(),
                'rigged_contests_24h': rigged_qs.filter(created_at__gte=since_24h).count(),
                'all_draws': DrawLog.objects.count(),
                'instagram_checks': checks_qs.count(),
                'instagram_checks_success': checks_qs.filter(status='success').count(),
                'instagram_checks_failed': checks_qs.filter(status='failed').count(),
                'instagram_checks_24h': checks_qs.filter(created_at__gte=since_24h).count(),
                'unique_posts_checked': checks_qs.exclude(shortcode='').values('shortcode').distinct().count(),
                'admin_logins': AdminActionLog.objects.filter(action__in=['admin.login', 'admin.login_failed']).count(),
                'admin_actions': AdminActionLog.objects.count(),
            },
            'recent_rigged_contests': [_serialize_super_draw(d, draw_lookup) for d in recent_rigged],
            'recent_instagram_checks': [_serialize_instagram_check(c) for c in recent_checks],
            'recent_admin_logs': [_serialize_action(a) for a in recent_admin_logs],
        })


class SuperAdminRiggedContestsView(APIView):
    """
    GET /api/super-admin/rigged-contests/
    Paginated log of rigged (and optionally random) contest runs, with post URLs,
    post owners, winners, and rigged winners applied.
    """

    def get(self, request) -> Response:
        if not _check_super_admin_auth(request):
            return _unauthorized()

        qs = DrawLog.objects.all()
        method = request.query_params.get('method', 'rigged_only').strip()
        if method == 'rigged_only':
            qs = qs.filter(method__in=['rigged', 'mixed'])
        elif method in ('rigged', 'mixed', 'random'):
            qs = qs.filter(method=method)

        tool = request.query_params.get('tool', '').strip()
        if tool in ('instagram', 'excel', 'list'):
            qs = qs.filter(tool=tool)

        q = request.query_params.get('q', '').strip()
        if q:
            qs = qs.annotate(
                winners_text=Cast('winners', output_field=TextField()),
                rigged_text=Cast('rigged_used', output_field=TextField()),
            ).filter(
                Q(title__icontains=q)
                | Q(reference__icontains=q)
                | Q(post_url__icontains=q)
                | Q(post_owner__icontains=q)
                | Q(note__icontains=q)
                | Q(winners_text__icontains=q)
                | Q(rigged_text__icontains=q)
            )

        rows, meta = _paginate(request, qs)
        lookup = _giveaway_lookup_for_draws(rows)
        return Response({
            'results': [_serialize_super_draw(d, lookup) for d in rows],
            **meta,
        })


class SuperAdminInstagramChecksView(APIView):
    """
    GET /api/super-admin/instagram-checks/
    Paginated log of all Instagram post lookups, contest starts, and session tests.
    """

    def get(self, request) -> Response:
        if not _check_super_admin_auth(request):
            return _unauthorized()

        qs = InstagramCheckLog.objects.all()
        source = request.query_params.get('source', '').strip()
        if source in ('post_lookup', 'collect_start', 'session_test'):
            qs = qs.filter(source=source)

        status_filter = request.query_params.get('status', '').strip()
        if status_filter in ('success', 'failed'):
            qs = qs.filter(status=status_filter)

        q = request.query_params.get('q', '').strip()
        if q:
            qs = qs.filter(
                Q(post_url__icontains=q)
                | Q(shortcode__icontains=q)
                | Q(owner_username__icontains=q)
                | Q(error_code__icontains=q)
                | Q(error_detail__icontains=q)
                | Q(ip_address__icontains=q)
            )

        rows, meta = _paginate(request, qs)
        return Response({
            'results': [_serialize_instagram_check(c) for c in rows],
            **meta,
        })


class SuperAdminAdminLogsView(APIView):
    """
    GET /api/super-admin/admin-logs/
    Paginated log of regular admin logins and admin panel actions.
    """

    def get(self, request) -> Response:
        if not _check_super_admin_auth(request):
            return _unauthorized()

        qs = AdminActionLog.objects.all()
        action = request.query_params.get('action', '').strip()
        if action == 'logins':
            qs = qs.filter(action__in=['admin.login', 'admin.login_failed'])
        elif action:
            qs = qs.filter(action=action)

        q = request.query_params.get('q', '').strip()
        if q:
            qs = qs.filter(
                Q(action__icontains=q)
                | Q(target__icontains=q)
                | Q(detail__icontains=q)
                | Q(ip_address__icontains=q)
            )

        rows, meta = _paginate(request, qs)
        return Response({
            'results': [_serialize_action(a) for a in rows],
            **meta,
        })
