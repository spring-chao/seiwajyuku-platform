from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from app.agent_mcp import MCP_MOUNT_PATH, MCP_PATH, mcp_http_app, mcp_server
from app.api.auth import router as auth_router
from app.api.agent import authenticate_agent_headers, router as agent_router
from app.api.attendance import router as attendance_router
from app.api.attendance_manage import router as attendance_manage_router
from app.api.wechat_checkin import router as wechat_checkin_router
from app.api.checkin_rosters import router as checkin_rosters_router
from app.api.class_roster_preflight import router as class_roster_preflight_router
from app.api.class_roster_org_import import router as class_roster_org_import_router
from app.api.followups import router as followups_router
from app.api.iam import router as iam_router
from app.api.identity_admin import router as identity_admin_router
from app.api.volunteer_management import router as volunteer_management_router
from app.api.staff_management import router as staff_management_router
from app.api.integrations import router as integrations_router
from app.api.legacy_operations import router as legacy_operations_router
from app.api.participation_history_import import router as participation_history_import_router
from app.api.member_care_actions import router as member_care_actions_router
from app.api.member_care_management import router as member_care_management_router
from app.api.imports import router as imports_router
from app.api.direct_class_preflight import router as direct_class_preflight_router
from app.api.direct_class_import import router as direct_class_import_router
from app.api.enrollment import router as enrollment_router
from app.api.portal import router as portal_router
from app.api.wechat import router as wechat_router
from app.api.study_meetings import router as study_meetings_router
from app.api.study_evidence_cleanup import router as study_evidence_cleanup_router
from app.api.learning_cycle_monthly import router as learning_cycle_monthly_router
from app.api.study_meeting_roster_monthly import router as study_meeting_roster_monthly_router
from app.api.learning_plans import router as learning_plans_router
from app.api.reflections import router as reflections_router
from app.api.learning_credits import router as learning_credits_router
from app.api.credit_opening_balances import router as credit_opening_balances_router
from app.api.credit_year_allocations import router as credit_year_allocations_router
from app.api.credit_source_imports import router as credit_source_imports_router
from app.api.reading_sync_automation import router as reading_sync_automation_router
from app.api.credit_posting_jobs import router as credit_posting_jobs_router
from app.api.production_actions import router as production_actions_router
from app.api.member_roster_import import router as member_roster_import_router
from app.api.plans import router as plans_router
from app.api.operation_rhythm import router as operation_rhythm_router
from app.api.renewals import router as renewals_router
from app.api.members import router as members_router
from app.api.system import router as system_router
from app.core.settings import get_settings
from app.migrations import run_migrations
from app.services.iam import clear_mobile_iam_principal, clear_request_permission, seed_iam
from app.core.study_photo_body_limit import StudyPhotoBodyLimit


settings = get_settings()
settings.assert_safe_startup()
READ_ONLY_ALLOWED_POST_PATHS = frozenset({
    # Authentication must remain available while migration and admin writes are
    # closed. Login only updates authentication metadata/audit records; refresh
    # does not grant any permission beyond the existing account context.
    "/api/v1/auth/login",
    "/api/v1/auth/refresh",
    "/api/v1/class-roster-preflight/preview",
    "/api/v1/direct-class-preflight/preview",
    "/api/v1/member-roster-import/preview",
    # Renewal matching is also allowed in read-only production, but the
    # endpoint must remain ephemeral there: it parses and compares the two
    # workbooks without creating an import batch or staging rows.
    "/api/v1/renewals/imports/preview",
    # Legacy-system preview is memory-only and stores neither the uploaded
    # bundle nor its member activity facts. The apply endpoint remains blocked.
    "/api/v1/legacy-operations/preview",
    # The scheduled attendance pull is a key-authenticated integration write,
    # not a migration or administrative data-management write. Keeping this
    # path available preserves the existing weekday sync while all other POST
    # writes remain blocked in read-only mode.
    "/api/v1/attendance/sync/scheduled",
    # Credit dry-run only computes proposals and never persists ledger rows.
    "/api/v1/learning-credits/dry-run/",
    # Agent/MCP read operations do not mutate business data. They are allowed
    # in a read-only deployment because every invocation is still audited.
    "/mcp/seiwajuku",
    "/api/agent/v1/members/match",
})


