"""Invite-only workbench transport. Public assets contain no account or demo data."""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field

from cagent_os.auth import AuthError, InvitationCodeError, UserAlreadyExistsError
from cagent_os.research.contracts import Record
from cagent_os.research.dual_members import MemberInactive, Throttled

log = logging.getLogger(__name__)


class Login(Record):
    username: str = Field(pattern=r"^[a-zA-Z0-9_.-]{3,30}$")
    pin: str = Field(pattern=r"^[0-9]{6}$")


class Join(Login):
    invitation_code: str = Field(min_length=1, max_length=128)


def _bearer(request):
    values = request.headers.getlist("authorization")
    if len(values) != 1 or not values[0].startswith("Bearer "):
        raise MemberInactive()
    return values[0][7:]


def _error(code, text):
    return JSONResponse(status_code=code, content={"detail": text})


def _protected(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def enable_members(app: FastAPI):
    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Never reflect submitted credentials, private text or request bodies.
        return _error(422, "请核对输入格式与必填字段")

    @app.exception_handler(MemberInactive)
    async def expired(request, exc):
        return _error(401, "会话失效，请重新登录")

    @app.middleware("http")
    async def member_session(request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)
        try:
            members = request.app.state.members
            if path.startswith("/api/v1/auth/"):
                if request.query_params:
                    return _protected(_error(422, "账号接口不接收地址参数"))
                response = await call_next(request)
            elif path.startswith("/api/v2/research/") and not path.startswith(
                "/api/v2/research/demo/"
            ):
                ticket = _bearer(request)
                owner = members.session(ticket).owner
                request.state.member_id = owner
                with members.guard(owner, ticket):
                    response = await call_next(request)
            else:
                response = _error(404, "无此接口")
        except MemberInactive:
            response = _error(401, "会话失效，请重新登录")
        except Exception as exc:  # noqa: BLE001 - avoid logging request data on any unhandled error
            log.warning("Private workspace request failed (%s)", type(exc).__name__)
            response = _error(503, "工作台暂不可用，请稍后重试")
        return _protected(response)

    auth = APIRouter(prefix="/api/v1/auth")

    async def sign_in(request, body, *, join):
        service = request.app.state
        members = service.members
        try:
            members.begin_attempt(body.username)
            if join:
                user = await asyncio.to_thread(
                    members.provision, body.username, body.pin, body.invitation_code
                )
                token = members.issue(user, expected_generation=1)
            else:
                token = await asyncio.to_thread(members.login, body.username, body.pin)
        except Throttled:
            raise HTTPException(429, "请稍后再试") from None
        except InvitationCodeError:
            raise HTTPException(403, "邀请未生效或已使用") from None
        except UserAlreadyExistsError:
            raise HTTPException(409, "用户名不可用") from None
        except AuthError:
            raise HTTPException(401, "登录信息无效") from None
        session = members.describe(token)
        # Dispatch without carrying the login token into a background task.
        service.prime_member(session["user"]["id"])
        return {"token": token, "token_type": "Bearer", **session}

    @auth.post("/register")
    async def register(request: Request, body: Join):
        return await sign_in(request, body, join=True)

    @auth.post("/login")
    async def login(request: Request, body: Login):
        return await sign_in(request, body, join=False)

    @auth.get("/me")
    def me(request: Request):
        return request.app.state.members.describe(_bearer(request))

    @auth.post("/logout")
    def logout(request: Request):
        request.app.state.members.logout(_bearer(request))
        return {"ok": True}

    app.include_router(auth)
