"""Command line: `python -m app.cli init-db | reset-demo`  (run from backend/)."""
from __future__ import annotations

import argparse
import json

from alembic import command
from alembic.config import Config

from app.core.config import BACKEND_DIR, get_settings
from app.db.session import SessionLocal, init_engine


def run_migrations(database_url: str) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    cfg.attributes["configure_logger"] = False  # keep our JSON logging
    command.upgrade(cfg, "head")


def init_db() -> dict[str, int]:
    from app.seed.loader import seed_master_data

    settings = get_settings()
    settings.ensure_dirs()
    run_migrations(settings.database_url)
    init_engine(settings.database_url)
    with SessionLocal() as db:
        return seed_master_data(db, settings.data_dir)


def main() -> None:
    parser = argparse.ArgumentParser(prog="app.cli")
    parser.add_argument("command", choices=["init-db", "reset-demo", "seed-demo-history"])
    args = parser.parse_args()
    if args.command == "init-db":
        counts = init_db()
        print(json.dumps({"migrated": True, "seeded": counts or "already seeded"}, indent=2))
    elif args.command == "seed-demo-history":
        from app.seed.demo_history import seed_ec4_history

        init_db()
        print(json.dumps(seed_ec4_history(get_settings()), indent=2, default=str))
    else:
        from app.seed.loader import reset_demo

        settings = get_settings()
        init_db()
        with SessionLocal() as db:
            print(json.dumps({"reset": True, "seeded": reset_demo(db, settings)}, indent=2))


if __name__ == "__main__":
    main()
