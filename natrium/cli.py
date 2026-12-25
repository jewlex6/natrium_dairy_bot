"""Команды обслуживания: `natrium migrate [--seed]`, `natrium seed`, `natrium create-admin`, `natrium check`,
демо: `natrium demo-list | demo-seed | demo-prepare | demo-next-day | demo-food-diary` (только при DEMO_MODE=true)."""

import argparse
import asyncio
import getpass
import os
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config

from natrium.config import get_settings
from natrium.db import make_engine, make_session_factory
from natrium.seed.app_texts import client_json

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def alembic_config(database_url: str | None = None) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    if database_url:
        cfg.attributes["database_url"] = database_url
    return cfg


async def _with_session(fn):
    engine = make_engine(get_settings().database_url)
    try:
        async with make_session_factory(engine)() as session:
            result = await fn(session)
            await session.commit()
            return result
    finally:
        await engine.dispose()


def cmd_migrate(args: argparse.Namespace) -> int:
    command.upgrade(alembic_config(), args.revision)
    print(f"Миграции применены до {args.revision}")
    if args.seed:
        return cmd_seed(args)
    return 0


def cmd_seed(_: argparse.Namespace) -> int:
    from natrium.services.catalog import catalog_counts, seed_catalog

    async def run(session):
        report = await seed_catalog(session)
        return report, await catalog_counts(session)

    report, counts = asyncio.run(_with_session(run))
    print("Каталог загружен:", report.summary())
    print("В базе:", ", ".join(f"{k}={v}" for k, v in counts.items()))
    return 0


def cmd_rewards_rebuild(args: argparse.Namespace) -> int:
    """Пересобрать очки, серию и достижения по истории (идемпотентно, без сообщений пользователям)."""
    from sqlalchemy import select

    from natrium.clock import SystemClock
    from natrium.models import TelegramUser
    from natrium.services.rewards import rebuild_rewards

    async def run(session):
        ids = [args.user_id] if args.user_id else list((await session.scalars(select(TelegramUser.id))).all())
        now = SystemClock().now()
        return [(uid, await rebuild_rewards(session, uid, now)) for uid in ids]

    for uid, report in asyncio.run(_with_session(run)):
        print(f"user {uid}: очки {report.points}, серия {report.streak} (лучшая {report.best_streak}), "
              f"заморозки {report.freezes}, достижений {report.achievements}")
    return 0


def cmd_app_texts(args: argparse.Namespace) -> int:
    path = Path(args.output)
    path.write_text(client_json(), encoding="utf-8")
    print(f"Подписи Mini App записаны: {path}")
    return 0


def cmd_content_gaps(_: argparse.Namespace) -> int:
    """Список материалов со статусом «готовится» — по уровням и библиотеке."""
    from natrium.services.content import content_gaps

    rows = asyncio.run(_with_session(content_gaps))
    for where, role, source, title in rows:
        print(f"{where} | {role} | {source} | {title}")
    print(f"Всего недостающих материалов: {len(rows)}")
    return 0


def cmd_diary_reconcile(_: argparse.Namespace) -> int:
    from natrium.services.nutrition.reconcile import describe_mismatch, reconcile

    def compare(connection) -> tuple[int, int]:
        groups = failures = 0
        for row in reconcile(connection):
            groups += 1
            if row["mismatch"]:
                failures += 1
                print(describe_mismatch(row), file=sys.stderr)
        return groups, failures

    async def run(session):
        return await (await session.connection()).run_sync(compare)

    groups, failures = asyncio.run(_with_session(run))
    print(f"Дневник. Проверено групп по пользователю и дате: {groups}, расхождений: {failures}")
    return 1 if failures else 0


def _read_password(args: argparse.Namespace) -> str:
    if args.password_env:
        value = os.environ.get(args.password_env)
        if not value:
            raise SystemExit(f"Переменная {args.password_env} пуста")
        return value
    if not sys.stdin.isatty():
        raise SystemExit("Нет терминала: передай пароль через --password-env ИМЯ_ПЕРЕМЕННОЙ")
    first = getpass.getpass("Пароль: ")
    if first != getpass.getpass("Повтори пароль: "):
        raise SystemExit("Пароли не совпадают")
    return first


