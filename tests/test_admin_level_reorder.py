"""HTTP integration coverage for level ordering and the material overview."""

import asyncio
import re
from html.parser import HTMLParser

import httpx
import pytest
from sqlalchemy import func, select

from natrium.admin.app import create_app
from natrium.models import AdminAuditEvent, Assignment, ContentItem, Level
from natrium.services.admins import create_admin
from natrium.services.catalog_admin import DIFFICULTY_TITLES
from tests.factories import create_user
from tests.test_admin_web import PASSWORD, login


@pytest.fixture
async def admin_client(session_factory, settings, clock):
    async with session_factory() as s:
        await create_admin(s, "anton", PASSWORD, role="catalog_editor")
        await s.commit()
    app = create_app(settings=settings, session_factory=session_factory, clock=clock)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        yield client


async def direction_levels(sf, direction="nutrition", active=None):
    async with sf() as s:
        q = select(Level).where(Level.direction_code == direction)
        if active is not None:
            q = q.where(Level.is_active.is_(active))
        return list((await s.scalars(q.order_by(Level.position, Level.id))).all())


async def reorder_payload(sf, direction, *, csrf, target, expected=None):
    rows = expected or await direction_levels(sf, direction, active=True)
    return {
        "csrf_token": csrf,
        "direction": direction,
        "target_id": str(target.id),
        "expected_order": ",".join(str(row.id) for row in rows),
        "expected_versions": ",".join(row.updated_at.isoformat() for row in rows),
    }


async def audit_count(sf, action="catalog.level.reorder"):
    async with sf() as s:
        return await s.scalar(select(func.count()).select_from(AdminAuditEvent).where(AdminAuditEvent.action == action))


class DetailsCardParser(HTMLParser):
    def __init__(self, level_id):
        super().__init__(convert_charrefs=False)
        self.level_id = str(level_id)
        self.depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if not self.depth and tag == "details" and attrs.get("id") == f"level-{self.level_id}":
            self.depth = 1
        elif self.depth and tag == "details":
            self.depth += 1
        if self.depth:
            self.parts.append(self.get_starttag_text())

    def handle_startendtag(self, tag, attrs):
        if self.depth:
            self.parts.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if self.depth:
            self.parts.append(f"</{tag}>")
            if tag == "details":
                self.depth -= 1

    def handle_data(self, data):
        if self.depth:
            self.parts.append(data)

    def handle_entityref(self, name):
        if self.depth:
            self.parts.append(f"&{name};")

    def handle_charref(self, name):
        if self.depth:
            self.parts.append(f"&#{name};")

    def card(self):
        return "".join(self.parts)


class DifficultyParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set((attrs.get("class") or "").split())
        if tag == "span" and any(c.startswith("catalog-difficulty-") for c in classes):
            self.current = {
                "class": classes, "role": None, "label": None,
                "text": [], "in_title": False, "filled": 0, "bars": 0,
            }
        elif self.current is not None and tag == "i":
            self.current["role"] = attrs.get("role")
            self.current["label"] = attrs.get("aria-label")
        elif self.current is not None and tag == "b":
            self.current["bars"] += 1
            if "is-filled" in set((attrs.get("class") or "").split()):
                self.current["filled"] += 1
        elif self.current is not None and tag == "span" and "data-difficulty-title" in attrs:
            self.current["in_title"] = True

    def handle_endtag(self, tag):
        if tag == "span" and self.current is not None:
            if self.current["in_title"]:
                self.current["in_title"] = False
            else:
                self.rows.append(self.current)
                self.current = None

    def handle_data(self, data):
        if self.current is not None and self.current["in_title"]:
            self.current["text"].append(data)


class MaterialListParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.current = None
        self.rows = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "li":
            self.current = {"id": None, "text": [], "badges": []}
        elif self.current is not None and tag == "a":
            match = re.fullmatch(r"/catalog/content/(\d+)", attrs.get("href", ""))
            if match:
                self.current["id"] = int(match.group(1))
        elif self.current is not None and tag == "span" and "badge" in (attrs.get("class") or "").split():
            self.current["badges"].append(set((attrs.get("class") or "").split()))

    def handle_endtag(self, tag):
        if tag == "li" and self.current is not None:
            self.rows.append(self.current)
            self.current = None

    def handle_data(self, data):
        if self.current is not None:
            self.current["text"].append(data)


async def test_reorder_crosses_rows_and_tier_with_fresh_stamps_and_single_audit(world, admin_client, session_factory):
    csrf = await login(admin_client)
    rows = await direction_levels(session_factory)
    assert len(rows) >= 5
    # Move an early main level past several entries and into advanced, then move it back.
    source = rows[0]
    target = next(row for row in reversed(rows[1:]) if row.tier != source.tier)
    original_meta = {r.id: (r.tier, r.direction_code, r.difficulty, r.rules, r.required_params) for r in rows}
    original_other = [(r.id, r.position, r.updated_at) for r in await direction_levels(session_factory, "sleep")]
    uid = await create_user(world, telegram_id=901234, levels={"nutrition.vegetables": {}})
    async with session_factory() as s:
        content_links = list((await s.execute(select(ContentItem.id, ContentItem.level_id).where(
            ContentItem.level_id.in_([source.id, target.id])
        ).order_by(ContentItem.id))).all())
        assignment_links = list((await s.execute(select(Assignment.id, Assignment.level_id).where(
            Assignment.user_id == uid
        ).order_by(Assignment.id))).all())
    body = await reorder_payload(session_factory, "nutrition", csrf=csrf, target=target)
    response = await admin_client.post(f"/catalog/levels/{source.id}/reorder", data={**body, "direction": "nutrition"})
    assert response.status_code == 200
    result = response.json()["levels"]
    after = await direction_levels(session_factory)
    assert [r.id for r in after] == [r.id for r in rows[1:rows.index(target)+1]] + [source.id] + [r.id for r in rows[rows.index(target)+1:]]
    assert [x["position"] for x in result] == list(range(1, len(rows) + 1))
    assert all(x["updated_at"] for x in result)
    assert [(x["id"], x["position"], x["updated_at"]) for x in result] == [
        (r.id, r.position, r.updated_at.isoformat()) for r in after
    ]
    assert await audit_count(session_factory) == 1
    assert {r.id: (r.tier, r.direction_code, r.difficulty, r.rules, r.required_params) for r in after} == original_meta
    assert [(r.id, r.position, r.updated_at) for r in await direction_levels(session_factory, "sleep")] == original_other
    async with session_factory() as s:
        assert list((await s.execute(select(ContentItem.id, ContentItem.level_id).where(
            ContentItem.level_id.in_([source.id, target.id])
        ).order_by(ContentItem.id))).all()) == content_links
        assert list((await s.execute(select(Assignment.id, Assignment.level_id).where(
            Assignment.user_id == uid
        ).order_by(Assignment.id))).all()) == assignment_links

    # The returned/new database stamps are used for the next operation; reverse over several rows.
    body = await reorder_payload(session_factory, "nutrition", csrf=csrf, target=after[0], expected=after)
    response = await admin_client.post(f"/catalog/levels/{source.id}/reorder", data=body)
    assert response.status_code == 200
    back = await direction_levels(session_factory)
    assert [r.id for r in back] == [r.id for r in rows]
    assert await audit_count(session_factory) == 2