def read_only_request_allowed(method: str, path: str) -> bool:
    """Allow only explicitly audited, memory-only previews during production read-only mode."""
    if method in {"GET", "HEAD", "OPTIONS"}:
        return True
    return method == "POST" and (
        path in READ_ONLY_ALLOWED_POST_PATHS
        or any(path.startswith(item) for item in READ_ONLY_ALLOWED_POST_PATHS if item.endswith("/"))
        or (
            path.startswith("/api/v1/learning-credits/hq-reading/")
            and path.endswith("/dry-run")
        )
        or path.startswith("/api/v1/members/")
        and path.endswith("/birthday-greeting-draft")
    )


@asynccontextmanager
async def lifespan(_: FastAPI):
    import asyncio
    from contextlib import suppress
    from app.services.learning_cycle_monthly import enabled, run_monthly_refresh
    from app.services import candidate_probe

    monthly_task = None
    probe_task = None
    try:
        async with mcp_server.session_manager.run():
            # A read-only deployment must never run migrations or IAM seeding,
            # even if a stale service-level environment variable enables
            # bootstrap at runtime.
            if settings.run_bootstrap_on_startup and not settings.deployment_read_only:
                run_migrations()
                seed_iam()
            if enabled():
                if settings.is_production:
                    # Complete startup work while CloudRun grants CPU. Its
                    # daily HTTP scheduler owns subsequent monthly checks.
                    await run_monthly_refresh()
                else:
                    monthly_task = asyncio.create_task(run_monthly_refresh())
            probe_id = candidate_probe.configured_id()
            if settings.is_production and probe_id:
                probe_task = asyncio.create_task(candidate_probe.run(probe_id))
            yield
    finally:
        if probe_task is not None:
            probe_task.cancel()
            with suppress(asyncio.CancelledError):
                await probe_task
        if monthly_task is not None:
            monthly_task.cancel()
            with suppress(asyncio.CancelledError):
                await monthly_task
        # The SDK intentionally makes a session manager single-use in a
        # production process. Tests create several short-lived TestClients in
        # one process, so only the isolated test app may reset this private
        # lifecycle marker after the task group has shut down.
        if settings.app_env == "test":
            mcp_server.session_manager._has_started = False  # noqa: SLF001


app = FastAPI(
    title="盛和塾综合运营与发展建设平台 API",
    version="0.1.0",
    docs_url="/api/docs" if not settings.is_production else None,
    redoc_url=None,
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.cors_origins),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=[
        "Accept",
        "Authorization",
        "Content-Type",
        "Last-Event-ID",
        "MCP-Protocol-Version",
        "Mcp-Session-Id",
        "X-Request-ID",
        "X-API-Key",
        "X-Agent-Client-ID",
        "X-Agent-Client-Secret",
        "X-Agent-Channel",
        "X-Agent-Session-ID",
        "X-Study-Evidence-Cleanup-Token",
        "X-Requested-With",
        "X-Knowledge-Filename",
    ],
    expose_headers=["Mcp-Session-Id"],
)
app.add_middleware(StudyPhotoBodyLimit)


@app.middleware("http")
async def iam_permission_context_guard(request: Request, call_next):
    # ContextVars are request-local, but clearing at both boundaries also
    # protects tests and any middleware task reuse from a stale permission.
    clear_request_permission()
    clear_mobile_iam_principal()
    try:
        return await call_next(request)
    finally:
        clear_request_permission()
        clear_mobile_iam_principal()


