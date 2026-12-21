"""Gemini FunctionDeclaration schemas for Plex AI tools."""

from google.genai import types

GET_PLEX_STATUS_TOOL = types.FunctionDeclaration(
    name="get_plex_status",
    description=(
        "Checks the current Plex playback status for music, movies, and TV shows (Now Playing / Now Watching), "
        "including whether anything is actively streaming, paused, or idle, along with title, artist/show/episode, "
        "album/year, audio or video quality, player device, playback progress, and optionally recent listening/watch history."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "include_history": types.Schema(
                type=types.Type.BOOLEAN,
                description="If true, also includes recently played tracks, top rotation albums, On Deck / Continue Watching, and recently watched videos.",
            ),
            "media_type": types.Schema(
                type=types.Type.STRING,
                description="Filter status check by media domain: 'all' (default), 'music', or 'video'.",
                enum=["all", "music", "video"],
            ),
        },
    ),
)

GET_PLEX_WATCH_HISTORY_TOOL = types.FunctionDeclaration(
    name="get_plex_watch_history",
    description=(
        "Retrieves Plex movie and TV show watch history, active video playback session, "
        "and On Deck / Continue Watching queue."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "media_type": types.Schema(
                type=types.Type.STRING,
                description="Filter watch history by media type: 'all' (default), 'movie', 'show', or 'episode'.",
                enum=["all", "movie", "show", "episode"],
            ),
            "limit": types.Schema(
                type=types.Type.INTEGER,
                description="Maximum number of recently watched items to return (default 15).",
            ),
            "include_on_deck": types.Schema(
                type=types.Type.BOOLEAN,
                description="Whether to include On Deck / Continue Watching items (defaults to true).",
            ),
        },
    ),
)

SEARCH_PLEX_VIDEO_TOOL = types.FunctionDeclaration(
    name="search_plex_video",
    description=(
        "Searches the user's Plex movie and TV show libraries for movies, shows, seasons, or episodes matching a query. "
        "Returns rating keys, titles, episode codes, years, watched status, video quality, and file paths."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "query": types.Schema(
                type=types.Type.STRING,
                description="Search keyword (movie title, TV show name, season, or episode title).",
            ),
            "media_type": types.Schema(
                type=types.Type.STRING,
                description="Filter results by media type: 'all' (default), 'movie', 'show', 'season', or 'episode'.",
                enum=["all", "movie", "show", "season", "episode"],
            ),
            "limit": types.Schema(
                type=types.Type.INTEGER,
                description="Maximum number of results to return (default 10).",
            ),
        },
        required=["query"],
    ),
)

GET_PLEX_VIDEO_DETAILS_TOOL = types.FunctionDeclaration(
    name="get_plex_video_details",
    description=(
        "Retrieves detailed metadata for a movie, TV show, season, or episode from Plex, including "
        "release year, content rating, studio, runtime, video quality, ratings, genres, directors, cast, "
        "watched status, summary, season breakdown (for shows), and episode list (for seasons)."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "query_or_id": types.Schema(
                type=types.Type.STRING,
                description="The Plex ratingKey (e.g. '12345') or title to search for.",
            ),
            "media_type": types.Schema(
                type=types.Type.STRING,
                description="Optional media type hint: 'all' (default), 'movie', 'show', 'season', or 'episode'.",
                enum=["all", "movie", "show", "season", "episode"],
            ),
        },
        required=["query_or_id"],
    ),
)

GET_PLEX_VIDEO_LIBRARY_STATS_TOOL = types.FunctionDeclaration(
    name="get_plex_video_library_stats",
    description=(
        "Returns summary statistics for the user's Plex movie and TV show libraries, including library names, "
        "total and watched counts for movies/shows/episodes, storage locations, top genres, most watched titles, "
        "and recently added movies, shows, and episodes."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "include_recent": types.Schema(
                type=types.Type.BOOLEAN,
                description="Whether to include recently added movies, shows, and episodes (defaults to true).",
            ),
        },
    ),
)

