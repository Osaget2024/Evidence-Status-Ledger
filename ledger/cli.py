"""Command line: `python -m ledger <init-db | seed-demo | serve | check>`."""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from dataclasses import replace
from pathlib import Path

from .app import build_app
from .config import ROOT, Settings

DEMO_DIR = ROOT / "data" / "synthetic" / "demo"
DEMO_USERS = [  # (user_id, display name, role, matters)
    ("intake1", "Ines Intake (demo)", "intake", ["M-1001"]),
    ("paralegal1", "Pat Paralegal (demo)", "paralegal", ["M-1001"]),
    ("paralegal2", "Parker Paralegal (demo)", "paralegal", ["M-1001"]),
    ("attorney1", "Alex Attorney (demo)", "attorney", ["M-1001"]),
    ("compliance1", "Casey Compliance (demo)", "compliance", ["M-1001"]),
    ("outsider1", "Olive Outsider (demo, other matter only)", "paralegal", ["M-2002"]),
]


def _reset_db(path: str) -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(path + suffix)
        except FileNotFoundError:
            pass


def seed_demo(settings: Settings, reset: bool) -> int:
    if reset and settings.db_path != ":memory:":
        _reset_db(settings.db_path)
    seed_settings = replace(settings, background_extraction=False)  # run extraction inline while seeding
    app = build_app(seed_settings)
    try:
        return _seed(app, settings)
    finally:
        app.db.close()


def _seed(app, settings: Settings) -> int:
    if app.db.one("SELECT 1 AS x FROM matter WHERE matter_id = 'M-1001'"):
        print("Demo data already present. Use `python -m ledger seed-demo --reset` to start over.")
        creds_file = Path(settings.db_path).with_name(".demo-credentials.json")
        if creds_file.exists():
            print(creds_file.read_text())
        return 0
    shared = os.environ.get("LEDGER_DEMO_PASSWORD")
    creds = {}
    for uid, name, role, matters in DEMO_USERS:
        creds[uid] = shared or secrets.token_urlsafe(9)
        app.auth.create_user(uid, name, role, creds[uid])
    app.auth.add_matter("M-1001", "Synthetic matter: roadway collision (fictional)")
    app.auth.add_matter("M-2002", "Synthetic matter: unrelated claim (fictional)")
    for uid, _, _, matters in DEMO_USERS:
        for m in matters:
            app.auth.assign(uid, m)

    token = app.auth.login("paralegal1", creds["paralegal1"])
    for path in sorted(DEMO_DIR.iterdir()):
        if path.suffix not in (".txt", ".png") or path.name.startswith("m2_"):
            continue
        res = app.intake.register_document(token, "M-1001", path.name, path.read_bytes(), "demo seed")
        out = app.pipeline.process(res.doc_id)
        print(f"  {path.name:38s} -> {out.status:9s} facts={out.facts}")
    other = app.auth.login("outsider1", creds["outsider1"])
    p = DEMO_DIR / "m2_other_matter_note.txt"
    res = app.intake.register_document(other, "M-2002", p.name, p.read_bytes(), "demo seed")
    app.pipeline.process(res.doc_id)

    creds_file = Path(settings.db_path).with_name(".demo-credentials.json")
    creds_file.write_text(json.dumps(creds, indent=2))
    print("\nDemo users (synthetic data only; stored in data/.demo-credentials.json, which git ignores):")
    for uid, name, role, matters in DEMO_USERS:
        print(f"  {uid:12s} {role:11s} password: {creds[uid]:14s} matters: {', '.join(matters)}")
    print("\nNext: python -m ledger serve   then open http://127.0.0.1:8080/")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ledger", description="Evidence-Status Ledger prototype")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-db", help="create an empty database")
    sd = sub.add_parser("seed-demo", help="load the synthetic demo story and print demo logins")
    sd.add_argument("--reset", action="store_true", help="delete the database first")
    sv = sub.add_parser("serve", help="run the web workbench")
    sv.add_argument("--host")
    sv.add_argument("--port", type=int)
    sub.add_parser("check", help="print configuration and verify the audit hash chain")
    args = parser.parse_args(argv)
    settings = Settings.from_env()

    if args.cmd == "seed-demo":
        return seed_demo(settings, args.reset)
    app = build_app(settings)
    try:
        if args.cmd == "init-db":
            print("database ready at", settings.db_path)
        elif args.cmd == "check":
            ok, bad = app.audit.verify_chain()
            print(f"python {sys.version.split()[0]} | db {settings.db_path} | extractor {settings.extractor} "
                  f"({app.extractor.model_version}) | audit chain {'intact' if ok else 'BROKEN at ' + str(bad)}")
            return 0 if ok else 1
        elif args.cmd == "serve":
            from .web import serve
            serve(app, args.host, args.port)
        return 0
    finally:
        app.db.close()