@app.middleware("http")
async def deployment_read_only_guard(request: Request, call_next):
    if settings.deployment_read_only and not read_only_request_allowed(
        request.method, request.url.path
    ):
        return JSONResponse(
            status_code=403,
            content={
                "detail": "当前为无持久数据库的只读部署验证实例，写入操作已禁用"
            },
        )
    return await call_next(request)


def _mcp_header_allowed(value: str | None, allowed: tuple[str, ...]) -> bool:
    if not value:
        return False
    if value in allowed:
        return True
    return any(
        item.endswith(":*") and value.startswith(item[:-2] + ":")
        for item in allowed
    )


@app.middleware("http")
async def mcp_transport_security_guard(request: Request, call_next):
    if request.url.path == MCP_PATH:
        if not _mcp_header_allowed(
            request.headers.get("host"), settings.mcp_allowed_hosts
        ):
            return JSONResponse(status_code=421, content={"detail": "Host 不在 MCP 允许范围"})
        origin = request.headers.get("origin")
        if origin and not _mcp_header_allowed(origin, settings.mcp_allowed_origins):
            return JSONResponse(status_code=403, content={"detail": "Origin 不在 MCP 允许范围"})
        try:
            request.state.agent_principal = authenticate_agent_headers(request)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    return await call_next(request)


def register_knowledge(target: FastAPI, environment: str) -> None:
    from app.api import assistant, assistant_actions, assistant_business, assistant_tools, knowledge, knowledge_files, wecom_contact
    from app.core.settings import SAFE_ENVIRONMENTS

    if environment in SAFE_ENVIRONMENTS or environment == "production":
        target.include_router(knowledge.router)
        target.include_router(knowledge_files.router)
        target.include_router(knowledge.channel_router)
        target.include_router(assistant.router)
        target.include_router(assistant_tools.router)
        target.include_router(assistant_business.router)
        target.include_router(assistant_actions.router)
        target.include_router(knowledge_files.member_router)
        target.include_router(wecom_contact.router)


app.include_router(system_router)
app.include_router(auth_router)
register_knowledge(app, settings.app_env)
app.include_router(agent_router)
if settings.app_env in {"dev", "test", "staging"}:
    from app.api.wecom_actions import router as wecom_actions_router

    app.include_router(wecom_actions_router)
app.include_router(iam_router)
app.include_router(identity_admin_router)
app.include_router(volunteer_management_router)
app.include_router(staff_management_router)
app.include_router(imports_router)
app.include_router(class_roster_preflight_router)
app.include_router(class_roster_org_import_router)
app.include_router(direct_class_preflight_router)
app.include_router(direct_class_import_router)
app.include_router(enrollment_router)
app.include_router(portal_router)
app.include_router(wechat_router)
app.include_router(study_meetings_router)
app.include_router(study_evidence_cleanup_router)
app.include_router(learning_cycle_monthly_router)
app.include_router(study_meeting_roster_monthly_router)
app.include_router(learning_plans_router)
app.include_router(reflections_router)
app.include_router(learning_credits_router)
app.include_router(credit_opening_balances_router)
app.include_router(credit_year_allocations_router)
app.include_router(credit_source_imports_router)
app.include_router(reading_sync_automation_router)
from app.api.monthly_core_reports import router as monthly_core_reports_router
app.include_router(monthly_core_reports_router)
app.include_router(credit_posting_jobs_router)
app.include_router(production_actions_router)
app.include_router(member_roster_import_router)
app.include_router(plans_router)
app.include_router(operation_rhythm_router)
app.include_router(renewals_router)
app.include_router(members_router)
app.include_router(followups_router)
app.include_router(integrations_router)
app.include_router(legacy_operations_router)
app.include_router(participation_history_import_router)
app.include_router(member_care_actions_router)
app.include_router(member_care_management_router)
app.include_router(checkin_rosters_router)
app.include_router(attendance_router)
app.include_router(attendance_manage_router)
app.include_router(wechat_checkin_router)
app.mount(MCP_MOUNT_PATH, mcp_http_app)