SEARCH_PLEX_MUSIC_TOOL = types.FunctionDeclaration(
    name="search_plex_music",
    description=(
        "Searches the user's Plex music library for songs (tracks), albums, or artists matching a query. "
        "Returns rating keys, title, artist, album, duration, audio quality (e.g. FLAC 24-bit/96kHz), "
        "and play counts."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "query": types.Schema(
                type=types.Type.STRING,
                description="Search keyword (track title, album name, or artist name).",
            ),
            "media_type": types.Schema(
                type=types.Type.STRING,
                description="Filter results by media type: 'all', 'track', 'album', or 'artist'. Defaults to 'all'.",
                enum=["all", "track", "album", "artist"],
            ),
            "limit": types.Schema(
                type=types.Type.INTEGER,
                description="Maximum number of results to return (default 10, max 25).",
            ),
        },
        required=["query"],
    ),
)

GET_PLEX_ALBUM_DETAILS_TOOL = types.FunctionDeclaration(
    name="get_plex_album_details",
    description=(
        "Retrieves detailed information about an album from Plex, including its release year, "
        "studio, genre tags, overall audio quality (e.g. FLAC 24-bit), streaming links (YouTube Music / Qobuz), "
        "and the full numbered tracklist with individual track durations and play counts. "
        "Accepts either an album ratingKey or album title."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "query_or_id": types.Schema(
                type=types.Type.STRING,
                description="The Plex album ratingKey (e.g. '12345') or the album title to search for.",
            ),
        },
        required=["query_or_id"],
    ),
)

GET_PLEX_ARTIST_DETAILS_TOOL = types.FunctionDeclaration(
    name="get_plex_artist_details",
    description=(
        "Retrieves an artist profile from Plex, including biography summary, genres, countries, "
        "total library plays, owned discography (albums in Plex with release years), top tracks, "
        "and streaming links. Accepts either an artist ratingKey or artist name."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "query_or_id": types.Schema(
                type=types.Type.STRING,
                description="The Plex artist ratingKey (e.g. '12345') or the artist name to search for.",
            ),
        },
        required=["query_or_id"],
    ),
)

GET_PLEX_LIBRARY_STATS_TOOL = types.FunctionDeclaration(
    name="get_plex_library_stats",
    description=(
        "Returns summary statistics for the user's Plex music library, including total artist, album, "
        "and track counts, top most played artists, top genres, and recently added albums."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "include_recent": types.Schema(
                type=types.Type.BOOLEAN,
                description="Whether to include recently added albums (defaults to true).",
            ),
        },
    ),
)

BROWSE_PLEX_DIRECTORY_TOOL = types.FunctionDeclaration(
    name="browse_plex_directory",
    description=(
        "Browses and inspects the underlying file directory and folder structure of the Plex music library on the server's storage. "
        "Can list root storage locations, navigate subdirectories, list audio files inside directories, "
        "or inspect the folder and file paths for a specific album or artist."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "folder_key": types.Schema(
                type=types.Type.STRING,
                description="Plex folder key/ID to browse into (leave blank to start from library root).",
            ),
            "path_or_query": types.Schema(
                type=types.Type.STRING,
                description="Optional folder name, album title, artist name, or search filter to find specific directories or files.",
            ),
            "limit": types.Schema(
                type=types.Type.INTEGER,
                description="Maximum number of directories or files to return (default 30, max 60).",
            ),
        },
    ),
)

