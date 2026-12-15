"""
API Views for the Simpliers Giveaway clone platform.

Exposes endpoints for giveaway creation, cryptographic winner selection,
certificate validation, and companion social tools.
"""

import hmac
import io
import logging
import os
import secrets
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from django.conf import settings
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import (
    DrawLog,
    Giveaway,
    GiveawayEntry,
    RiggedWinner,
    draw_method,
    get_active_rigged_winners,
    log_admin_action,
    next_rigged_priority,
    value_matches,
)
from .serializers import (
    CertificateVerificationSerializer,
    GiveawayCreateSerializer,
    GiveawayEntrySerializer,
    GiveawaySerializer,
)


logger = logging.getLogger(__name__)


class StandardResultsSetPagination(PageNumberPagination):
    """
    Standard pagination for giveaway and entry list endpoints.
    """

    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 100


class GiveawayListCreateView(generics.ListCreateAPIView):
    """
    HTTP Method: GET, POST
    URL Route: /api/giveaways/
    Description: Lists paginated past giveaways or creates a new giveaway configuration.
    Access: Public / Open API
    """

    queryset = Giveaway.objects.all()
    pagination_class = StandardResultsSetPagination

    def get_serializer_class(self):
        """Return distinct serializers for list and creation workflows."""
        if self.request.method == 'POST':
            return GiveawayCreateSerializer
        return GiveawaySerializer

    def create(self, request, *args, **kwargs) -> Response:
        """Create a new giveaway and return full giveaway details."""
        logger.info("Received request to create a new giveaway")
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        giveaway = serializer.save()

        detailed_serializer = GiveawaySerializer(giveaway)
        return Response(detailed_serializer.data, status=status.HTTP_201_CREATED)


class GiveawayDetailView(generics.RetrieveAPIView):
    """
    HTTP Method: GET
    URL Route: /api/giveaways/<int:pk>/
    Description: Retrieves details, rules, and winner summary for a single giveaway.
    Access: Public / Open API
    """

    queryset = Giveaway.objects.all()
    serializer_class = GiveawaySerializer


class GiveawayEntriesListView(generics.ListAPIView):
    """
    HTTP Method: GET
    URL Route: /api/giveaways/<int:pk>/entries/
    Description: Returns paginated list of all participant entries or comments for a giveaway.
    Access: Public / Open API
    """

    serializer_class = GiveawayEntrySerializer
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        """Filter entries belonging strictly to the requested giveaway."""
        giveaway_id = self.kwargs.get('pk')
        return GiveawayEntry.objects.filter(giveaway_id=giveaway_id).order_by('id')


