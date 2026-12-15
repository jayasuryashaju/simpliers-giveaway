from django.contrib import admin

from .models import AdminActionLog, DrawLog, Giveaway, GiveawayEntry, InstagramCheckLog, RiggedWinner

@admin.register(Giveaway)
class GiveawayAdmin(admin.ModelAdmin):
    list_display = ('title', 'platform', 'status', 'created_at')
    search_fields = ('title', 'certificate_code')

@admin.register(GiveawayEntry)
class GiveawayEntryAdmin(admin.ModelAdmin):
    list_display = ('username', 'is_winner', 'is_substitute', 'giveaway')
    search_fields = ('username', 'comment_text')

@admin.register(RiggedWinner)
class RiggedWinnerAdmin(admin.ModelAdmin):
    list_display = ('match_value', 'display_name', 'scope', 'is_active', 'priority', 'created_at')
    list_filter = ('scope', 'is_active')
    search_fields = ('match_value', 'display_name')


@admin.register(DrawLog)
class DrawLogAdmin(admin.ModelAdmin):
    list_display = ('tool', 'title', 'method', 'winner_count', 'total_entries', 'created_at')
    list_filter = ('tool', 'method')


@admin.register(AdminActionLog)
class AdminActionLogAdmin(admin.ModelAdmin):
    list_display = ('action', 'target', 'ip_address', 'created_at')
    list_filter = ('action',)


@admin.register(InstagramCheckLog)
class InstagramCheckLogAdmin(admin.ModelAdmin):
    list_display = ('source', 'shortcode', 'owner_username', 'status', 'from_cache', 'created_at')
    list_filter = ('source', 'status', 'from_cache')
    search_fields = ('post_url', 'shortcode', 'owner_username', 'error_detail')