MANAGE_PLEX_PLAYLIST_TOOL = types.FunctionDeclaration(
    name="manage_plex_playlist",
    description=(
        "Manages audio playlists on Plex Media Server. Actions: "
        "'list' (view all playlists), 'view' (inspect tracks in a playlist), "
        "'create' (create a new playlist), 'add' (append tracks to a playlist), "
        "'edit' (update playlist title or summary), "
        "or 'delete' (delete a playlist). Creating, adding, editing, and deleting require bot owner authorization."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "action": types.Schema(
                type=types.Type.STRING,
                description="Action to perform: 'list', 'view', 'create', 'add', 'edit', or 'delete'.",
                enum=["list", "view", "create", "add", "edit", "delete"],
            ),
            "playlist_id": types.Schema(
                type=types.Type.STRING,
                description="The Plex playlist ratingKey or title (required for 'view', 'add', 'edit', 'delete').",
            ),
            "title": types.Schema(
                type=types.Type.STRING,
                description="Title for the new playlist (required for 'create') or updated title (for 'edit').",
            ),
            "summary": types.Schema(
                type=types.Type.STRING,
                description="Optional description/summary for the playlist (for 'edit').",
            ),
            "track_keys": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of track ratingKeys to add to the playlist (for 'create' or 'add').",
            ),
            "track_queries": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of track titles/names to search and add to the playlist (alternative to track_keys).",
            ),
        },
        required=["action"],
    ),
)