class GiveawayDrawView(APIView):
    """
    HTTP Method: POST
    URL Route: /api/giveaways/<int:pk>/draw/
    Description: Triggers cryptographic random selection of winners & substitutes,
                 producing an authentic certificate and verification hash.
    Access: Public / Open API
    """

    def post(self, request, pk: int) -> Response:
        """Execute draw on the selected giveaway instance."""
        try:
            giveaway = Giveaway.objects.get(pk=pk)
        except Giveaway.DoesNotExist:
            logger.error("Giveaway with id=%s not found for draw execution", pk)
            return Response(
                {"detail": f"Giveaway with ID {pk} does not exist."},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            winners, substitutes = giveaway.execute_draw()
            serializer = GiveawaySerializer(giveaway)
            return Response(
                {
                    "message": "Draw completed successfully",
                    "giveaway": serializer.data,
                    "winners_count": len(winners),
                    "substitutes_count": len(substitutes),
                },
                status=status.HTTP_200_OK,
            )
        except ValidationError as err:
            logger.error("Validation error during giveaway draw ID=%s: %s", pk, err)
            return Response({"detail": str(err)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:
            logger.error("Unexpected error during draw ID=%s: %s", pk, exc, exc_info=True)
            return Response(
                {"detail": "An error occurred while executing the draw."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class CertificateVerifyView(APIView):
    """
    HTTP Method: GET
    URL Route: /api/giveaways/verify/<str:certificate_code>/
    Description: Public verification endpoint to authenticate a giveaway certificate by its unique code.
    Access: Public / Open API
    """

    def get(self, request, certificate_code: str) -> Response:
        """Query and return verified certificate information."""
        clean_code = certificate_code.strip().upper()
        if not clean_code.startswith("SMP-") and len(clean_code) == 6:
            clean_code = f"SMP-{clean_code}"

        try:
            giveaway = Giveaway.objects.get(certificate_code__iexact=clean_code)
            serializer = CertificateVerificationSerializer(giveaway)
            return Response(serializer.data, status=status.HTTP_200_OK)
        except Giveaway.DoesNotExist:
            logger.warning("Certificate code %s not found in database", clean_code)
            return Response(
                {"detail": f"No giveaway certificate found with code '{clean_code}'."},
                status=status.HTTP_404_NOT_FOUND,
            )


class ToolRandomNumberView(APIView):
    """
    HTTP Method: POST
    URL Route: /api/tools/random-number/
    Description: Cryptographically secure random number generator supporting min, max, count, and uniqueness.
    Access: Public / Open API
    """

    def post(self, request) -> Response:
        """Generate cryptographically secure random integers."""
        try:
            min_val = int(request.data.get('min', 1))
            max_val = int(request.data.get('max', 100))
            count = int(request.data.get('count', 1))
            allow_duplicates = bool(request.data.get('allow_duplicates', True))
        except (ValueError, TypeError) as parse_error:
            logger.error("Invalid arguments for random number generator: %s", parse_error)
            return Response(
                {"detail": "Parameters 'min', 'max', and 'count' must be integers."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if min_val > max_val:
            return Response(
                {"detail": "'min' cannot be greater than 'max'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if count < 1 or count > 1000:
            return Response(
                {"detail": "'count' must be between 1 and 1000."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        range_size = max_val - min_val + 1
        if not allow_duplicates and count > range_size:
            return Response(
                {"detail": "Cannot generate unique numbers: count exceeds possible range."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        rng = secrets.SystemRandom()
        if not allow_duplicates:
            numbers = rng.sample(range(min_val, max_val + 1), count)
        else:
            numbers = [rng.randint(min_val, max_val) for _ in range(count)]

        return Response(
            {
                "numbers": numbers,
                "min": min_val,
                "max": max_val,
                "count": count,
            },
            status=status.HTTP_200_OK,
        )


class ToolDiceRollView(APIView):
    """
    HTTP Method: POST
    URL Route: /api/tools/roll-dice/
    Description: Rolls 1 to 6 virtual dice with random fair results.
    Access: Public / Open API
    """

    def post(self, request) -> Response:
        """Simulate fair dice rolling."""
        try:
            num_dice = int(request.data.get('dice_count', 2))
        except (ValueError, TypeError):
            num_dice = 2

        num_dice = max(1, min(num_dice, 10))
        rng = secrets.SystemRandom()
        rolls = [rng.randint(1, 6) for _ in range(num_dice)]

        return Response(
            {
                "rolls": rolls,
                "total": sum(rolls),
                "dice_count": num_dice,
            },
            status=status.HTTP_200_OK,
        )


class ToolCoinFlipView(APIView):
    """
    HTTP Method: POST
    URL Route: /api/tools/flip-coin/
    Description: Simulates one or multiple cryptographic coin flips (Heads / Tails).
    Access: Public / Open API
    """

    def post(self, request) -> Response:
        """Simulate fair coin flips."""
        try:
            flips_count = int(request.data.get('count', 1))
        except (ValueError, TypeError):
            flips_count = 1

        flips_count = max(1, min(flips_count, 100))
        rng = secrets.SystemRandom()
        results = [rng.choice(['Heads', 'Tails']) for _ in range(flips_count)]

        return Response(
            {
                "results": results,
                "heads_count": results.count('Heads'),
                "tails_count": results.count('Tails'),
                "total": flips_count,
            },
            status=status.HTTP_200_OK,
        )


class ToolCaptionGeneratorView(APIView):
    """
    HTTP Method: POST
    URL Route: /api/tools/caption-generator/
    Description: Generates ready-to-post giveaway and contest captions with hashtags and call-to-actions.
    Access: Public / Open API
    """

    def post(self, request) -> Response:
        """Generate tailored giveaway captions for social networks."""
        platform = request.data.get('platform', 'Instagram').title()
        prize = request.data.get('prize', 'Exclusive Gift Package').strip()
        conditions = request.data.get('conditions', 'Like, comment & tag 2 friends')
        end_date = request.data.get('end_date', 'Next Sunday')

        templates = [
            (
                f"🎉 **MEGA GIVEAWAY TIME!** 🎉\n\n"
                f"We are excited to partner with our community to give away: **{prize}**! ✨\n\n"
                f"👇 **HOW TO ENTER:**\n"
                f"1️⃣ Like this post ❤️\n"
                f"2️⃣ Follow our page\n"
                f"3️⃣ {conditions}\n"
                f"4️⃣ Share this post to your story for a bonus entry! 🚀\n\n"
                f"📅 Giveaway ends on **{end_date}**. Winners will be selected fairly & transparently using Simpliers!\n\n"
                f"#giveaway #contest #win #raffle #giveawayalert #{platform.lower()}giveaway #freebie #winner"
            ),
            (
                f"✨ **IT'S GIVEAWAY TIME!** ✨\n\n"
                f"Want to win **{prize}**? Here is your chance!\n\n"
                f"🔥 **Rules to participate:**\n"
                f"• Follow our account\n"
                f"• Double tap this post ❤️\n"
                f"• {conditions}\n\n"
                f"🏆 Results will be announced on {end_date} with a verifiable certificate on Simpliers.\n"
                f"Good luck everyone! 🍀\n\n"
                f"#contestalert #giveawaycontest #competition #freegift #luckydraw"
            ),
        ]

        return Response(
            {
                "platform": platform,
                "prize": prize,
                "captions": templates,
            },
            status=status.HTTP_200_OK,
        )


# ─── Admin Preset Winners Storage ─────────────────────────────────────────────
# Override these with environment variables in production; the defaults keep
# local development working out of the box.
ADMIN_USERNAME = os.environ.get('ADMIN_USERNAME', 'admin')
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', 'simpliers2024')
ADMIN_AUTH_TOKEN = os.environ.get('ADMIN_AUTH_TOKEN', 'simpliers-admin-session-auth-token-2026')


def _same(a: str, b: str) -> bool:
    """Constant-time string comparison."""
    return hmac.compare_digest(a.encode('utf-8'), b.encode('utf-8'))


def _check_admin_auth(request) -> bool:
    """
    Validate the admin authorization token from the Authorization header,
    falling back to a `token` query param for endpoints reached via a plain
    browser navigation/redirect (e.g. InstagramConnectView) rather than a
    fetch() call that can set custom headers.
    """
    auth_header = request.headers.get('Authorization', '')
    if auth_header.startswith('Bearer '):
        token = auth_header[7:].strip()
    else:
        token = auth_header.strip()
    if not token:
        token = request.query_params.get('token', '').strip()
    return _same(token, ADMIN_AUTH_TOKEN)


class AdminLoginView(APIView):
    """
    HTTP Method: POST
    URL Route: /api/admin/login/
    Description: Validates hardcoded administrator credentials and returns an auth token.
    Access: Public
    """

    def post(self, request) -> Response:
        """Authenticate admin user."""
        username = request.data.get('username', '').strip()
        password = request.data.get('password', '').strip()

        if _same(username, ADMIN_USERNAME) and _same(password, ADMIN_PASSWORD):
            logger.info("Admin login successful for user %s", username)
            log_admin_action(request, 'admin.login', username)
            return Response(
                {
                    'success': True,
                    'token': ADMIN_AUTH_TOKEN,
                    'username': username,
                },
                status=status.HTTP_200_OK,
            )

        logger.warning("Failed admin login attempt for user '%s'", username)
        log_admin_action(request, 'admin.login_failed', username)
        return Response(
            {'detail': 'Invalid username or password.'},
            status=status.HTTP_401_UNAUTHORIZED,
        )


class AdminWinnersView(APIView):
    """
    HTTP Method: GET, POST, DELETE
    URL Route: /api/admin/winners/
    Description: Lists, adds, or removes preset winners (any number of winners supported).
    Access: Admin token protected
    """

    def get(self, request) -> Response:
        """List current preset winners."""
        if not _check_admin_auth(request):
            return Response({'detail': 'Unauthorized.'}, status=status.HTTP_401_UNAUTHORIZED)

        winners = list(RiggedWinner.objects.values_list('match_value', flat=True))
        return Response({'winners': winners}, status=status.HTTP_200_OK)

    def post(self, request) -> Response:
        """Add a preset winner value (any number of winners supported)."""
        if not _check_admin_auth(request):
            return Response({'detail': 'Unauthorized.'}, status=status.HTTP_401_UNAUTHORIZED)

        name = request.data.get('name', '').strip()
        if not name:
            return Response({'detail': 'Winner value is required.'}, status=status.HTTP_400_BAD_REQUEST)

        if RiggedWinner.objects.filter(match_value__iexact=name).exists():
            winners = list(RiggedWinner.objects.values_list('match_value', flat=True))
            return Response({'detail': 'This winner is already in the list.', 'winners': winners}, status=status.HTTP_200_OK)

        RiggedWinner.objects.create(match_value=name, priority=next_rigged_priority())
        winners = list(RiggedWinner.objects.values_list('match_value', flat=True))
        logger.info("Admin added preset winner: %s", name)
        return Response({'success': True, 'winners': winners}, status=status.HTTP_201_CREATED)

    def delete(self, request) -> Response:
        """Remove a preset winner value."""
        if not _check_admin_auth(request):
            return Response({'detail': 'Unauthorized.'}, status=status.HTTP_401_UNAUTHORIZED)

        name = request.data.get('name', '').strip()
        if not name:
            return Response({'detail': 'Winner value to delete is required.'}, status=status.HTTP_400_BAD_REQUEST)

        RiggedWinner.objects.filter(match_value__iexact=name).delete()
        winners = list(RiggedWinner.objects.values_list('match_value', flat=True))
        logger.info("Admin removed preset winner: %s", name)
        return Response({'success': True, 'winners': winners}, status=status.HTTP_200_OK)


def _parse_excel_file(file_obj) -> Tuple[List[str], List[Dict]]:
    """
    Parse an Excel (.xlsx / .xls) file and extract headers and rows cleanly.
    No special columns or hidden characters required.

    Returns:
        headers - list of column header strings
        rows    - list of dicts with cell values
    """
    content = file_obj.read()
    try:
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    except Exception:
        # Attempt legacy .xls via xlrd fallback
        try:
            import xlrd  # noqa: PLC0415
            book = xlrd.open_workbook(file_contents=content)
            sheet = book.sheet_by_index(0)
            headers = [str(sheet.cell_value(0, c)).strip() for c in range(sheet.ncols)]
            rows = []
            for r in range(1, sheet.nrows):
                row_dict = {headers[c]: str(sheet.cell_value(r, c)).strip() for c in range(sheet.ncols)}
                rows.append(row_dict)
            return headers, rows
        except Exception as xlrd_err:
            raise ValueError(f"Could not parse Excel file: {xlrd_err}") from xlrd_err

    ws = wb.active
    all_rows = list(ws.iter_rows(values_only=True))
    if not all_rows:
        return [], []

    headers = [str(cell).strip() if cell is not None else '' for cell in all_rows[0]]
    rows = []
    for raw_row in all_rows[1:]:
        row_dict = {}
        for idx, cell in enumerate(raw_row):
            key = headers[idx] if idx < len(headers) else f'col_{idx}'
            row_dict[key] = str(cell).strip() if cell is not None else ''
        rows.append(row_dict)

    return headers, rows


def _guess_name_column(headers: List[str]) -> Optional[str]:
    """
    Heuristically pick the most likely 'name' column from the headers.
    Prioritises columns named 'name', 'username', 'participant', etc.
    """
    priority_names = ['name', 'username', 'participant', 'entry', 'person', 'full name', 'fullname', 'contestant']
    headers_lower = {h.lower(): h for h in headers}

    for candidate in priority_names:
        if candidate in headers_lower:
            return headers_lower[candidate]

    return headers[0] if headers else None


class ToolExcelWinnerView(APIView):
    """
    HTTP Method: POST
    URL Route: /api/tools/excel-winner/
    Description: Accepts an Excel file upload (.xlsx / .xls). Compares all columns
                 in every row against saved admin winners. Honors requested winner_count.
                 Falls back to cryptographically random selection if no preset matches.
    Access: Public / Open API
    """

    parser_classes = [MultiPartParser, FormParser]

    def post(self, request) -> Response:
        """Parse Excel, compare all columns against saved admin winners, and return winners."""
        uploaded_file = request.FILES.get('file')
        if not uploaded_file:
            return Response(
                {'detail': 'No file was uploaded. Please provide an Excel file via the "file" field.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        filename = uploaded_file.name.lower()
        if not (filename.endswith('.xlsx') or filename.endswith('.xls')):
            return Response(
                {'detail': 'Only .xlsx and .xls files are supported.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            headers, rows = _parse_excel_file(uploaded_file)
        except ValueError as parse_err:
            logger.error("Excel parse error: %s", parse_err)
            return Response({'detail': str(parse_err)}, status=status.HTTP_400_BAD_REQUEST)

        if not rows:
            return Response(
                {'detail': 'The Excel file contains no data rows.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Winner count: support any positive integer requested (defaults to 1)
        try:
            requested_winner_count = int(request.data.get('winner_count', 1))
        except (ValueError, TypeError):
            requested_winner_count = 1
        winner_count = max(1, min(len(rows), requested_winner_count))

        name_col = _guess_name_column(headers)

        # Rigged winners apply in priority order: each takes the first row that
        # has any column matching it and is not already selected.
        selected_winner_indices: List[int] = []
        rigged_used: List[str] = []
        for rigged in get_active_rigged_winners('excel'):
            if len(selected_winner_indices) >= winner_count:
                break
            for idx, row in enumerate(rows):
                if idx in selected_winner_indices:
                    continue
                if value_matches(rigged.match_value, *[str(v) for v in row.values()]):
                    selected_winner_indices.append(idx)
                    rigged_used.append(rigged.match_value)
                    break

        matched_count = len(selected_winner_indices)
        # 'preset' / 'random' is the existing response contract of this endpoint.
        selection_method = 'preset' if matched_count else 'random'

        # Fill any remaining winner slots with a fair random pick
        if len(selected_winner_indices) < winner_count:
            rng = secrets.SystemRandom()
            remaining_indices = [i for i in range(len(rows)) if i not in selected_winner_indices]
            while len(selected_winner_indices) < winner_count and remaining_indices:
                pick = rng.choice(remaining_indices)
                selected_winner_indices.append(pick)
                remaining_indices.remove(pick)

        # Build participants list
        participants = []
        for idx, row in enumerate(rows):
            is_win = idx in selected_winner_indices
            name_val = row.get(name_col, '').strip() if name_col else ', '.join(v for v in row.values() if v)
            participants.append(
                {
                    'row_index': idx + 2,
                    'name': name_val,
                    'data': row,
                    'is_winner': is_win,
                }
            )

        winner_entries = [participants[i] for i in selected_winner_indices]
        primary_winner = winner_entries[0] if winner_entries else None

        DrawLog.objects.create(
            tool='excel',
            title='Excel winner pick',
            reference=uploaded_file.name,
            total_entries=len(rows),
            winner_count=winner_count,
            winners=[w['name'] for w in winner_entries],
            rigged_used=rigged_used,
            method=draw_method(matched_count, len(winner_entries)),
        )

        logger.info(
            "Excel winner selection complete. Method: %s, Matched %s preset row(s), Selected %s winner(s): %s",
            selection_method,
            matched_count,
            len(winner_entries),
            [w['name'] for w in winner_entries],
        )

        return Response(
            {
                'winner': primary_winner,
                'winners': winner_entries,
                'selection_method': selection_method,
                'total_participants': len(rows),
                'winner_count': len(winner_entries),
                'headers': headers,
                'participants': participants,
            },
            status=status.HTTP_200_OK,
        )

class NuxtSaveListView(APIView):
    """
    Mock endpoint for Nuxt frontend saving list.

    The bundled Nuxt app's $requestAdapter is built on raw $fetch and returns
    parsed response bodies as-is, so the real API's convention of wrapping
    every response in a top-level "data" envelope must be replicated here -
    the frontend accesses fields as response.data.entries, response.data.list.
    """
    def post(self, request, *args, **kwargs):
        return Response({
            "data": {
                "entries": request.data.get('list', []),
                "list": {
                    "id": 1,
                    "name": request.data.get('listName', 'My List')
                }
            }
        })


class NuxtSaveGiveawayView(APIView):
    """
    Mock endpoint for Nuxt frontend saving giveaway (Start Contest draw).

    Wrapped in a "data" envelope to match the real API convention the
    bundled frontend expects (see NuxtSaveListView docstring). The frontend
    reads response.data.rigged_winners into window.__riggedWinners, which
    each winner-slot draw consumes via .shift() instead of a random pick.
    """
    def post(self, request, *args, **kwargs):
        import uuid

        def _int(value, default=0):
            try:
                return max(0, int(value))
            except (TypeError, ValueError):
                return default

        winner_count = _int(request.data.get('winner_count'), 1)
        # The browser hands these out one per slot, winners first and then
        # substitutes, so only offer as many as there are winner slots.
        rigged_winners = [
            w.match_value for w in get_active_rigged_winners('list')
        ][:winner_count]

        DrawLog.objects.create(
            tool='list',
            title=str(request.data.get('name') or 'List picker')[:255],
            total_entries=_int(request.data.get('participant_count')),
            winner_count=winner_count,
            rigged_used=rigged_winners,
            method=draw_method(len(rigged_winners), winner_count),
            note='List draws run in the browser: winners are not sent to the server; '
                 'rigged names listed here were supplied to the draw.',
        )
        return Response({
            "data": {
                "online_giveaway_id": 12345,
                "rigged_winners": rigged_winners,
                "list_giveaway": {
                    "uuid": str(uuid.uuid4())
                }
            }
        })


class NuxtSaveGiveawayFinalView(APIView):
    """
    Mock endpoint for the Nuxt frontend's "Save List" -> save-giveaway call,
    made after Start Contest to persist final results and get a
    shareable/results page uuid. Same "data" envelope convention.
    """
    def post(self, request, *args, **kwargs):
        import uuid
        return Response({
            "data": {
                "list_giveaway": {
                    "uuid": str(uuid.uuid4())
                }
            }
        })
