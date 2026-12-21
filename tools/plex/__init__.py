"""
tools/plex - AI Tool definitions and handlers for Plex music, movie, and TV show status,
library search, watch history, album/artist/video details, audio playlists, ratings,
metadata modification, and community music suggestions.
"""

from tools.plex.admin_handlers import (
    handle_manage_plex_playlist,
    handle_match_plex_media,
    handle_update_plex_metadata,
)
from tools.plex.common import format_duration_mmss
from tools.plex.declarations import (
    ADD_MUSIC_SUGGESTION_TOOL,
    BROWSE_PLEX_DIRECTORY_TOOL,
    DELETE_MUSIC_SUGGESTION_TOOL,
    GET_MUSIC_SUGGESTIONS_TOOL,
    GET_PLEX_ALBUM_DETAILS_TOOL,
    GET_PLEX_ARTIST_DETAILS_TOOL,
    GET_PLEX_LIBRARY_STATS_TOOL,
    GET_PLEX_SONIC_SIMILAR_TOOL,
    GET_PLEX_STATUS_TOOL,
    GET_PLEX_VIDEO_DETAILS_TOOL,
    GET_PLEX_VIDEO_LIBRARY_STATS_TOOL,
    GET_PLEX_WATCH_HISTORY_TOOL,
    MANAGE_PLEX_PLAYLIST_TOOL,
    MATCH_PLEX_MEDIA_TOOL,
    RATE_PLEX_MUSIC_TOOL,
    SEARCH_PLEX_MUSIC_TOOL,
    SEARCH_PLEX_VIDEO_TOOL,
    UPDATE_PLEX_METADATA_TOOL,
)
from tools.plex.music_handlers import (
    handle_browse_plex_directory,
    handle_get_plex_album_details,
    handle_get_plex_artist_details,
    handle_get_plex_library_stats,
    handle_get_plex_sonic_similar,
    handle_rate_plex_music,
    handle_search_plex_music,
)
from tools.plex.suggestion_handlers import (
    handle_add_music_suggestion,
    handle_delete_music_suggestion,
    handle_get_music_suggestions,
)
from tools.plex.video_handlers import (
    handle_get_plex_status,
    handle_get_plex_video_details,
    handle_get_plex_video_library_stats,
    handle_get_plex_watch_history,
    handle_search_plex_video,
)

__all__ = [
    # Declarations (18)
    "GET_PLEX_STATUS_TOOL",
    "GET_PLEX_WATCH_HISTORY_TOOL",
    "SEARCH_PLEX_VIDEO_TOOL",
    "GET_PLEX_VIDEO_DETAILS_TOOL",
    "GET_PLEX_VIDEO_LIBRARY_STATS_TOOL",
    "SEARCH_PLEX_MUSIC_TOOL",
    "GET_PLEX_ALBUM_DETAILS_TOOL",
    "GET_PLEX_ARTIST_DETAILS_TOOL",
    "GET_PLEX_LIBRARY_STATS_TOOL",
    "BROWSE_PLEX_DIRECTORY_TOOL",
    "MANAGE_PLEX_PLAYLIST_TOOL",
    "UPDATE_PLEX_METADATA_TOOL",
    "MATCH_PLEX_MEDIA_TOOL",
    "RATE_PLEX_MUSIC_TOOL",
    "GET_PLEX_SONIC_SIMILAR_TOOL",
    "GET_MUSIC_SUGGESTIONS_TOOL",
    "ADD_MUSIC_SUGGESTION_TOOL",
    "DELETE_MUSIC_SUGGESTION_TOOL",
    # Handlers (18)
    "handle_get_plex_status",
    "handle_get_plex_watch_history",
    "handle_search_plex_video",
    "handle_get_plex_video_details",
    "handle_get_plex_video_library_stats",
    "handle_search_plex_music",
    "handle_get_plex_album_details",
    "handle_get_plex_artist_details",
    "handle_get_plex_library_stats",
    "handle_browse_plex_directory",
    "handle_manage_plex_playlist",
    "handle_update_plex_metadata",
    "handle_match_plex_media",
    "handle_rate_plex_music",
    "handle_get_plex_sonic_similar",
    "handle_get_music_suggestions",
    "handle_add_music_suggestion",
    "handle_delete_music_suggestion",
    # Helpers
    "format_duration_mmss",
]
