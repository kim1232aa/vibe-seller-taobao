from __future__ import annotations

import base64
import hashlib
import hmac
from pathlib import Path
import time
from urllib.parse import quote

from ..errors import CredentialRequiredError

TOKEN_VERSION = 'v1'
DEFAULT_TTL_SECONDS = 60 * 60 * 24 * 30


class ImageSigner:
    def __init__(
        self,
        secret: str,
        *,
        clock=time.time,
    ) -> None:
        if not secret:
            raise CredentialRequiredError(
                'image signing secret is required to persist image URLs'
            )
        self._secret = hashlib.sha256(secret.encode('utf-8')).digest()
        self.clock = clock

    @staticmethod
    def _clean_rel(value: object) -> str:
        return str(value or '').strip().replace('\\', '/').lstrip('/')

    @staticmethod
    def _b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).decode('ascii').rstrip('=')

    def sign(
        self,
        image_rel: str,
        *,
        scope: str = 'private',
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> str:
        rel = self._clean_rel(image_rel)
        normalized_scope = str(scope or 'private').strip() or 'private'
        expires = int(self.clock()) + max(60, int(ttl_seconds))
        payload = f'{TOKEN_VERSION}|{normalized_scope}|{expires}|{rel}'
        signature = hmac.new(
            self._secret,
            payload.encode('utf-8'),
            hashlib.sha256,
        ).digest()
        return self._b64(
            f'{payload}|{self._b64(signature)}'.encode()
        )

    def verify(self, image_rel: str, token: str) -> bool:
        rel = self._clean_rel(image_rel)
        if not rel or not token:
            return False
        try:
            padding = '=' * (-len(token) % 4)
            decoded = base64.urlsafe_b64decode(
                token + padding
            ).decode('utf-8')
            version, scope, exp_raw, token_rel, signature = decoded.split(
                '|',
                4,
            )
            expires = int(exp_raw)
        except (ValueError, UnicodeError):
            return False
        if (
            version != TOKEN_VERSION
            or token_rel != rel
            or expires < int(self.clock())
        ):
            return False
        payload = f'{version}|{scope}|{expires}|{token_rel}'
        expected = self._b64(
            hmac.new(
                self._secret,
                payload.encode('utf-8'),
                hashlib.sha256,
            ).digest()
        )
        return hmac.compare_digest(expected, signature)

    def image_url(
        self,
        base_url: str,
        image_rel: str,
        *,
        scope: str = 'private',
    ) -> str:
        rel = self._clean_rel(image_rel)
        token = self.sign(rel, scope=scope)
        root = base_url.rstrip('/')
        path = quote(rel, safe='/')
        return f'{root}/images/{path}?token={quote(token, safe="")}'


class ImageStore:
    def __init__(
        self,
        root: Path,
        *,
        base_url: str = '',
        signing_secret: str = '',
        clock=time.time,
    ) -> None:
        self.root = Path(root)
        self.base_url = base_url
        self.signer = ImageSigner(signing_secret, clock=clock)
        self.clock = clock

    def save(self, image_data: bytes, base_url: str | None = None) -> str:
        digest = hashlib.sha256(image_data).hexdigest()
        now = int(self.clock())
        relative_dir = Path(time.strftime('%Y', time.gmtime(now)))
        relative_dir /= time.strftime('%m', time.gmtime(now))
        relative_dir /= time.strftime('%d', time.gmtime(now))
        filename = f'{now}_{digest}.png'
        path = self.root / relative_dir / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.tmp')
        temporary.write_bytes(image_data)
        temporary.replace(path)
        relative = f'{relative_dir.as_posix()}/{filename}'
        return self.signer.image_url(
            base_url if base_url is not None else self.base_url,
            relative,
            scope='result',
        )
