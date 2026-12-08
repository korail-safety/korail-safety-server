"""영상 생성 콜백과 서명된 장면 파일만 제공하는 로컬 테스트용 진입점."""
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from app.api.routes.internal import router
from app.core import make_files, storage
from app.core.config import settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    if len(settings.secret_key) < 32 or len(settings.internal_api_token) < 32:
        raise RuntimeError("Make 게이트웨이용 서명 키와 내부 토큰을 먼저 설정하세요.")
    async with httpx.AsyncClient(trust_env=False, timeout=120) as client:
        app.state.client = client
        yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.include_router(router)


@app.api_route("/media/{key:path}", methods=["GET", "HEAD", "PUT"])
async def transfer(key: str, request: Request, expires: int, sig: str, content_type: str = ""):
    signed_method = "GET" if request.method == "HEAD" else request.method
    if not make_files.permitted(signed_method, key, expires, content_type, sig):
        raise HTTPException(403, "Invalid or expired file link")

    client: httpx.AsyncClient = request.app.state.client
    if signed_method == "PUT":
        if request.headers.get("content-type") != content_type:
            raise HTTPException(415, "Unexpected content type")
        headers = {"Content-Type": content_type}
        if "content-length" in request.headers:
            headers["Content-Length"] = request.headers["content-length"]
        url = storage.presigned_upload_url(key, content_type)
        upstream = await client.put(url, headers=headers, content=request.stream())
        return Response(status_code=upstream.status_code)

    headers = {"Range": request.headers["range"]} if "range" in request.headers else {}
    source = storage.presigned_url(key)
    upstream = await client.send(client.build_request("GET", source, headers=headers), stream=True)
    forwarded = {
        k: v for k, v in upstream.headers.items()
        if k in {"content-type", "content-length", "content-range", "accept-ranges", "etag"}
    }
    if request.method == "HEAD" or upstream.is_error:
        await upstream.aclose()
        if upstream.is_error:
            return Response(status_code=upstream.status_code)
        return Response(headers=forwarded, status_code=upstream.status_code)
    return StreamingResponse(
        upstream.aiter_raw(), headers=forwarded, status_code=upstream.status_code,
        background=BackgroundTask(upstream.aclose),
    )
