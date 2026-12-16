"""Агрегированные показатели анализа в отдельном интерфейсе администратора."""

from datetime import UTC, date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from natrium.admin.common import DB, AiUsageReader, get_clock, page_context, templates
from natrium.services.admin_queries import ai_usage_report

router = APIRouter()


@router.get("/ai-usage", response_class=HTMLResponse)
async def usage(request: Request, session: DB, admin: AiUsageReader, day: date | None = None):
    day = day or get_clock(request).now().astimezone(UTC).date()
    report = await ai_usage_report(session, day, request.app.state.settings.admin_ai_daily_budget_usd)
    return templates.TemplateResponse(request, "ai_usage.html", page_context(admin, day=day, report=report))
