"""S3-compatible object storage for Muse's URL reference transport."""

from collections.abc import Callable
from datetime import UTC, datetime
from hashlib import sha256
import hmac
import os
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx

from app.muse import MuseError
from app.muse.client import reference_jpeg

_EMPTY_HASH = sha256(b'').hexdigest()


class _S3ReferenceStore:
    def __init__(
        self,
        endpoint: str,
        region: str,
        bucket: str,
        access: str,
        secret: str,
    ) -> None:
        try:
            self._endpoint = httpx.URL(endpoint)
        except httpx.InvalidURL as exc:
            raise self._config_error() from exc
        if (
            self._endpoint.scheme != 'https'
            or not self._endpoint.host
            or self._endpoint.userinfo
            or self._endpoint.query
            or self._endpoint.fragment
            or not bucket
            or not all(
                c.isascii() and (c.isalnum() or c in '.-') for c in bucket
            )
        ):
            raise self._config_error()
        self._region = region
        self._bucket = bucket
        self._access = access
        self._secret = secret

    @staticmethod
    def _config_error() -> MuseError:
        return MuseError(
            'MUSE_REFERENCE_UPLOAD_NOT_CONFIGURED',
            'Muse 参考图对象存储配置无效',
            status_code=409,
        )

    def _signature(self, date: str, value: str) -> str:
        key = ('AWS4' + self._secret).encode()
        for part in (date, self._region, 's3', 'aws4_request'):
            key = hmac.digest(key, part.encode(), 'sha256')
        return hmac.new(key, value.encode(), sha256).hexdigest()

    def __call__(self, source: Path, project_id: str) -> str:
        image = reference_jpeg(source)
        digest = sha256(image).hexdigest()
        prefix = sha256(project_id.encode()).hexdigest()
        path = (
            self._endpoint.path.rstrip('/')
            + f'/{self._bucket}/workbench-stage7/muse/{prefix}/{digest}.jpg'
        )
        path = quote(path, safe='/-_.~')
        url = self._endpoint.copy_with(raw_path=path.encode())
        host = self._endpoint.netloc.decode('ascii')
        stamp = datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')
        date = stamp[:8]
        scope = f'{date}/{self._region}/s3/aws4_request'
        signed_put = 'host;x-amz-content-sha256;x-amz-date'
        canonical_put = '\n'.join((
            'PUT',
            path,
            '',
            f'host:{host}\nx-amz-content-sha256:{digest}\nx-amz-date:{stamp}\n',
            signed_put,
            digest,
        ))
        put_to_sign = '\n'.join((
            'AWS4-HMAC-SHA256',
            stamp,
            scope,
            sha256(canonical_put.encode()).hexdigest(),
        ))
        authorization = (
            f'AWS4-HMAC-SHA256 Credential={self._access}/{scope}, '
            f'SignedHeaders={signed_put}, Signature={self._signature(date, put_to_sign)}'
        )
        try:
            response = httpx.put(
                url,
                content=image,
                timeout=45,
                headers={
                    'Authorization': authorization,
                    'Content-Type': 'image/jpeg',
                    'X-Amz-Content-Sha256': digest,
                    'X-Amz-Date': stamp,
                },
            )
            response.raise_for_status()
        except httpx.HTTPError:
            raise MuseError(
                'MUSE_REFERENCE_UPLOAD_FAILED',
                'Muse 参考图上传失败',
                status_code=502,
                retryable=True,
            ) from None
        parameters = {
            'X-Amz-Algorithm': 'AWS4-HMAC-SHA256',
            'X-Amz-Credential': f'{self._access}/{scope}',
            'X-Amz-Date': stamp,
            'X-Amz-Expires': '7200',
            'X-Amz-SignedHeaders': 'host',
        }
        query = urlencode(sorted(parameters.items()), quote_via=quote)
        canonical_get = '\n'.join((
            'GET',
            path,
            query,
            f'host:{host}\n',
            'host',
            'UNSIGNED-PAYLOAD',
        ))
        get_to_sign = '\n'.join((
            'AWS4-HMAC-SHA256',
            stamp,
            scope,
            sha256(canonical_get.encode()).hexdigest(),
        ))
        return f'{url}?{query}&X-Amz-Signature={self._signature(date, get_to_sign)}'


def configured_uploader(project_id: str) -> Callable[[Path], str] | None:
    if os.environ.get('WORKBENCH_MUSE_IMAGE_TRANSPORT', '').strip() != 'url':
        return None
    values = [
        os.environ.get(f'WORKBENCH_MUSE_S3_{suffix}', '').strip()
        for suffix in (
            'ENDPOINT',
            'REGION',
            'BUCKET',
            'ACCESS_KEY_ID',
            'SECRET_ACCESS_KEY',
        )
    ]
    if not all(values):
        raise _S3ReferenceStore._config_error()
    uploader = _S3ReferenceStore(*values)
    return lambda source: uploader(source, project_id)