def cmd_create_admin(args: argparse.Namespace) -> int:
    from natrium.services.admins import DEFAULT_ADMIN_ROLE, AdminError, create_admin, set_password

    password = _read_password(args)

    async def run(session):
        if args.reset_password:
            return await set_password(session, args.username, password)
        return await create_admin(session, args.username, password, role=args.role or DEFAULT_ADMIN_ROLE)

    try:
        admin = asyncio.run(_with_session(run))
    except AdminError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    action = "Пароль обновлён" if args.reset_password else "Создан администратор"
    print(f"{action}: {admin.username}")
    return 0


def cmd_check(_: argparse.Namespace) -> int:
    from sqlalchemy import select

    from natrium.models import Level, LevelChallenge
    from natrium.seed.catalog_data import LEVELS
    from natrium.services.catalog import catalog_counts, ordered_levels
    from natrium.services.challenges import WEEKS

    expected_levels = {level["key"] for level in LEVELS}

    async def run(session):
        places = set((await session.execute(
            select(Level.key, LevelChallenge.week).join(LevelChallenge, LevelChallenge.level_id == Level.id)
        )).all())
        return await catalog_counts(session), await ordered_levels(session), places

    counts, levels, places = asyncio.run(_with_session(run))
    print("В базе:", ", ".join(f"{k}={v}" for k, v in counts.items()))
    for lvl in levels:
        target = "/".join(map(str, lvl.target_choices)) if lvl.target_choices else str(lvl.target_per_week)
        print(f"  {lvl.direction_code:<9} {lvl.position}  {lvl.key:<30} {lvl.cadence:<6} цель {target}  {lvl.title}")
    missing_levels = expected_levels - {level.key for level in levels}
    missing_challenges = {key for key in expected_levels for week in WEEKS if (key, week) not in places}
    if missing_levels:
        print("Отсутствуют уровни:", ", ".join(sorted(missing_levels)), file=sys.stderr)
    if missing_challenges:
        print("Нет мест мини-челленджей у уровней:", ", ".join(sorted(missing_challenges)), file=sys.stderr)
    return 2 if missing_levels or missing_challenges else 0


# --- демо (этап 06) -------------------------------------------------------------------------------------------------

def _demo_banner() -> int | None:
    """Проверка DEMO_MODE и предупреждение про имя базы. Возвращает код возврата, если команду выполнять нельзя."""
    from sqlalchemy.engine import make_url

    settings = get_settings()
    if not settings.demo_mode:
        print("Демо-команды работают только при DEMO_MODE=true (демо-окружение). "
              "Запустите так: DEMO_MODE=true natrium <команда>.", file=sys.stderr)
        return 2
    name = make_url(settings.database_url).database or ""
    print(f"База: {name}")
    if "demo" not in name.lower():
        print(f"Внимание: в имени базы «{name}» нет «demo». Рекомендуем изолированную базу (например, natrium_demo): "
              "демо-команды стирают данные выбранных учеников.", file=sys.stderr)
    return None


async def _demo_user(session, args: argparse.Namespace):
    """Ученик по --user-id или --telegram-id (при отсутствии создаётся демо-профиль). DemoError — отказ."""
    from sqlalchemy import select

    from natrium.clock import SystemClock
    from natrium.models import TelegramUser
    from natrium.services.demo import DemoError
    from natrium.services.users import TelegramIdentity, register_user

    mark = getattr(args, "mark_demo", False)
    if getattr(args, "user_id", None) is not None:
        user = await session.get(TelegramUser, args.user_id)
        if user is None:
            raise DemoError(f"Ученик с id {args.user_id} не найден.")
    else:
        user = await session.scalar(select(TelegramUser).where(TelegramUser.telegram_id == args.telegram_id))
        if user is None:
            user, _ = await register_user(
                session, TelegramIdentity(telegram_id=args.telegram_id, username="demo_tester",
                                          first_name=getattr(args, "name", None) or "Демо Тест"),
                now=SystemClock().now(), default_timezone=get_settings().default_timezone)
            user.is_demo = True
    if not user.is_demo:
        if not mark:
            raise DemoError(f"Ученик {user.id} (telegram_id {user.telegram_id}) не помечен как «демо»: "
                            "демо-подготовка сотрёт его данные. Если это тестовый аккаунт, добавьте --mark-demo.")
        user.is_demo = True
    return user


