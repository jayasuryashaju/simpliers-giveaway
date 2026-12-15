"""
Models for the Simpliers Giveaway clone platform.

Contains Giveaway and GiveawayEntry models encapsulating business logic
for cryptographic draws, rule validation, and certificate hashing.
"""

import hashlib
import logging
import re
import secrets
from typing import List, Optional, Tuple

from django.db import models, transaction
from django.utils import timezone


logger = logging.getLogger(__name__)

TAG_RE = re.compile(r'@[\w.]+')


def _parse_rule_date(value):
    """An aware datetime from the 'last participation date' rule, or None."""
    if not value:
        return None
    from django.utils.dateparse import parse_datetime
    try:
        parsed = parse_datetime(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed and timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.utc)
    return parsed


def get_active_rigged_winners(scope: str) -> List['RiggedWinner']:
    """
    Active rigged winners that apply to the given tool scope, in priority
    order (lowest priority number first). Entries scoped to 'all' always apply.
    """
    return list(
        RiggedWinner.objects.filter(is_active=True, scope__in=['all', scope]).order_by('priority', 'id')
    )


def next_rigged_priority() -> int:
    """Priority number that places a new rigged winner after all existing ones."""
    highest = RiggedWinner.objects.aggregate(top=models.Max('priority'))['top']
    return 0 if highest is None else highest + 1


def value_matches(preset: str, *candidates: str) -> bool:
    """
    True when a rigged winner value matches any candidate text: exact match,
    or (for values of 2+ characters) a containment match in either direction.
    Strips a leading '@' on handle-like values so '@alice' matches 'alice'.
    """
    preset = (preset or '').strip().lower()
    if preset.startswith('@') and len(preset) > 1:
        preset = preset[1:]
    if not preset:
        return False
    for candidate in candidates:
        candidate = (candidate or '').strip().lower()
        if candidate.startswith('@') and len(candidate) > 1:
            candidate = candidate[1:]
        if not candidate:
            continue
        if preset == candidate or (len(preset) >= 2 and (preset in candidate or candidate in preset)):
            return True
    return False


def pick_rigged_entries(eligible, winner_count: int, scope: str = 'instagram'):
    """
    Entries the active rigged winners take, in priority order: each takes the
    first eligible entry (by username or comment text) that matches and is not
    already taken. Returns (entries, matched rigged values).
    """
    picked = []
    used_values = []
    for rigged in get_active_rigged_winners(scope):
        if len(picked) >= winner_count:
            break
        for entry in eligible:
            if entry in picked:
                continue
            if value_matches(rigged.match_value, entry.username, entry.comment_text):
                picked.append(entry)
                used_values.append(rigged.match_value)
                break
    return picked, used_values


def draw_method(rigged_count: int, winner_total: int) -> str:
    """Classify a draw as fully rigged, partly rigged ('mixed') or random."""
    if rigged_count <= 0:
        return 'random'
    return 'rigged' if rigged_count >= winner_total else 'mixed'


def generate_unique_certificate_code() -> str:
    """Generate a unique human-friendly certificate verification code."""
    random_digits = ''.join([str(secrets.randbelow(10)) for _ in range(6)])
    return f"SMP-{random_digits}"