UPDATE_PLEX_METADATA_TOOL = types.FunctionDeclaration(
    name="update_plex_metadata",
    description=(
        "Modifies metadata, tags, artwork (cover/poster or background art), field locks, or triggers a metadata refresh "
        "for content on the Plex Media Server (tracks, albums, artists, playlists, movies, TV shows, seasons, or episodes). "
        "Can target an item by ratingKey, title/search query, or the currently playing item (if query_or_id is omitted). "
        "Also supports uploading an image attached to the Discord message as custom cover/poster or backdrop art. "
        "Requires bot owner or Plex admin authorization."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "query_or_id": types.Schema(
                type=types.Type.STRING,
                description=(
                    "The Plex ratingKey (e.g. '12345' or '#12345') or title/name of the item to modify. "
                    "If omitted (or 'now_playing'), targets the currently playing track (or its album/artist when media_type is 'album'/'artist')."
                ),
            ),
            "media_type": types.Schema(
                type=types.Type.STRING,
                description=(
                    "Media type of the target item: 'track', 'album', 'artist', 'playlist', 'movie', 'show', 'season', 'episode', or 'all'. "
                    "Defaults to 'all' (or 'track' when targeting now playing)."
                ),
                enum=["all", "track", "album", "artist", "playlist", "movie", "show", "season", "episode"],
            ),
            "artist_filter": types.Schema(
                type=types.Type.STRING,
                description="Optional artist name to disambiguate when searching for a track or album by title.",
            ),
            "album_filter": types.Schema(
                type=types.Type.STRING,
                description="Optional album title to disambiguate when searching for a track by title.",
            ),
            "title": types.Schema(
                type=types.Type.STRING,
                description="New title for the track, album, artist, playlist, movie, show, or episode.",
            ),
            "sort_title": types.Schema(
                type=types.Type.STRING,
                description="New sort title (titleSort) for alphabetical ordering in Plex.",
            ),
            "original_title": types.Schema(
                type=types.Type.STRING,
                description="New original title (originalTitle). For music tracks, Plex uses originalTitle as the track artist.",
            ),
            "artist": types.Schema(
                type=types.Type.STRING,
                description="New artist name (track artist for tracks, album artist for albums, or artist title).",
            ),
            "album_artist": types.Schema(
                type=types.Type.STRING,
                description="New album artist name.",
            ),
            "album": types.Schema(
                type=types.Type.STRING,
                description="New album title.",
            ),
            "summary": types.Schema(
                type=types.Type.STRING,
                description="New summary, biography, description, or review text.",
            ),
            "tagline": types.Schema(
                type=types.Type.STRING,
                description="New tagline.",
            ),
            "year": types.Schema(
                type=types.Type.INTEGER,
                description="New release year (e.g. 1984).",
            ),
            "release_date": types.Schema(
                type=types.Type.STRING,
                description="New release / originally available date in YYYY-MM-DD format.",
            ),
            "studio": types.Schema(
                type=types.Type.STRING,
                description="New studio or record label name.",
            ),
            "track_number": types.Schema(
                type=types.Type.INTEGER,
                description="New track number (or episode/season index).",
            ),
            "disc_number": types.Schema(
                type=types.Type.INTEGER,
                description="New disc number (or parent season index).",
            ),
            "content_rating": types.Schema(
                type=types.Type.STRING,
                description="New content rating (e.g. 'Explicit', 'PG-13', 'R').",
            ),
            "user_rating": types.Schema(
                type=types.Type.NUMBER,
                description="New user star rating from 0 to 5 stars (0 clears rating).",
            ),
            "genres": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of genre tags to add (or set if replace_tags is true).",
            ),
            "remove_genres": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of genre tags to remove.",
            ),
            "styles": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of style tags to add (or set if replace_tags is true).",
            ),
            "remove_styles": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of style tags to remove.",
            ),
            "moods": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of mood tags to add (or set if replace_tags is true).",
            ),
            "remove_moods": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of mood tags to remove.",
            ),
            "collections": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of collection tags to add (or set if replace_tags is true).",
            ),
            "remove_collections": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of collection tags to remove.",
            ),
            "labels": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of sharing/filter label tags to add (or set if replace_tags is true).",
            ),
            "remove_labels": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of label tags to remove.",
            ),
            "countries": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of country tags to add (or set if replace_tags is true).",
            ),
            "remove_countries": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of country tags to remove.",
            ),
            "similar_artists": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of similar artist tags to add (or set if replace_tags is true).",
            ),
            "remove_similar_artists": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of similar artist tags to remove.",
            ),
            "directors": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of director tags to add (for movies/episodes/music videos).",
            ),
            "remove_directors": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of director tags to remove.",
            ),
            "writers": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of writer tags to add.",
            ),
            "remove_writers": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of writer tags to remove.",
            ),
            "producers": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of producer tags to add.",
            ),
            "remove_producers": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="List of producer tags to remove.",
            ),
            "replace_tags": types.Schema(
                type=types.Type.BOOLEAN,
                description="If true, provided tag lists (e.g. genres) overwrite existing tags in that category instead of merging.",
            ),
            "poster_url": types.Schema(
                type=types.Type.STRING,
                description="Direct http/https image URL to set as the item's cover art / poster / avatar.",
            ),
            "background_art_url": types.Schema(
                type=types.Type.STRING,
                description="Direct http/https image URL to set as the item's background art / backdrop.",
            ),
            "use_attached_image": types.Schema(
                type=types.Type.BOOLEAN,
                description="If true, uploads an image attached to the current or replied Discord message as artwork.",
            ),
            "artwork_target": types.Schema(
                type=types.Type.STRING,
                description="When use_attached_image is true, whether to set it as 'poster' (cover/avatar, default) or 'art' (background/backdrop).",
                enum=["poster", "art"],
            ),
            "lock_fields": types.Schema(
                type=types.Type.BOOLEAN,
                description="Whether to lock modified fields on Plex so future scans do not overwrite them (defaults to true).",
            ),
            "unlock_fields": types.Schema(
                type=types.Type.ARRAY,
                items=types.Schema(type=types.Type.STRING),
                description="Optional list of field names to unlock (e.g. ['title', 'summary', 'genres', 'poster']).",
            ),
            "refresh_metadata": types.Schema(
                type=types.Type.BOOLEAN,
                description="If true, triggers a Plex metadata refresh on the item.",
            ),
            "match_guid": types.Schema(
                type=types.Type.STRING,
                description="Optional metadata agent GUID (e.g. 'plex://album/...', 'mbid://...') to associate/Fix Match the item with.",
            ),
            "match_name": types.Schema(
                type=types.Type.STRING,
                description="Optional title/name override when applying a metadata agent match.",
            ),
            "match_year": types.Schema(
                type=types.Type.INTEGER,
                description="Optional release year override when searching or applying a metadata agent match.",
            ),
            "match_agent": types.Schema(
                type=types.Type.STRING,
                description="Optional metadata agent identifier or alias (e.g. 'plex_music', 'musicbrainz', 'lastfm', 'plex_movie', 'tmdb', 'imdb', 'tvdb', 'plex_series').",
            ),
            "match_language": types.Schema(
                type=types.Type.STRING,
                description="Optional language code (e.g. 'en-US', 'ja-JP') when querying metadata agent matches.",
            ),
            "auto_match": types.Schema(
                type=types.Type.BOOLEAN,
                description="If true, automatically searches the Plex metadata agent and binds the item to the best match.",
            ),
            "unmatch": types.Schema(
                type=types.Type.BOOLEAN,
                description="If true, removes/strips the current metadata agent association from the item.",
            ),
        },
    ),
)

