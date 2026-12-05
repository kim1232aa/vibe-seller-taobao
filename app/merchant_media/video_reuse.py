"""Persistent same-store index; a local hit alone is never platform proof."""

from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
from typing import BinaryIO

from app.config import VIBE_SELLER_DIR

MAX_VIDEO_BYTES = 500 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024
_DIGEST = re.compile(r'[a-f0-9]{64}')
_VIDEO_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')


@dataclass(frozen=True)
class VideoReuseConfirmation:
    """Only a verified, read-only same-store adapter may return this receipt."""

    store_id: str
    video_id: str
    ready: bool


def valid_video_id(value: object) -> bool:
    return isinstance(value, str) and _VIDEO_ID.fullmatch(value) is not None


def hash_file(path: Path, copy_to: BinaryIO | None = None) -> str:
    digest = sha256()
    total = 0
    with path.open('rb') as source:
        while block := source.read(CHUNK_BYTES):
            total += len(block)
            if total > MAX_VIDEO_BYTES:
                raise ValueError('视频文件超过 500 MiB。')
            digest.update(block)
            if copy_to is not None:
                copy_to.write(block)
    if not total:
        raise ValueError('视频文件为空。')
    return digest.hexdigest()


def copy_and_hash(source: Path, target: Path) -> str:
    with target.open('xb') as copy:
        return hash_file(source, copy)


class VideoReuseIndex:
    def __init__(self, path: Path) -> None:
        self.path = path

    def lookup(self, store_id: str, digest: str) -> str | None:
        if not _DIGEST.fullmatch(digest) or not self.path.is_file():
            return None
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                'SELECT video_id FROM confirmed_video WHERE store_id=? AND digest=?',
                (store_id, digest),
            ).fetchone()
        return row[0] if row and valid_video_id(row[0]) else None

    def record(self, store_id: str, digest: str, video_id: str) -> None:
        if (
            not store_id
            or not _DIGEST.fullmatch(digest)
            or not valid_video_id(video_id)
        ):
            raise ValueError('Invalid store, content digest or video ID')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS confirmed_video (
                    store_id TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    video_id TEXT NOT NULL,
                    PRIMARY KEY(store_id, digest)
                )
            """)
            db.execute(
                """
                INSERT INTO confirmed_video(store_id, digest, video_id)
                VALUES (?, ?, ?)
                ON CONFLICT(store_id, digest) DO UPDATE SET video_id=excluded.video_id
            """,
                (store_id, digest, video_id),
            )


@lru_cache(maxsize=1)
def get_video_reuse_index() -> VideoReuseIndex:
    return VideoReuseIndex(
        VIBE_SELLER_DIR / 'merchant_media' / 'video-reuse.sqlite3'
    )