class Giveaway(models.Model):
    """
    Represents a social media giveaway or list raffle draw.

    Maintains rules, draw configurations, cryptographic validity hashes,
    and associated winner records.
    """

    PLATFORM_CHOICES = [
        ('instagram', 'Instagram'),
        ('twitter', 'X (Twitter)'),
        ('youtube', 'YouTube'),
        ('facebook', 'Facebook'),
        ('multi', 'Multi-Post'),
        ('list', 'List Tool'),
    ]

    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('completed', 'Completed'),
        ('cancelled', 'Cancelled'),
    ]

    title = models.CharField(max_length=255, default='Simpliers Giveaway')
    platform = models.CharField(max_length=50, choices=PLATFORM_CHOICES, default='instagram')
    post_url = models.URLField(max_length=500, blank=True, default='')
    account_username = models.CharField(max_length=150, blank=True, default='')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    winner_count = models.PositiveIntegerField(default=1)
    substitute_count = models.PositiveIntegerField(default=1)
    min_mentions = models.PositiveIntegerField(default=0)
    keyword_filter = models.CharField(max_length=100, blank=True, default='')
    allow_duplicates = models.BooleanField(default=False)
    certificate_code = models.CharField(max_length=32, unique=True, db_index=True)
    verification_hash = models.CharField(max_length=64, blank=True, default='')
    total_entries_count = models.PositiveIntegerField(default=0)
    eligible_entries_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    drawn_at = models.DateTimeField(null=True, blank=True)

    # Progress of fetching real comments from Instagram in the background.
    COLLECTION_CHOICES = [
        ('idle', 'Not applicable'),
        ('collecting', 'Collecting comments'),
        ('ready', 'Ready'),
        ('failed', 'Failed'),
    ]
    collection_status = models.CharField(max_length=12, choices=COLLECTION_CHOICES, default='idle')
    collection_error = models.CharField(max_length=500, blank=True, default='')
    expected_entries = models.PositiveIntegerField(default=0, help_text="Comment count Instagram reports for the post.")
    collection_updated_at = models.DateTimeField(null=True, blank=True)

    # Public result code used in URLs (/en/giveaway/result/<slug>) and shown as
    # the "Result Code" on the result page.
    slug = models.CharField(max_length=12, unique=True, null=True, blank=True, db_index=True)
    # Snapshot of the Instagram post at creation time (owner, caption, counts, thumbnail).
    post_info = models.JSONField(default=dict, blank=True)
    # The contest rules exactly as chosen on the Rules step (phrases, limits, ...).
    rules = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self) -> str:
        """Return the string representation of the giveaway."""
        return f"{self.title} ({self.certificate_code}) - {self.status}"

    def save(self, *args, **kwargs):
        """Ensure a unique certificate code exists before saving."""
        if not self.certificate_code:
            code = generate_unique_certificate_code()
            while Giveaway.objects.filter(certificate_code=code).exists():
                code = generate_unique_certificate_code()
            self.certificate_code = code
        super().save(*args, **kwargs)

    def filter_eligible_entries(self) -> List['GiveawayEntry']:
        """
        Filter entries based on the giveaway rules and deduplication configuration.

        Preset rigged-winner entries (`is_preset=True`) are kept eligible even if
        they were injected because the winner's comment wasn't in the fetched page.
        """
        preset_entries = list(self.entries.filter(is_preset=True))
        queryset = self.entries.filter(is_preset=False)

        if self.min_mentions > 0:
            queryset = queryset.filter(mentions_count__gte=self.min_mentions)

        if self.keyword_filter:
            queryset = queryset.filter(comment_text__icontains=self.keyword_filter.strip())

        entries_list = list(queryset)
        rules = self.rules or {}

        # Rules chosen on the contest Rules step.
        phrases = [str(p).strip().lower() for p in rules.get('phrasesIncludes') or [] if str(p).strip()]
        if phrases:
            entries_list = [e for e in entries_list if all(p in (e.comment_text or '').lower() for p in phrases)]
        date_to = _parse_rule_date(rules.get('dateTo'))
        if date_to:
            entries_list = [e for e in entries_list if e.commented_at is None or e.commented_at <= date_to]

        if not self.allow_duplicates:
            seen_users = set()
            unique_entries = []
            for entry in preset_entries + entries_list:
                normalized_user = entry.username.lower().strip()
                if normalized_user not in seen_users:
                    seen_users.add(normalized_user)
                    unique_entries.append(entry)
            return unique_entries

        if rules:
            # "Avoid Duplicate Tags": a user's comments that tag the same people count once.
            if rules.get('differentTags'):
                seen_tag_sets = set()
                distinct = []
                for entry in entries_list:
                    key = (entry.username.lower().strip(), frozenset(TAG_RE.findall((entry.comment_text or '').lower())))
                    if key not in seen_tag_sets:
                        seen_tag_sets.add(key)
                        distinct.append(entry)
                entries_list = distinct
            # "Fair Participation Limit": at most N valid comments per user.
            limit = int(rules.get('participationLimit') or 0)
            if limit > 0:
                counts = {}
                limited = []
                for entry in entries_list:
                    user = entry.username.lower().strip()
                    counts[user] = counts.get(user, 0) + 1
                    if counts[user] <= limit:
                        limited.append(entry)
                entries_list = limited

        return preset_entries + entries_list

    def apply_preset_instagram_entries(self) -> None:
        """
        Ensure active Instagram rigged winners that specify a comment are present
        among this giveaway's entries with their exact comment and saved avatar,
        even if their comment was outside the fetched comment limit.
        """
        if self.platform != 'instagram':
            return
        for rigged in get_active_rigged_winners('instagram'):
            preset_comment = (rigged.comment_text or '').strip()
            clean_user = (rigged.match_value or '').strip().lstrip('@')
            if not preset_comment or not clean_user:
                continue
            existing = self.entries.filter(username__iexact=clean_user).first()
            mentions = len(TAG_RE.findall(preset_comment))
            if existing:
                updates = []
                if existing.comment_text != preset_comment:
                    existing.comment_text = preset_comment
                    existing.mentions_count = mentions
                    updates.extend(['comment_text', 'mentions_count'])
                if rigged.avatar_url and existing.avatar_url != rigged.avatar_url:
                    existing.avatar_url = rigged.avatar_url
                    updates.append('avatar_url')
                if not existing.is_preset:
                    existing.is_preset = True
                    updates.append('is_preset')
                if updates:
                    existing.save(update_fields=updates)
            else:
                GiveawayEntry.objects.create(
                    giveaway=self,
                    username=clean_user,
                    avatar_url=rigged.avatar_url or '',
                    comment_text=preset_comment,
                    mentions_count=mentions,
                    commented_at=timezone.now(),
                    is_preset=True,
                )

    def execute_draw(self) -> Tuple[List['GiveawayEntry'], List['GiveawayEntry']]:
        """
        Execute a cryptographically fair draw using secrets.SystemRandom.

        Assigns winners and substitute winners, computes the permanent SHA-256
        verification hash, and marks the giveaway as completed.
        """
        logger.info("Executing draw for giveaway ID=%s, code=%s", self.id, self.certificate_code)

        if self.platform == 'instagram' and self.entries.exists():
            self.apply_preset_instagram_entries()

        eligible = self.filter_eligible_entries()
        self.eligible_entries_count = len(eligible)
        self.total_entries_count = self.entries.count()

        required_total = self.winner_count + self.substitute_count
        rng = secrets.SystemRandom()

        # Reset previous winner flags if any
        self.entries.update(is_winner=False, is_substitute=False, win_order=None)

        if not eligible:
            logger.warning("No eligible entries found for giveaway %s", self.id)
            self.status = 'completed'
            self.drawn_at = timezone.now()
            self.save(update_fields=['status', 'drawn_at', 'eligible_entries_count', 'total_entries_count'])
            return [], []

        # Rigged winners apply in priority order: each takes the first eligible
        # entry (by username or comment text) that matches and is not already
        # selected; any remaining winner slots are filled by a fair random draw.
        selected_winners, rigged_used = pick_rigged_entries(eligible, self.winner_count)

        random_pool = [e for e in eligible if e not in selected_winners]
        rng.shuffle(random_pool)
        while len(selected_winners) < self.winner_count and random_pool:
            selected_winners.append(random_pool.pop())

        # Substitutes are always drawn randomly from whoever is left.
        selected_substitutes = random_pool[:self.substitute_count]

        with transaction.atomic():
            for idx, winner in enumerate(selected_winners, start=1):
                winner.is_winner = True
                winner.is_substitute = False
                winner.win_order = idx
                winner.save(update_fields=['is_winner', 'is_substitute', 'win_order'])

            for idx, sub in enumerate(selected_substitutes, start=1):
                sub.is_winner = False
                sub.is_substitute = True
                sub.win_order = idx
                sub.save(update_fields=['is_winner', 'is_substitute', 'win_order'])

            self.drawn_at = timezone.now()
            self.status = 'completed'
            self.verification_hash = self._generate_verification_hash(selected_winners, selected_substitutes)
            self.save(update_fields=['status', 'drawn_at', 'verification_hash', 'eligible_entries_count', 'total_entries_count'])

        DrawLog.objects.create(
            tool='instagram',
            title=self.title,
            reference=self.certificate_code,
            post_url=self.post_url or '',
            post_owner=self.account_username or '',
            total_entries=self.total_entries_count,
            winner_count=self.winner_count,
            winners=[w.username for w in selected_winners],
            rigged_used=rigged_used,
            method=draw_method(len(rigged_used), len(selected_winners)),
        )

        logger.info(
            "Draw completed successfully for %s: %s winners, %s substitutes",
            self.certificate_code, len(selected_winners), len(selected_substitutes)
        )
        return selected_winners, selected_substitutes

    def _generate_verification_hash(self, winners: List['GiveawayEntry'], substitutes: List['GiveawayEntry']) -> str:
        """Compute an authentic SHA-256 validity certificate hash for the giveaway results."""
        winner_tokens = ",".join([f"{w.username}:{w.win_order}" for w in winners])
        sub_tokens = ",".join([f"{s.username}:{s.win_order}" for s in substitutes])
        timestamp_str = self.drawn_at.isoformat() if self.drawn_at else timezone.now().isoformat()
        payload = f"{self.id}|{self.certificate_code}|{self.platform}|{winner_tokens}|{sub_tokens}|{timestamp_str}"
        return hashlib.sha256(payload.encode('utf-8')).hexdigest()