async def test_reorder_noop_conflicts_validation_permissions_and_csrf(world, admin_client, session_factory):
    csrf = await login(admin_client)
    rows = await direction_levels(session_factory)
    source, target = rows[1], rows[0]
    base = await reorder_payload(session_factory, "nutrition", csrf=csrf, target=target)
    # Same target is a no-op and does not create an audit event.
    noop = await admin_client.post(f"/catalog/levels/{source.id}/reorder", data={**base, "target_id": str(source.id)})
    assert noop.status_code == 200 and await audit_count(session_factory) == 0
    versions = base["expected_versions"].split(",")
    versions[0] = "2000-01-01T00:00:00+00:00"
    stale = await admin_client.post(f"/catalog/levels/{source.id}/reorder", data={**base, "expected_versions": ",".join(versions)})
    assert stale.status_code == 409
    stale_order = await admin_client.post(f"/catalog/levels/{source.id}/reorder", data={
        **base, "expected_order": ",".join(reversed(base["expected_order"].split(","))),
    })
    assert stale_order.status_code == 409
    order_ids = base["expected_order"].split(",")
    stamps = base["expected_versions"].split(",")
    short_order = {"expected_order": ",".join(order_ids[:-1]), "expected_versions": ",".join(stamps[:-1])}
    extra_order = {"expected_order": ",".join([*order_ids, "999999"]),
                   "expected_versions": ",".join([*stamps, stamps[-1]])}
    for invalid, status in (
        ({"target_id": "999999"}, 404), ({"target_id": ""}, 422), ({"direction": "sleep"}, 404),
        ({"expected_order": "x"}, 422),
        ({"expected_order": ",".join(base["expected_order"].split(",")[:-1] + [""])}, 422),
        ({"expected_order": ",".join([base["expected_order"].split(",")[0]] * len(rows))}, 422),
        (short_order, 409), (extra_order, 409),
        ({"expected_versions": "bad"}, 422), ({"direction": "other"}, 422),
    ):
        rejected = await admin_client.post(f"/catalog/levels/{source.id}/reorder", data={**base, **invalid})
        assert rejected.status_code == status, invalid
    assert (await admin_client.post("/catalog/levels/not-a-number/reorder", data=base)).status_code == 422
    assert (await admin_client.post(f"/catalog/levels/{source.id}/reorder", data={k: v for k, v in base.items() if k != "csrf_token"})).status_code == 403
    assert await audit_count(session_factory) == 0


async def test_concurrent_reorders_accept_only_one_shared_snapshot(world, admin_client, session_factory):
    csrf = await login(admin_client)
    rows = await direction_levels(session_factory)
    source, target = rows[0], rows[3]
    body = await reorder_payload(session_factory, "nutrition", csrf=csrf, target=target)
    responses = await asyncio.gather(*(
        admin_client.post(f"/catalog/levels/{source.id}/reorder", data=body) for _ in range(2)
    ))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert await audit_count(session_factory) == 1


async def test_archived_position_is_preserved_when_active_levels_reorder(world, admin_client, session_factory):
    csrf = await login(admin_client)
    rows = await direction_levels(session_factory)
    archived = rows[1]
    async with session_factory() as s:
        stored = await s.get(Level, archived.id)
        stored.is_active = False
        await s.commit()
    active = await direction_levels(session_factory, active=True)
    body = await reorder_payload(session_factory, "nutrition", csrf=csrf, target=active[-1])
    response = await admin_client.post(f"/catalog/levels/{active[0].id}/reorder", data=body)
    assert response.status_code == 200
    async with session_factory() as s:
        after_archived = await s.get(Level, archived.id)
    assert after_archived.position == archived.position
    stale_ids = body["expected_order"].split(",")
    stale_ids[1] = str(archived.id)
    stale = dict(body, expected_order=",".join(stale_ids))
    assert (await admin_client.post(f"/catalog/levels/{active[0].id}/reorder", data=stale)).status_code == 409
    assert (await admin_client.post(f"/catalog/levels/{archived.id}/reorder", data=body)).status_code == 404