def _run_demo(fn) -> int:
    from natrium.services.demo import DemoError

    code = _demo_banner()
    if code is not None:
        return code
    try:
        return asyncio.run(_with_session(fn))
    except DemoError as exc:
        print(f"Отказ: {exc}", file=sys.stderr)
        return 1


def cmd_demo_list(_: argparse.Namespace) -> int:
    from sqlalchemy import select

    from natrium.models import DemoState, TelegramUser
    from natrium.services.demo import SCENARIOS

    async def run(session):
        print("Сценарии:")
        for sc in SCENARIOS.values():
            print(f"  {sc.key:<14} {sc.title} — {sc.description}")
        print("  next_day       Следующий день (команда demo-next-day)")
        rows = (await session.execute(
            select(TelegramUser, DemoState).outerjoin(DemoState, DemoState.user_id == TelegramUser.id)
            .where(TelegramUser.is_demo.is_(True)).order_by(TelegramUser.id))).all()
        print(f"Демо-ученики ({len(rows)}):")
        for user, state in rows:
            prepared = state.scenario if state and state.scenario else "не подготовлен"
            when = f", {state.prepared_at:%d.%m.%Y %H:%M}" if state and state.prepared_at else ""
            print(f"  id {user.id:<5} telegram_id {user.telegram_id:<12} {user.display_name} — {prepared}{when}")
        return 0

    return _run_demo(run)


def cmd_demo_seed(_: argparse.Namespace) -> int:
    """Создаёт или заново готовит 4 вымышленных демо-профиля (идемпотентно)."""
    from sqlalchemy import select

    from natrium.clock import SystemClock
    from natrium.models import TelegramUser
    from natrium.services.demo import SCENARIOS, DemoError
    from natrium.services.demo.constants import SEED_PROFILES
    from natrium.services.users import TelegramIdentity, register_user

    async def run(session):
        settings, now = get_settings(), SystemClock().now()
        for key, telegram_id, name, username in SEED_PROFILES:
            existing = await session.scalar(select(TelegramUser).where(TelegramUser.telegram_id == telegram_id))
            if existing is not None and not existing.is_demo:
                raise DemoError(f"Telegram ID {telegram_id} занят учеником без пометки «демо».")
            user, _created = await register_user(
                session, TelegramIdentity(telegram_id=telegram_id, username=username, first_name=name),
                now=now, default_timezone=settings.default_timezone)
            user.is_demo = True
            await session.flush()
            message = await SCENARIOS[key].prepare(session, user, now, settings)
            print(f"{name} (id {user.id}, telegram_id {telegram_id}): {message}")
        return 0

    return _run_demo(run)


def cmd_demo_prepare(args: argparse.Namespace) -> int:
    from natrium.clock import SystemClock
    from natrium.services.demo import SCENARIOS, DemoError

    async def run(session):
        if args.scenario not in SCENARIOS:
            raise DemoError(f"Нет сценария «{args.scenario}». Доступны: {', '.join(SCENARIOS)}.")
        user = await _demo_user(session, args)
        print(f"Ученик: id {user.id}, telegram_id {user.telegram_id}, {user.display_name}")
        print(await SCENARIOS[args.scenario].prepare(session, user, SystemClock().now(), get_settings()))
        return 0

    return _run_demo(run)


def cmd_demo_next_day(args: argparse.Namespace) -> int:
    from natrium.clock import SystemClock
    from natrium.services.demo import request_next_day

    async def run(session):
        user = await _demo_user(session, args)
        print(await request_next_day(session, user, SystemClock().now(), get_settings()))
        return 0

    return _run_demo(run)