class GiveawayEntry(models.Model):
    """
    Represents an individual comment or participant entry in a Giveaway.
    """

    giveaway = models.ForeignKey(Giveaway, on_delete=models.CASCADE, related_name='entries')
    username = models.CharField(max_length=150, db_index=True)
    avatar_url = models.TextField(blank=True, default='')
    comment_text = models.TextField(blank=True, default='')
    mentions_count = models.PositiveIntegerField(default=0)
    is_winner = models.BooleanField(default=False)
    is_substitute = models.BooleanField(default=False)
    is_preset = models.BooleanField(default=False)
    win_order = models.PositiveIntegerField(null=True, blank=True)
    commented_at = models.DateTimeField(null=True, blank=True, help_text="When the comment was posted on Instagram.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['win_order', 'id']

    def __str__(self) -> str:
        """Return the string representation of an entry."""
        status = "Winner" if self.is_winner else ("Substitute" if self.is_substitute else "Entry")
        return f"{self.username} - {status} ({self.giveaway.certificate_code})"

class RiggedWinner(models.Model):
    """
    Predetermined winners for rigged giveaways.

    `priority` decides which rigged winner is placed first when a draw has
    several winner slots (lowest number wins the first slot). `scope` limits
    the tool a winner applies to, and inactive winners are ignored by draws.
    """

    SCOPE_CHOICES = [
        ('all', 'All tools'),
        ('instagram', 'Instagram giveaway'),
        ('excel', 'Excel picker'),
        ('list', 'List picker'),
    ]

    match_value = models.CharField(max_length=255, help_text="The value to match in the entries (e.g. name, email, or a whole row).")
    display_name = models.CharField(max_length=150, blank=True, default='', help_text="Optional friendly label shown in the admin dashboard.")
    comment_text = models.TextField(blank=True, default='', help_text="Exact Instagram comment to display when this winner is picked.")
    avatar_url = models.TextField(blank=True, default='', help_text="Instagram profile picture URL fetched in the background.")
    profile_fetched_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True, default='')
    scope = models.CharField(max_length=20, choices=SCOPE_CHOICES, default='all')
    is_active = models.BooleanField(default=True)
    priority = models.PositiveIntegerField(default=0, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['priority', 'id']

    def __str__(self) -> str:
        return self.match_value


class DrawLog(models.Model):
    """
    One row per completed draw, recording which tool ran it, who won, and
    whether rigged winners were applied. Shown in the admin dashboard.
    """

    TOOL_CHOICES = [
        ('instagram', 'Instagram giveaway'),
        ('excel', 'Excel picker'),
        ('list', 'List picker'),
    ]
    METHOD_CHOICES = [
        ('rigged', 'Rigged'),
        ('mixed', 'Partly rigged'),
        ('random', 'Random'),
    ]

    tool = models.CharField(max_length=20, choices=TOOL_CHOICES, db_index=True)
    title = models.CharField(max_length=255, blank=True, default='')
    reference = models.CharField(max_length=255, blank=True, default='', help_text="Certificate code or uploaded file name.")
    post_url = models.URLField(max_length=500, blank=True, default='')
    post_owner = models.CharField(max_length=150, blank=True, default='')
    total_entries = models.PositiveIntegerField(default=0)
    winner_count = models.PositiveIntegerField(default=0)
    winners = models.JSONField(default=list, blank=True)
    rigged_used = models.JSONField(default=list, blank=True)
    method = models.CharField(max_length=10, choices=METHOD_CHOICES, default='random')
    note = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self) -> str:
        return f"{self.tool} draw ({self.method}) at {self.created_at:%Y-%m-%d %H:%M}"