MATCH_PLEX_MEDIA_TOOL = types.FunctionDeclaration(
    name="match_plex_media",
    description=(
        "Manages Plex 'Fix Match' / Metadata Agent Association for library content (albums, artists, tracks, movies, TV shows). "
        "Actions: "
        "'search' (query metadata agents for candidate matches with confidence scores and GUIDs), "
        "'match' (apply a specific match by GUID or candidate index, or auto-match the top agent result), "
        "or 'unmatch' (remove the current agent association). "
        "Applying a match or unmatching requires bot owner or Plex admin authorization."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "action": types.Schema(
                type=types.Type.STRING,
                description="Action to perform: 'search' (list candidate matches), 'match' (apply a match), or 'unmatch' (remove match).",
                enum=["search", "match", "unmatch"],
            ),
            "query_or_id": types.Schema(
                type=types.Type.STRING,
                description=(
                    "The Plex ratingKey (e.g. '12345' or '#12345') or title/name of the item in Plex. "
                    "If omitted, targets the currently playing item."
                ),
            ),
            "media_type": types.Schema(
                type=types.Type.STRING,
                description="Media type of the target item: 'album', 'artist', 'track', 'movie', 'show', 'season', 'episode', or 'all'.",
                enum=["all", "album", "artist", "track", "movie", "show", "season", "episode"],
            ),
            "artist_filter": types.Schema(
                type=types.Type.STRING,
                description="Optional artist name to disambiguate when resolving the item in Plex.",
            ),
            "album_filter": types.Schema(
                type=types.Type.STRING,
                description="Optional album title to disambiguate when resolving the item in Plex.",
            ),
            "guid": types.Schema(
                type=types.Type.STRING,
                description="Explicit metadata agent GUID (e.g. 'plex://album/5d07cd...') to bind to (for 'match').",
            ),
            "match_index": types.Schema(
                type=types.Type.INTEGER,
                description="Zero-based index of the candidate from 'search' results to apply (defaults to 0 = best match).",
            ),
            "search_title": types.Schema(
                type=types.Type.STRING,
                description="Override title (or external ID such as 'mbid://...', 'imdb://tt...', 'tmdb://...') to query the metadata agent with.",
            ),
            "search_year": types.Schema(
                type=types.Type.INTEGER,
                description="Override release year to query the metadata agent with.",
            ),
            "agent": types.Schema(
                type=types.Type.STRING,
                description=(
                    "Metadata agent identifier or shorthand alias to use: 'plex_music' ('tv.plex.agents.music'), "
                    "'musicbrainz' ('org.musicbrainz.agents.music'), 'lastfm' ('com.plexapp.agents.lastfm'), "
                    "'plex_movie' ('tv.plex.agents.movie'), 'tmdb' ('com.plexapp.agents.themoviedb'), "
                    "'imdb' ('com.plexapp.agents.imdb'), 'plex_series' ('tv.plex.agents.series'), "
                    "'tvdb' ('com.plexapp.agents.thetvdb'), or 'personal' ('com.plexapp.agents.none')."
                ),
            ),
            "language": types.Schema(
                type=types.Type.STRING,
                description="Optional language code for the metadata agent (e.g. 'en-US', 'ja-JP').",
            ),
        },
        required=["action"],
    ),
)