def cmd_demo_food_diary(args: argparse.Namespace) -> int:
    from natrium.clock import SystemClock
    from natrium.services.demo import open_food_diary

    async def run(session):
        user = await _demo_user(session, args)
        print(await open_food_diary(session, user, SystemClock().now(), get_settings()))
        return 0

    return _run_demo(run)


def _add_user_args(p: argparse.ArgumentParser, *, name: bool = False) -> None:
    who = p.add_mutually_exclusive_group(required=True)
    who.add_argument("--user-id", type=int, help="id ученика в базе")
    who.add_argument("--telegram-id", type=int, help="Telegram ID (если ученика нет — создаётся демо-профиль)")
    if name:
        p.add_argument("--name", help="Имя нового демо-профиля (с --telegram-id)")
    p.add_argument("--mark-demo", action="store_true", help="Явно пометить существующего ученика как «демо»")


def main(argv: list[str] | None = None) -> int:
    from natrium.services.admins import ADMIN_ROLES

    parser = argparse.ArgumentParser(prog="natrium", description="Обслуживание Натриума")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("migrate", help="Применить миграции Alembic")
    p.add_argument("--revision", default="head")
    p.add_argument("--seed", action="store_true", help="После миграций загрузить каталог и тексты")
    p.set_defaults(func=cmd_migrate)

    p = sub.add_parser("diary-reconcile", help="Сверить состав записей дневника с JSON-зеркалом")
    p.set_defaults(func=cmd_diary_reconcile)

    p = sub.add_parser("seed", help="Загрузить каталог и тексты (правки админа сохраняются)")
    p.set_defaults(func=cmd_seed)

    p = sub.add_parser("create-admin", help="Создать администратора админки")
    p.add_argument("--username", required=True)
    p.add_argument("--password-env", help="Взять пароль из переменной окружения с этим именем")
    action = p.add_mutually_exclusive_group()
    action.add_argument("--role", choices=ADMIN_ROLES, help="Роль новой учётной записи (по умолчанию admin)")
    action.add_argument("--reset-password", action="store_true", help="Сменить пароль существующего админа")
    p.set_defaults(func=cmd_create_admin)

    p = sub.add_parser("check", help="Показать содержимое каталога")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("rewards-rebuild", help="Пересобрать очки, серию и достижения по истории (идемпотентно)")
    p.add_argument("--user-id", type=int, help="Только этот пользователь (id в базе); по умолчанию — все")
    p.set_defaults(func=cmd_rewards_rebuild)

    p = sub.add_parser("app-texts", help="Обновить miniapp/src/texts.json по реестру подписей")
    p.add_argument("--output", default="miniapp/src/texts.json")
    p.set_defaults(func=cmd_app_texts)

    p = sub.add_parser("content-gaps", help="Недостающие материалы (status = preparing)")
    p.set_defaults(func=cmd_content_gaps)

    p = sub.add_parser("demo-list", help="Демо: сценарии и демо-ученики (нужен DEMO_MODE=true)")
    p.set_defaults(func=cmd_demo_list)

    p = sub.add_parser("demo-seed", help="Демо: создать или заново подготовить 4 вымышленных демо-профиля")
    p.set_defaults(func=cmd_demo_seed)

    p = sub.add_parser("demo-prepare", help="Демо: подготовить сценарий выбранному ученику")
    p.add_argument("scenario", help="Ключ сценария (см. demo-list)")
    _add_user_args(p, name=True)
    p.set_defaults(func=cmd_demo_prepare)

    p = sub.add_parser("demo-next-day", help="Демо: «Следующий день» для демо-ученика")
    _add_user_args(p)
    p.set_defaults(func=cmd_demo_next_day)

    p = sub.add_parser("demo-food-diary", help="Демо: открыть пищевой дневник демо-ученику без сброса")
    _add_user_args(p)
    p.set_defaults(func=cmd_demo_food_diary)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
