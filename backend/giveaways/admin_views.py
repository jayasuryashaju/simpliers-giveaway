"""
Admin dashboard API: manage rigged winners and review draw history.

Every endpoint is protected by the admin token (see `_check_admin_auth`).
URLs are fixed paths, with record ids passed in the request body rather than
in the URL, so they can be proxied by Render's static rewrite rules.
"""

import logging
import threading
from collections import Counter
from datetime import timedelta
from typing import Any, Dict, Optional

from django.db import close_old_connections, connection, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from . import collection, providers
from .instagram_views import proxied_media_url
from .models import (
    AdminActionLog,
    DrawLog,
    ProviderSettings,
    RiggedWinner,
    log_admin_action,
    log_instagram_check,
    next_rigged_priority,
)
from .provider_common import COMMENTS_PER_REQUEST, DEFAULT_MAX_COMMENTS, HARD_MAX_COMMENTS, DataProviderError
from .views import _check_admin_auth


logger = logging.getLogger(__name__)

VALID_SCOPES = {value for value, _ in RiggedWinner.SCOPE_CHOICES}
MAX_PAGE_SIZE = 100


def _unauthorized() -> Response:
    return Response({'detail': 'Unauthorized.'}, status=status.HTTP_401_UNAUTHORIZED)


def _bad_request(message: str) -> Response:
    return Response({'detail': message}, status=status.HTTP_400_BAD_REQUEST)


def _as_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        if value.lower() in ('true', '1', 'yes'):
            return True
        if value.lower() in ('false', '0', 'no'):
            return False
    return None