RATE_PLEX_MUSIC_TOOL = types.FunctionDeclaration(
    name="rate_plex_music",
    description=(
        "Rates a song, album, movie, TV show, or episode on Plex from 1 to 5 stars (or 0 to clear rating). "
        "If query_or_id is omitted, rates the currently playing track or actively playing/paused video. "
        "Requires bot owner authorization."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "rating": types.Schema(
                type=types.Type.NUMBER,
                description="Rating from 0 to 5 stars (e.g. 5 for 5 stars, 0 to clear).",
            ),
            "query_or_id": types.Schema(
                type=types.Type.STRING,
                description="Optional ratingKey or search title (track, album, movie, show, or episode). If omitted, rates the currently playing item.",
            ),
        },
        required=["rating"],
    ),
)

GET_PLEX_SONIC_SIMILAR_TOOL = types.FunctionDeclaration(
    name="get_plex_sonic_similar",
    description=(
        "Uses Plex Sonic Analysis to find songs or albums in the user's library that are "
        "acoustically and sonically similar to a specified track or album (or the currently playing track). "
        "Requires Plex Sonic Analysis to be enabled on the music library (Plex Pass). "
        "Can optionally auto-create a Plex playlist from the matched sonic recommendations."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "query_or_id": types.Schema(
                type=types.Type.STRING,
                description="The song title, album title, or Plex ratingKey to find acoustic matches for. If omitted, uses the currently playing track.",
            ),
            "media_type": types.Schema(
                type=types.Type.STRING,
                description="Either 'track' (default) or 'album'.",
                enum=["track", "album"],
            ),
            "limit": types.Schema(
                type=types.Type.INTEGER,
                description="Number of sonically similar items to return (default 10, max 25).",
            ),
            "create_playlist": types.Schema(
                type=types.Type.BOOLEAN,
                description="If true, creates a new Plex audio playlist containing the sonically similar tracks. Requires bot owner authorization.",
            ),
            "playlist_title": types.Schema(
                type=types.Type.STRING,
                description="Custom title for the playlist if create_playlist is true (e.g. 'Sonic Mix: Midnight City').",
            ),
        },
    ),
)

GET_MUSIC_SUGGESTIONS_TOOL = types.FunctionDeclaration(
    name="get_music_suggestions",
    description=(
        "Retrieves community song and album recommendations from the "
        "shisho_music_recommendations database collection."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={},
    ),
)

ADD_MUSIC_SUGGESTION_TOOL = types.FunctionDeclaration(
    name="add_music_suggestion",
    description=(
        "Adds a song or album recommendation to the shisho_music_recommendations "
        "collection in PocketBase. If a link (url) is provided, the song/album title "
        "and artist are optional and will be automatically extracted."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "title": types.Schema(
                type=types.Type.STRING,
                description="The song or album title (optional if url is provided).",
            ),
            "artist": types.Schema(
                type=types.Type.STRING,
                description="The artist name (optional if url is provided).",
            ),
            "kind": types.Schema(
                type=types.Type.STRING,
                description="Either 'song' or 'album'. Defaults to 'song'.",
                enum=["song", "album"],
            ),
            "url": types.Schema(
                type=types.Type.STRING,
                description="Link to the track/album (Spotify, Apple Music, YouTube, Bandcamp, Qobuz, etc.).",
            ),
            "message": types.Schema(
                type=types.Type.STRING,
                description="Optional personal note or reason for recommending.",
            ),
            "submitter": types.Schema(
                type=types.Type.STRING,
                description="Name of the person recommending the music.",
            ),
        },
    ),
)

DELETE_MUSIC_SUGGESTION_TOOL = types.FunctionDeclaration(
    name="delete_music_suggestion",
    description=(
        "Deletes a music recommendation from shisho_music_recommendations by its ID, "
        "song/album title, or artist."
    ),
    parameters=types.Schema(
        type=types.Type.OBJECT,
        properties={
            "query": types.Schema(
                type=types.Type.STRING,
                description="The ID, title, or artist of the music suggestion to delete.",
            ),
        },
        required=["query"],
    ),
)