async def test_material_overview_order_metadata_escaping_empty_and_controls(world, admin_client, session_factory):
    await login(admin_client)
    rows = await direction_levels(session_factory)
    level = rows[0]
    async with session_factory() as s:
        items = list((await s.scalars(select(ContentItem).where(ContentItem.level_id == level.id).order_by(ContentItem.position, ContentItem.id))).all())
        assert len(items) >= 2
        items[0].title = '<script>bad</script> & "title"'
        items[0].body = "Unique material preview & <tag>"
        items[0].status, items[1].status = "preparing", "ready"
        for number, row in enumerate(rows[:5], start=1):
            (await s.get(Level, row.id)).difficulty = number
        empty_level = rows[1]
        for item in (await s.scalars(select(ContentItem).where(ContentItem.level_id == empty_level.id))).all():
            item.level_id = None
        await s.commit()

    page = (await admin_client.get("/catalog/levels?direction=nutrition")).text
    assert 'data-level-reorder' in page and 'data-level-id=' in page
    card_parser = DetailsCardParser(level.id)
    card_parser.feed(page)
    card = card_parser.card()
    assert card and "<summary>" in card and "<details" in card
    assert 'open' not in card.split(">", 1)[0]  # native <details>/<summary> disclosure needs no script

    material_parser = MaterialListParser()
    material_parser.feed(card)
    material_rows = material_parser.rows
    assert [r["id"] for r in material_rows] == [item.id for item in items]
    first_text = "".join(material_rows[0]["text"])
    assert '<script>bad</script> & "title"' in first_text
    assert "Unique material preview & <tag>" in first_text
    assert not re.search(r"<script(?:\s|>)", card, re.IGNORECASE)

    source_title = {
        "guide": "Руководство", "telegram_post": "Пост в Telegram", "podcast": "Подкаст",
        "card": "Карточка", "video": "Видео", "template": "Шаблон", "research": "Исследование",
    }
    role_title = {"why": "Зачем", "how": "Как", "deep": "Глубже", "library": "Библиотека", "onboarding": "Знакомство"}
    status_title = {"ready": "Готов", "preparing": "Готовится"}
    for item, rendered in zip(items, material_rows):
        text = "".join(rendered["text"])
        assert source_title[item.source_type] in text
        assert role_title[item.role] in text
        expected_badge = "active" if item.status == "ready" else "warn"
        assert rendered["badges"] == [{"badge", expected_badge}]
        assert status_title[item.status] in text

    empty_parser = DetailsCardParser(empty_level.id)
    empty_parser.feed(page)
    empty_card = empty_parser.card()
    assert "Карточки материалов пока не добавлены." in empty_card
    assert 'catalog-material-list' not in empty_card

    difficulty = DifficultyParser()
    difficulty.feed(page)
    by_number = {
        number: next((d for d in difficulty.rows if f"catalog-difficulty-{number}" in d["class"]), None)
        for number in range(1, 6)
    }
    assert all(by_number.values())
    for number, badge in by_number.items():
        assert badge["label"] == f"Сложность {number} из 5"
        assert badge["role"] == "img"
        assert badge["bars"] == 5 and badge["filled"] == number
        assert f"catalog-difficulty-{number}" in badge["class"]
        assert DIFFICULTY_TITLES[number] in "".join(badge["text"])

    # no handles in readiness or archive views
    assert 'data-level-reorder' not in (await admin_client.get("/catalog/levels?direction=nutrition&readiness=ready")).text
    assert 'data-level-reorder' not in (await admin_client.get("/catalog/levels?direction=nutrition&removed=1")).text

    # Support can load /users but has no catalog.write permission.
    async with session_factory() as s:
        await create_admin(s, "supportqa", PASSWORD, role="support")
        await s.commit()
    other = create_app(settings=world.settings, session_factory=session_factory, clock=world.clock)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=other), base_url="http://testserver") as c:
        page_login = (await c.get("/login")).text
        token = re.search(r'name="csrf_token" value="([^"]+)"', page_login).group(1)
        assert (await c.post("/login", data={"username": "supportqa", "password": PASSWORD,
                                             "csrf_token": token, "next": "/users"})).status_code == 303
        users_page = await c.get("/users")
        assert users_page.status_code == 200
        support_csrf = re.search(r'name="csrf_token" value="([^"]+)"', users_page.text).group(1)
        support_body = await reorder_payload(session_factory, "nutrition", csrf=support_csrf, target=level)
        denied = await c.post(f"/catalog/levels/{level.id}/reorder", data=support_body)
        assert denied.status_code == 403