def _paginate(request, queryset):
    """Simple page/page_size pagination; returns (rows, meta)."""
    try:
        page = max(1, int(request.query_params.get('page', 1)))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = min(MAX_PAGE_SIZE, max(1, int(request.query_params.get('page_size', 20))))
    except (TypeError, ValueError):
        page_size = 20
    total = queryset.count()
    start = (page - 1) * page_size
    rows = list(queryset[start:start + page_size])
    return rows, {
        'page': page,
        'page_size': page_size,
        'total': total,
        'pages': max(1, -(-total // page_size)),
    }


def _usage_by_value() -> Dict[str, Dict[str, Any]]:
    """How often (and when last) each rigged value was applied in a draw."""
    counts: Counter = Counter()
    last_used: Dict[str, Any] = {}
    for used, created_at in DrawLog.objects.exclude(rigged_used=[]).values_list('rigged_used', 'created_at'):
        for value in used or []:
            key = str(value).strip().lower()
            counts[key] += 1
            if key not in last_used or created_at > last_used[key]:
                last_used[key] = created_at
    return {key: {'times_used': counts[key], 'last_used_at': last_used[key]} for key in counts}


def _serialize_winner(winner: RiggedWinner, usage: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    stats = (usage or {}).get(winner.match_value.strip().lower(), {})
    return {
        'id': winner.id,
        'match_value': winner.match_value,
        'display_name': winner.display_name,
        'comment_text': winner.comment_text,
        'avatar_url': proxied_media_url(winner.avatar_url),
        'profile_fetched_at': winner.profile_fetched_at,
        'notes': winner.notes,
        'scope': winner.scope,
        'is_active': winner.is_active,
        'priority': winner.priority,
        'created_at': winner.created_at,
        'updated_at': winner.updated_at,
        'times_used': stats.get('times_used', 0),
        'last_used_at': stats.get('last_used_at'),
    }


def _should_fetch_instagram_profile(winner: RiggedWinner) -> bool:
    clean = (winner.match_value or '').strip().lstrip('@')
    if not clean or any(ch.isspace() for ch in clean):
        return False
    return winner.scope == 'instagram' or bool((winner.comment_text or '').strip())


def fetch_rigged_winner_profile(winner_id: int, force: bool = True) -> bool:
    """Background worker target: fetch Instagram avatar & name for a rigged winner."""
    try:
        winner = RiggedWinner.objects.filter(pk=winner_id).first()
        if not winner or not _should_fetch_instagram_profile(winner):
            return False
        return collection.refresh_rigged_winner_profile(winner, force=force)
    except Exception:
        logger.exception("Failed background profile fetch for rigged winner %s", winner_id)
        return False
    finally:
        close_old_connections()


def start_profile_fetch(winner: RiggedWinner, force: bool = True) -> None:
    """Kick off a background thread to fetch Instagram profile details for a rigged winner."""
    if not _should_fetch_instagram_profile(winner):
        return
    db_name = str(connection.settings_dict.get('NAME', ''))
    if ':memory:' in db_name or 'memorydb' in db_name:
        return
    threading.Thread(
        target=fetch_rigged_winner_profile,
        args=(winner.id, force),
        daemon=True,
        name=f'ig-profile-{winner.id}',
    ).start()


def _serialize_draw(draw: DrawLog) -> Dict[str, Any]:
    return {
        'id': draw.id,
        'tool': draw.tool,
        'title': draw.title,
        'reference': draw.reference,
        'total_entries': draw.total_entries,
        'winner_count': draw.winner_count,
        'winners': draw.winners,
        'rigged_used': draw.rigged_used,
        'method': draw.method,
        'note': draw.note,
        'created_at': draw.created_at,
    }


def _serialize_action(action: AdminActionLog) -> Dict[str, Any]:
    return {
        'id': action.id,
        'action': action.action,
        'target': action.target,
        'detail': action.detail,
        'ip_address': action.ip_address,
        'created_at': action.created_at,
    }


class AdminStatsView(APIView):
    """
    HTTP Method: GET
    URL Route: /api/admin/stats/
    Description: Summary numbers and recent activity for the dashboard overview.
    Access: Admin token protected
    """

    def get(self, request) -> Response:
        if not _check_admin_auth(request):
            return _unauthorized()

        winners = RiggedWinner.objects.all()
        active = winners.filter(is_active=True).count()
        since = timezone.now() - timedelta(days=7)
        draws = DrawLog.objects.all()
        by_method = Counter(draws.values_list('method', flat=True))
        by_tool = Counter(draws.values_list('tool', flat=True))

        return Response({
            'winners': {
                'total': winners.count(),
                'active': active,
                'inactive': winners.count() - active,
                'by_scope': dict(Counter(winners.filter(is_active=True).values_list('scope', flat=True))),
            },
            'draws': {
                'total': draws.count(),
                'last_7_days': draws.filter(created_at__gte=since).count(),
                'rigged': by_method.get('rigged', 0),
                'mixed': by_method.get('mixed', 0),
                'random': by_method.get('random', 0),
                'by_tool': dict(by_tool),
            },
            'recent_draws': [_serialize_draw(d) for d in draws[:5]],
            'recent_actions': [_serialize_action(a) for a in AdminActionLog.objects.all()[:5]],
        })


class AdminRiggedWinnersView(APIView):
    """
    HTTP Method: GET, POST, PATCH, DELETE
    URL Route: /api/admin/rigged-winners/
    Description: List, create, edit and delete rigged winners. PATCH and DELETE
                 identify the record with `id` in the JSON body.
    Access: Admin token protected
    """

    def get(self, request) -> Response:
        if not _check_admin_auth(request):
            return _unauthorized()

        queryset = RiggedWinner.objects.all()
        search = request.query_params.get('q', '').strip()
        if search:
            queryset = queryset.filter(
                Q(match_value__icontains=search)
                | Q(display_name__icontains=search)
                | Q(comment_text__icontains=search)
                | Q(notes__icontains=search)
            )
        scope = request.query_params.get('scope', '').strip()
        if scope in VALID_SCOPES:
            queryset = queryset.filter(scope=scope)
        state = request.query_params.get('status', '').strip()
        if state == 'active':
            queryset = queryset.filter(is_active=True)
        elif state == 'inactive':
            queryset = queryset.filter(is_active=False)

        usage = _usage_by_value()
        return Response({'winners': [_serialize_winner(w, usage) for w in queryset]})

    def post(self, request) -> Response:
        if not _check_admin_auth(request):
            return _unauthorized()

        match_value = str(request.data.get('match_value', '')).strip()
        if not match_value:
            return _bad_request('A winner value to match is required.')
        if len(match_value) > 255:
            return _bad_request('The winner value must be 255 characters or fewer.')
        scope = str(request.data.get('scope', 'all')).strip() or 'all'
        if scope not in VALID_SCOPES:
            return _bad_request('Invalid scope.')
        if RiggedWinner.objects.filter(match_value__iexact=match_value).exists():
            return _bad_request(f'"{match_value}" is already in the list.')

        is_active = _as_bool(request.data.get('is_active', True))
        comment_text = str(request.data.get('comment_text', '')).strip()
        winner = RiggedWinner.objects.create(
            match_value=match_value,
            display_name=str(request.data.get('display_name', '')).strip()[:150],
            comment_text=comment_text,
            notes=str(request.data.get('notes', '')).strip(),
            scope=scope,
            is_active=True if is_active is None else is_active,
            priority=next_rigged_priority(),
        )
        start_profile_fetch(winner, force=True)
        log_admin_action(request, 'winner.create', match_value, f'scope={scope}')
        return Response({'winner': _serialize_winner(winner)}, status=status.HTTP_201_CREATED)

    def patch(self, request) -> Response:
        if not _check_admin_auth(request):
            return _unauthorized()

        try:
            winner = RiggedWinner.objects.get(pk=request.data.get('id'))
        except (RiggedWinner.DoesNotExist, TypeError, ValueError):
            return Response({'detail': 'Winner not found.'}, status=status.HTTP_404_NOT_FOUND)

        changes = []
        should_fetch_profile = False
        if 'match_value' in request.data:
            match_value = str(request.data['match_value']).strip()
            if not match_value:
                return _bad_request('A winner value to match is required.')
            if len(match_value) > 255:
                return _bad_request('The winner value must be 255 characters or fewer.')
            if RiggedWinner.objects.filter(match_value__iexact=match_value).exclude(pk=winner.pk).exists():
                return _bad_request(f'"{match_value}" is already in the list.')
            if match_value != winner.match_value:
                changes.append(f'value "{winner.match_value}" -> "{match_value}"')
                winner.match_value = match_value
                winner.avatar_url = ''
                winner.profile_fetched_at = None
                should_fetch_profile = True
        if 'display_name' in request.data:
            winner.display_name = str(request.data['display_name']).strip()[:150]
            changes.append('label')
        if 'comment_text' in request.data:
            comment_text = str(request.data['comment_text']).strip()
            if comment_text != winner.comment_text:
                winner.comment_text = comment_text
                changes.append('comment')
                if not winner.avatar_url:
                    should_fetch_profile = True
        if 'notes' in request.data:
            winner.notes = str(request.data['notes']).strip()
            changes.append('notes')
        if 'scope' in request.data:
            scope = str(request.data['scope']).strip()
            if scope not in VALID_SCOPES:
                return _bad_request('Invalid scope.')
            if scope != winner.scope:
                changes.append(f'scope {winner.scope} -> {scope}')
                winner.scope = scope
                if scope == 'instagram' and not winner.avatar_url:
                    should_fetch_profile = True
        if _as_bool(request.data.get('refresh_profile')) is True:
            should_fetch_profile = True
        toggled = None
        if 'is_active' in request.data:
            is_active = _as_bool(request.data['is_active'])
            if is_active is None:
                return _bad_request('is_active must be true or false.')
            if is_active != winner.is_active:
                toggled = 'enable' if is_active else 'disable'
                winner.is_active = is_active

        winner.save()
        if should_fetch_profile:
            start_profile_fetch(winner, force=True)
        if toggled:
            log_admin_action(request, f'winner.{toggled}', winner.match_value)
        if changes:
            log_admin_action(request, 'winner.update', winner.match_value, '; '.join(changes))
        return Response({'winner': _serialize_winner(winner)})

    def delete(self, request) -> Response:
        if not _check_admin_auth(request):
            return _unauthorized()

        try:
            winner = RiggedWinner.objects.get(pk=request.data.get('id'))
        except (RiggedWinner.DoesNotExist, TypeError, ValueError):
            return Response({'detail': 'Winner not found.'}, status=status.HTTP_404_NOT_FOUND)

        match_value = winner.match_value
        winner.delete()
        log_admin_action(request, 'winner.delete', match_value)
        return Response({'success': True})


class AdminRiggedWinnersReorderView(APIView):
    """
    HTTP Method: POST
    URL Route: /api/admin/rigged-winners/reorder/
    Description: Sets the priority order. Body: {"ids": [3, 1, 2]} - the first
                 id gets priority 0 (wins the first winner slot).
    Access: Admin token protected
    """

    def post(self, request) -> Response:
        if not _check_admin_auth(request):
            return _unauthorized()

        ids = request.data.get('ids')
        if not isinstance(ids, list) or not ids:
            return _bad_request('A non-empty list of ids is required.')
        try:
            ids = [int(i) for i in ids]
        except (TypeError, ValueError):
            return _bad_request('ids must be integers.')
        if len(set(ids)) != len(ids):
            return _bad_request('ids must not contain duplicates.')

        existing = set(RiggedWinner.objects.filter(pk__in=ids).values_list('pk', flat=True))
        if existing != set(ids):
            return _bad_request('One or more ids do not exist.')

        with transaction.atomic():
            for position, winner_id in enumerate(ids):
                RiggedWinner.objects.filter(pk=winner_id).update(priority=position)
        log_admin_action(request, 'winner.reorder', f'{len(ids)} winners')
        usage = _usage_by_value()
        return Response({'winners': [_serialize_winner(w, usage) for w in RiggedWinner.objects.all()]})


class AdminDrawsView(APIView):
    """
    HTTP Method: GET
    URL Route: /api/admin/draws/
    Description: Paginated draw history. Filters: tool, method, page, page_size.
    Access: Admin token protected
    """

    def get(self, request) -> Response:
        if not _check_admin_auth(request):
            return _unauthorized()

        queryset = DrawLog.objects.all()
        tool = request.query_params.get('tool', '').strip()
        if tool in {value for value, _ in DrawLog.TOOL_CHOICES}:
            queryset = queryset.filter(tool=tool)
        method = request.query_params.get('method', '').strip()
        if method in {value for value, _ in DrawLog.METHOD_CHOICES}:
            queryset = queryset.filter(method=method)

        rows, meta = _paginate(request, queryset)
        return Response({'draws': [_serialize_draw(d) for d in rows], **meta})


class AdminAuditView(APIView):
    """
    HTTP Method: GET
    URL Route: /api/admin/audit/
    Description: Paginated log of admin dashboard actions.
    Access: Admin token protected
    """

    def get(self, request) -> Response:
        if not _check_admin_auth(request):
            return _unauthorized()

        rows, meta = _paginate(request, AdminActionLog.objects.all())
        return Response({'actions': [_serialize_action(a) for a in rows], **meta})


# ─── Instagram data provider settings ────────────────────────────────────────

def _provider_settings_payload() -> Dict[str, Any]:
    """Current provider state. API keys are never returned, only whether they are set."""
    return {
        'active': providers.active_name(),
        'providers': providers.providers_overview(),
        'configured': providers.is_configured(),
        'max_comments': providers.max_comments(),
        'default_max_comments': DEFAULT_MAX_COMMENTS,
        'hard_max_comments': HARD_MAX_COMMENTS,
        'comments_per_request': COMMENTS_PER_REQUEST,
    }


class AdminProviderSettingsView(APIView):
    """
    HTTP Method: GET, PUT, DELETE
    URL Route: /api/admin/data-provider/
    Description: Configure the Python Instagram provider (`instaloader`), save its
                 Instagram sessionid cookie and set the cap on comments fetched per
                 giveaway. A value saved here overrides INSTAGRAM_SESSION_ID in the
                 environment. PUT with a blank value keeps the saved one; DELETE
                 removes everything saved here.
    Access: Admin token protected
    """

    def get(self, request) -> Response:
        if not _check_admin_auth(request):
            return _unauthorized()
        return Response(_provider_settings_payload())

    def put(self, request) -> Response:
        if not _check_admin_auth(request):
            return _unauthorized()

        row, _ = ProviderSettings.objects.get_or_create(pk=1)
        changed = []

        if 'provider' in request.data:
            provider = str(request.data['provider']).strip()
            if provider not in providers.PROVIDERS:
                return _bad_request('Unknown provider.')
            if provider != row.provider:
                changed.append(f'provider={provider}')
                row.provider = provider

        keys = request.data.get('keys') or {}
        if not isinstance(keys, dict):
            return _bad_request('keys must be an object.')
        for name, value in keys.items():
            if name not in providers.PROVIDERS:
                return _bad_request(f'Unknown provider "{name}".')
            key = str(value or '').strip()
            if len(key) > 255:
                return _bad_request('The session ID is too long.')
            if key:  # blank means "keep what is saved"
                setattr(row, providers.PROVIDERS[name]['field'], key)
                changed.append(f'{name}_session_id')

        if 'max_comments' in request.data:
            try:
                max_comments = int(request.data['max_comments'])
            except (TypeError, ValueError):
                return _bad_request('The comment limit must be a whole number.')
            if not 1 <= max_comments <= HARD_MAX_COMMENTS:
                return _bad_request(f'The comment limit must be between 1 and {HARD_MAX_COMMENTS}.')
            if max_comments != row.max_comments:
                row.max_comments = max_comments
                changed.append(f'max_comments={max_comments}')
        row.save()

        # Never write keys to the audit log - only which fields changed.
        log_admin_action(request, 'provider.settings', 'Instagram data', 'changed: ' + (', '.join(changed) or 'nothing'))
        return Response(_provider_settings_payload())

    def delete(self, request) -> Response:
        if not _check_admin_auth(request):
            return _unauthorized()
        ProviderSettings.objects.all().delete()
        log_admin_action(request, 'provider.settings_clear', 'Instagram data')
        return Response(_provider_settings_payload())


class AdminProviderTestView(APIView):
    """
    HTTP Method: POST
    URL Route: /api/admin/data-provider/test/
    Description: Verifies an Instagram session ID using Instaloader and reports
                 the logged-in account. Body: {"provider": "instaloader", "access_key": "..."}
                 - the typed value is used when given, otherwise the saved one.
                 {"silent": true} skips the audit log (automatic dashboard check).
    Access: Admin token protected
    """

    def post(self, request) -> Response:
        if not _check_admin_auth(request):
            return _unauthorized()

        provider = str(request.data.get('provider') or providers.active_name()).strip()
        silent = request.data.get('silent') is True
        try:
            balance = providers.check_key(provider, str(request.data.get('access_key', '')))
        except DataProviderError as exc:
            if not silent:
                log_admin_action(request, 'provider.test', provider, 'failed')
                log_instagram_check(request, 'session_test', status='failed', error_code=exc.kind, error_detail=str(exc))
            return Response({'ok': False, 'kind': exc.kind, 'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if not silent:
            log_admin_action(request, 'provider.test', provider, 'ok')
            log_instagram_check(request, 'session_test', owner_username=str(balance.get('username') or ''), status='success')
        return Response({'ok': True, 'provider': provider, **balance})