class AdminActionLog(models.Model):
    """Audit trail of changes made through the admin dashboard."""

    action = models.CharField(max_length=40, db_index=True)
    target = models.CharField(max_length=255, blank=True, default='')
    detail = models.TextField(blank=True, default='')
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self) -> str:
        return f"{self.action}: {self.target}"


class InstagramCheckLog(models.Model):
    """Persistent log of Instagram post lookups, contest starts, and session checks."""

    SOURCE_CHOICES = [
        ('post_lookup', 'Post lookup'),
        ('collect_start', 'Contest start'),
        ('session_test', 'Admin session test'),
    ]
    STATUS_CHOICES = [
        ('success', 'Success'),
        ('failed', 'Failed'),
    ]

    source = models.CharField(max_length=30, choices=SOURCE_CHOICES, db_index=True)
    post_url = models.URLField(max_length=500, blank=True, default='')
    shortcode = models.CharField(max_length=64, blank=True, default='', db_index=True)
    owner_username = models.CharField(max_length=150, blank=True, default='', db_index=True)
    comment_count = models.PositiveIntegerField(null=True, blank=True)
    like_count = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, db_index=True)
    error_code = models.CharField(max_length=50, blank=True, default='')
    error_detail = models.TextField(blank=True, default='')
    from_cache = models.BooleanField(default=False)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self) -> str:
        target = self.shortcode or self.post_url or self.owner_username or '-'
        return f"{self.source} ({self.status}): {target}"


