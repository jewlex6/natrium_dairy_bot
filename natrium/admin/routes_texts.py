"""Тексты по экранам: раздел из seed/text_sections.py, его поля и живой экран ученика (static/texts.js).

Раздел сохраняется одной формой: `body:<ключ>` (у plural — три поля `body:<ключ>:0..2`), рядом `orig:<ключ>` —
что было на странице при открытии, и `stamp:<ключ>` — версия. Пишется только то, что отличается от `orig`.
"""

from functools import partial
from html import escape
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import select, update

from natrium.admin.common import (
    DB, CatalogReader, CatalogWriter, PageNotFound, check_csrf, get_clock, page_context, preview_available,
    templates,
)
from natrium.models import BotText, SurveySettings
from natrium.seed.app_texts import APP_TEXTS, PLACEHOLDER_RE, PLACEHOLDERS
from natrium.seed.text_sections import AFTER_ACTION, BOTH, NOT_IN_SAMPLE, SECTIONS, Section
from natrium.seed.texts_data import BOT_TEXTS
from natrium.services import survey as surveys
from natrium.services.admins import Permission, permissions_for, record_change
from natrium.services.app_texts import fill, load_labels
from natrium.services.catalog_admin import (
    TextsConflict, ValidationFailed, update_bot_texts, validate_bot_html, validate_bot_text,
)
from natrium.services.screen_preview import PreviewView, preview_screens

router = APIRouter(prefix="/catalog/texts")

GROUPS = (("app", "Mini App"), ("chat", "Чат с ботом"), ("trainer", "Тренеру"))
DEFAULT_SECTION = "home"
CONFLICT = (
    "Не сохранено ничего: пока ты редактируешь, часть текстов изменили в другом окне. Твой ввод на месте, "
    "чужой вариант показан под полем. «Сохранить» запишет твою версию, «Отменить правки» вернёт сохранённую."
)
_SEED = {entry["key"]: entry for entry in BOT_TEXTS}
_APP_KINDS = {entry["key"]: entry["kind"] for entry in APP_TEXTS}
_LINE_LIMIT = 60  # короткий текст чата без переносов — однострочное поле
PLURAL_LABELS = ("при 1", "при 2", "при 5")  # формы: «1 день», «2 дня», «5 дней»


