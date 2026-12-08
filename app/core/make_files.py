"""Make에 전달하는 로컬 파일용 만료 URL. 일반 S3 배포는 S3 서명 URL을 사용한다."""
import hmac
import json
import time
from urllib.parse import quote, urlencode

from app.core import storage
from app.core.config import settings


def _signature(method: str, key: str, expires: int, content_type: str) -> str:
    data = json.dumps(["make-file-v1", method, key, expires, content_type], ensure_ascii=True)
    return hmac.digest(settings.secret_key.encode(), data.encode(), "sha256").hex()


def permitted(method: str, key: str, expires: int, content_type: str, signature: str) -> bool:
    if len(settings.secret_key) < 32 or expires <= time.time() or not signature.isascii():
        return False
    return hmac.compare_digest(_signature(method, key, expires, content_type), signature)


def _url(method: str, key: str, lifetime: int, content_type: str = "") -> str:
    expires = int(time.time()) + lifetime
    params = {"expires": expires, "sig": _signature(method, key, expires, content_type)}
    if content_type:
        params["content_type"] = content_type
    return f"{settings.public_base_url.rstrip('/')}/media/{quote(key, safe='/')}?{urlencode(params)}"


def download_url(key: str, expires_in: int = 3600) -> str:
    if settings.make_file_gateway:
        return _url("GET", key, expires_in)
    return storage.presigned_url(key, expires_in=expires_in)


def upload_url(key: str, content_type: str, expires_in: int = 900) -> str:
    if settings.make_file_gateway:
        return _url("PUT", key, expires_in, content_type)
    return storage.presigned_upload_url(key, content_type, expires_in)
