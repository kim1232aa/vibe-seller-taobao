"""Three-segment Muse video generation for existing video studio projects."""

from app.video_studio import VideoStudioError


class MuseError(VideoStudioError):
    """A Muse failure with a stable code and a user-facing message."""