def _norm(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n").strip()


def _count(number: int) -> str:
    last, last2 = number % 10, number % 100
    word = "текст" if last == 1 and last2 != 11 else "текста" if 2 <= last <= 4 and not 12 <= last2 <= 14 else "текстов"
    return f"{number} {word}"


async def _rows(session) -> dict[str, BotText]:
    rows = await session.scalars(select(BotText).order_by(BotText.key).execution_options(populate_existing=True))
    return {row.key: row for row in rows}


def _sections(rows: dict[str, BotText]) -> list[Section]:
    """Карта плюс «Прочее» для ключей из базы, которых в ней нет (старые и заведённые вручную)."""
    known = {key for section in SECTIONS for key in section.keys}
    other = tuple(key for key in rows if key not in known)
    extra = [Section("other", "chat", "Прочее", "Тексты, которых нет в карте экранов.", other)] if other else []
    return [*SECTIONS, *extra]


def _section(sections: list[Section], section_id: str) -> Section:
    for section in sections:
        if section.id == section_id:
            return section
    raise PageNotFound("Такого раздела текстов нет.")


def _title(row: BotText) -> str:
    return _SEED[row.key]["description"] if row.key in _SEED else row.description


def _modified(row: BotText) -> bool:
    return row.key in _SEED and _norm(row.body) != _norm(_SEED[row.key]["body"])


def _kind(row: BotText) -> str:
    if row.key in _APP_KINDS:
        return _APP_KINDS[row.key]
    bodies = (row.body, _SEED.get(row.key, {}).get("body", ""))
    return "multiline" if any("\n" in b or len(b) > _LINE_LIMIT for b in bodies) else "line"


def _note(section: Section, key: str) -> str | None:
    if section.group != "app":
        return None
    if key in AFTER_ACTION:
        return "Появляется после действия"
    return "В этом примере не видно" if key in NOT_IN_SAMPLE else None


def _field(section: Section, row: BotText, *, value: str | None = None, orig: str | None = None,
           stamp: str | None = None, error: str | None = None, theirs: str | None = None) -> dict:
    kind = _kind(row)
    value = row.body if value is None else value
    default = _SEED.get(row.key, {}).get("body")
    names = dict.fromkeys(PLACEHOLDER_RE.findall(default if default is not None else row.body))
    forms = (value.split("|") + ["", "", ""])[:3] if kind == "plural" else []
    return {
        "key": row.key, "title": _title(row), "kind": kind, "value": value, "forms": forms,
        "orig": row.body if orig is None else orig, "stamp": stamp or row.updated_at.isoformat(),
        "default": default, "modified": default is not None and _norm(value) != _norm(default),
        "html": row.key not in _APP_KINDS, "both": row.key in BOTH, "note": _note(section, row.key),
        "placeholders": [(name, *PLACEHOLDERS.get(name, ("", ""))) for name in names],
        "error": error, "theirs": theirs,
    }


def _search(sections: list[Section], rows: dict[str, BotText], query: str) -> list[dict]:
    def plain(value: str) -> str:
        return value.casefold().replace("ё", "е")

    needle = plain(query)
    def shown(row: BotText) -> str:
        return row.body.replace("|", " / ") if _kind(row) == "plural" else row.body

    return [
        {"section": section, "key": key, "title": _title(rows[key]), "body": shown(rows[key])}
        for section in sections for key in section.keys
        if key in rows and any(needle in plain(part) for part in (_title(rows[key]), rows[key].body, key))
    ]


def _submitted(form, keys: tuple[str, ...]) -> dict[str, tuple[str, str, str]]:
    """{ключ: (тело, исходное, версия)} по тем ключам раздела, что пришли в форме."""
    found = {}
    for key in keys:
        name = f"body:{key}"
        if name in form:
            body = str(form[name])
        elif f"{name}:0" in form:
            body = "|".join(str(form.get(f"{name}:{i}") or "") for i in range(3))
        else:
            continue
        found[key] = (body, str(form.get(f"orig:{key}") or ""), str(form.get(f"stamp:{key}") or ""))
    return found


def _changed(submitted: dict[str, tuple[str, str, str]]) -> dict[str, tuple[str, str]]:
    return {key: (body, stamp) for key, (body, orig, stamp) in submitted.items() if _norm(body) != _norm(orig)}


async def _page(
    request: Request, session, admin, section_id: str, *, query: str = "", status_code: int = 200,
    submitted: dict | None = None, errors: dict[str, str] | None = None, conflicts: list[str] | None = None,
    notice: str | None = None, error: str | None = None,
) -> HTMLResponse:
    rows = await _rows(session)
    sections = _sections(rows)
    section = _section(sections, section_id)
    changed = _changed(submitted or {})
    fields = []
    for key in section.keys:
        row = rows.get(key)
        if row is None:
            continue
        kept = {}
        if key in changed:  # непринятый ввод остаётся на месте
            body, orig, stamp = submitted[key]
            kept = {"value": body, "orig": orig, "stamp": stamp, "error": (errors or {}).get(key)}
            if key in (conflicts or ()):
                # Следующее сохранение идёт уже поверх чужой версии.
                kept = {"value": body, "theirs": row.body}
        fields.append(_field(section, row, **kept))
    groups = [
        (title, [{"section": s, "modified": sum(_modified(rows[k]) for k in s.keys if k in rows)}
                 for s in sections if s.group == code])
        for code, title in GROUPS
    ]
    data = {
        "section": section.id, "chat": section.group != "app",
        "views": [{"id": v.id, "title": v.title, "state": v.state, "nav": v.nav} for v in section.views],
    }
    return templates.TemplateResponse(
        request, "catalog_texts.html",
        page_context(
            admin, section=section, fields=fields, groups=groups, data=data, q=query, notice=notice, error=error,
            results=_search(sections, rows, query) if query else None, unsaved=bool(error),
            can_write=Permission.CATALOG_WRITE in permissions_for(admin.admin.role),
            preview_available=preview_available(request),
            plural_labels=PLURAL_LABELS,
        ),
        status_code=status_code,
    )


@router.get("", response_class=HTMLResponse)
async def texts_page(
    request: Request, session: DB, admin: CatalogReader, section: str = DEFAULT_SECTION, q: str = "",
    saved: int | None = None,
):
    notice = None
    if saved is not None:
        notice = f"Сохранено: {_count(saved)}." if saved else "Изменений не было."
    return await _page(request, session, admin, section, query=q.strip(), notice=notice)


@router.post("", response_class=HTMLResponse)
async def texts_save(request: Request, session: DB, admin: CatalogWriter, section: str = DEFAULT_SECTION):
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    current = _section(_sections(await _rows(session)), section)
    submitted = _submitted(form, current.keys)
    try:
        saved = await update_bot_texts(session, _changed(submitted))
        for key in saved:
            record_change(session, actor_id=admin.admin.id, action="catalog.text.update", object_key=key,
                          now=get_clock(request).now())
        await session.commit()
    except ValidationFailed as exc:
        await session.rollback()
        return await _page(request, session, admin, section, status_code=422, submitted=submitted,
                           errors=exc.errors, error="Не сохранено ничего: проверь поля с ошибками.")
    except TextsConflict as exc:
        await session.rollback()
        return await _page(request, session, admin, section, status_code=409, submitted=submitted,
                           conflicts=exc.keys, error=CONFLICT)
    return RedirectResponse(f"/catalog/texts?{urlencode({'section': section, 'saved': len(saved)})}", status_code=303)


# ---------------------------------------------------------------- предпросмотр

def _chat_html(row: BotText, body: str) -> str:
    """Сообщение с примерами вместо подстановок: разметка только проверенная, остальное — текст."""
    if row.key in _APP_KINDS or validate_bot_html(body) is not None:
        body = escape(body)
    return fill(body, {name: escape(example) for name, (_meaning, example) in PLACEHOLDERS.items()})


async def _survey_arrange(settings, ctx, view: PreviewView) -> None:
    """Опрос на ученике-образце: первый вопрос и, для второго вида, итог после всех ответов."""
    first = await surveys.first_question(ctx.session, ctx.user_id, 1)
    if first is None or view.id != "survey_done":
        return
    survey_id, result = first[0], None
    for question in (await surveys.load_form(ctx.session)).questions:
        result = await surveys.answer_survey(
            ctx.session, ctx.user_id, survey_id, question.key, question.options[0].key, ctx.now, settings)
    ctx.survey_done = (survey_id, result.text)


@router.post("/preview", response_class=JSONResponse)
async def texts_preview(request: Request, session: DB, admin: CatalogReader, section: str = DEFAULT_SECTION):
    """Черновик раздела на экране ученика-образца или в сообщении чата; в базе ничего не остаётся."""
    form = await request.form()
    check_csrf(admin.csrf_token, str(form.get("csrf_token") or ""))
    rows = await _rows(session)
    current = _section(_sections(rows), section)
    drafts, errors = {}, {}
    for key, (body, _stamp) in _changed(_submitted(form, current.keys)).items():
        if key not in rows:
            continue
        try:
            drafts[key] = validate_bot_text(key, rows[key].body, body)
        except ValidationFailed as exc:
            errors[key] = exc.errors["body"].removeprefix("Текст: ")

    if current.group != "app":
        chat = {key: _chat_html(rows[key], drafts.get(key, rows[key].body))
                for key in current.keys if key in rows and key not in errors}
        return JSONResponse({"chat": chat, "errors": errors})
    if errors:
        return JSONResponse({"errors": errors}, status_code=422)

    texts: dict[str, str] = {}

    async def prepare(db) -> None:
        for key, body in drafts.items():
            await db.execute(update(BotText).where(BotText.key == key).values(body=body))
        if current.id == "survey":
            await db.execute(update(SurveySettings).values(enabled=True, show_in_app=True))
        texts.update((await load_labels(db)).client())

    now = get_clock(request).now()
    await session.rollback()  # своё соединение админки не держим, пока строится образец
    screens = await preview_screens(
        request.app.state.engine, now=now, prepare=prepare,
        arrange=partial(_survey_arrange, request.app.state.settings) if current.id == "survey" else None,
        views=[PreviewView(v.id, v.page, v.target, v.student) for v in current.views if v.state is None],
    )
    return JSONResponse({
        "screens": {name: screen.model_dump(mode="json", by_alias=True, exclude_none=True)
                    for name, screen in screens.items()},
        "texts": texts,
    })


@router.get("/{key}")
async def text_redirect(key: str, session: DB, admin: CatalogReader):
    """Старый адрес одного текста: ведёт в его раздел."""
    rows = await _rows(session)
    for section in _sections(rows):
        if key in section.keys and key in rows:
            return RedirectResponse(f"/catalog/texts?section={section.id}#t-{key}", status_code=303)
    raise PageNotFound("Шаблон не найден.")