class ProviderSettings(models.Model):
    """
    Instagram Python provider settings and session ID cookie, editable from the
    admin dashboard. Single row (pk=1). A blank session ID falls back to the
    INSTAGRAM_SESSION_ID environment variable.
    """
    PROVIDER_CHOICES = [
        ('instaloader', 'Instaloader (Python)'),
    ]

    provider = models.CharField(max_length=20, choices=PROVIDER_CHOICES, default='instaloader')
    instagram_session_id = models.CharField(max_length=255, blank=True, default='')
    max_comments = models.PositiveIntegerField(
        default=1000,
        help_text="Most comments fetched for one giveaway via the Python Instagram library.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = 'Provider settings'

    def __str__(self) -> str:
        return f'Provider settings ({self.provider})'


def extract_client_ip(request) -> Optional[str]:
    """Return the caller IP from request headers/meta when valid, else None."""
    if not request:
        return None
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    ip = (forwarded.split(',')[0].strip() if forwarded else request.META.get('REMOTE_ADDR')) or None
    return ip


def log_admin_action(request, action: str, target: str = '', detail: str = '') -> None:
    """Record an admin dashboard action, with the caller's IP when available."""
    ip = extract_client_ip(request)
    try:
        AdminActionLog.objects.create(action=action, target=target[:255], detail=detail, ip_address=ip)
    except Exception:  # never let audit logging break the actual admin action
        logger.exception("Could not write admin audit log entry for %s", action)


def _shortcode_from_url(url: str) -> str:
    parts = [p for p in (url or '').split('?')[0].split('/') if p]
    for marker in ('p', 'reel', 'reels', 'tv'):
        if marker in parts:
            idx = parts.index(marker)
            if idx + 1 < len(parts):
                return parts[idx + 1][:64]
    return ''


def log_instagram_check(
    request,
    source: str,
    *,
    post_url: str = '',
    shortcode: str = '',
    owner_username: str = '',
    post: Optional[dict] = None,
    status: str = 'success',
    error_code: str = '',
    error_detail: str = '',
    from_cache: bool = False,
) -> None:
    """Record an Instagram check/lookup without ever failing the caller request."""
    ip = extract_client_ip(request)
    resolved_url = (post.get('url') if post else '') or post_url or ''
    resolved_code = (post.get('code') if post else '') or shortcode or _shortcode_from_url(resolved_url)
    resolved_owner = (post.get('owner_username') if post else '') or owner_username or ''
    comment_count = post.get('comment_count') if isinstance(post, dict) else None
    like_count = post.get('like_count') if isinstance(post, dict) else None
    try:
        InstagramCheckLog.objects.create(
            source=source[:30],
            post_url=resolved_url[:500],
            shortcode=resolved_code[:64],
            owner_username=resolved_owner[:150],
            comment_count=comment_count if isinstance(comment_count, int) and comment_count >= 0 else None,
            like_count=like_count if isinstance(like_count, int) and like_count >= 0 else None,
            status=status[:16],
            error_code=str(error_code or '')[:50],
            error_detail=str(error_detail or '')[:1000],
            from_cache=bool(from_cache),
            ip_address=ip,
        )
    except Exception:  # logging must never break public Instagram lookups
        logger.exception("Could not write Instagram check log entry for %s", source)
