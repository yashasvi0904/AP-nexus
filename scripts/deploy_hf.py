"""Deploy AP Nexus to a Hugging Face Docker Space.

    backend/.venv/Scripts/python scripts/deploy_hf.py --dry-run   # build the bundle, list it, upload nothing
    backend/.venv/Scripts/python scripts/deploy_hf.py             # create/update the Space and follow the build

Reads from backend/.env (never printed): HF_TOKEN (write token), optional HF_SPACE (default <user>/ap-nexus),
APN_GROQ_API_KEY / APN_GEMINI_API_KEY / model settings, and HF_DEMO_PASSWORD (generated and saved there on the
first run). The keys and the password become encrypted Space *secrets*; nothing secret is uploaded as a file.
Requires: pip install huggingface_hub
"""
from __future__ import annotations

import secrets
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = ROOT / "backend" / ".env"
DRY = "--dry-run" in sys.argv

EXCLUDE_DIRS = {".git", "node_modules", ".venv", "storage", "dist", "__pycache__", ".pytest_cache", ".idea", ".vscode"}
EXCLUDE_SUFFIX = (".pyc", ".db", ".db-wal", ".db-shm", ".log")
SECRET_KEYS = ("APN_GROQ_API_KEY", "APN_GEMINI_API_KEY", "APN_OPENAI_API_KEY")
VARIABLE_KEYS = ("APN_LLM_PROVIDER", "APN_LLM_FALLBACKS", "APN_GROQ_MODEL", "APN_GEMINI_MODEL", "APN_OPENAI_MODEL")
WORDS = ["amber", "birch", "cedar", "delta", "ember", "fjord", "grove", "harbor", "indigo", "juniper", "kestrel", "lumen",
         "maple", "nectar", "orbit", "pine", "quartz", "river", "sable", "tundra", "umber", "violet", "willow", "zephyr"]

FRONT_MATTER = """---
title: AP Nexus
emoji: 🧾
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 8000
pinned: false
short_description: Intelligent accounts-payable invoice processing (demo)
---

"""


def read_env() -> dict[str, str]:
    env: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def save_env_value(key: str, value: str) -> None:
    text = ENV_FILE.read_text(encoding="utf-8") if ENV_FILE.exists() else ""
    ENV_FILE.write_text(text.rstrip("\n") + f"\n{key}={value}\n", encoding="utf-8")


def build_bundle() -> Path:
    out = Path(tempfile.mkdtemp(prefix="apn-space-"))
    for src in ROOT.rglob("*"):
        rel = src.relative_to(ROOT)
        if any(part in EXCLUDE_DIRS for part in rel.parts) or src.is_dir():
            continue
        if src.name.startswith(".env") and src.name != ".env.example":
            continue  # never ship secrets
        if src.suffix in EXCLUDE_SUFFIX or rel.parts[0] == "docs" and src.name.startswith("evaluation_") and src.suffix == ".json":
            continue
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    (out / "README.md").write_text(FRONT_MATTER + readme, encoding="utf-8")
    return out


def main() -> None:
    env = read_env()
    bundle = build_bundle()
    files = sorted(p.relative_to(bundle).as_posix() for p in bundle.rglob("*") if p.is_file())
    size = sum((bundle / f).stat().st_size for f in files)
    print(f"bundle: {len(files)} files, {size / 1024 / 1024:.1f} MB")
    leaked = [f for f in files if f.rsplit("/", 1)[-1].startswith(".env") and not f.endswith(".env.example")]
    hits = []
    for f in files:
        p = bundle / f
        if p.stat().st_size < 2_000_000 and p.suffix in (".py", ".ts", ".tsx", ".json", ".md", ".yml", ".toml", ".txt", ".html", ".js"):
            text = p.read_text(encoding="utf-8", errors="ignore")
            for k in SECRET_KEYS + ("HF_TOKEN",):
                if env.get(k) and env[k] in text:
                    hits.append(f"{f} contains the value of {k}")
    if leaked or hits:
        sys.exit(f"REFUSING: secrets in bundle: {leaked + hits}")
    print("secret scan: clean (no .env files, no key values in any file)")
    if DRY:
        for f in files:
            print("  ", f)
        print(f"dry run — bundle left at {bundle}")
        return

    from huggingface_hub import HfApi

    token = env.get("HF_TOKEN")
    if not token:
        sys.exit("HF_TOKEN missing in backend/.env (create a Write token at https://huggingface.co/settings/tokens)")
    api = HfApi(token=token)
    user = api.whoami()["name"]
    space_id = env.get("HF_SPACE") or f"{user}/ap-nexus"
    password = env.get("HF_DEMO_PASSWORD")
    if not password:
        password = "-".join(secrets.choice(WORDS) for _ in range(3)) + "-" + str(secrets.randbelow(90) + 10)
        save_env_value("HF_DEMO_PASSWORD", password)
        print("generated a demo access password and saved it in backend/.env as HF_DEMO_PASSWORD")

    print(f"space: {space_id}")
    api.create_repo(space_id, repo_type="space", space_sdk="docker", private=False, exist_ok=True)
    for k in SECRET_KEYS:
        if env.get(k):
            api.add_space_secret(space_id, k, env[k])
            print(f"  secret set: {k}")
    api.add_space_secret(space_id, "APN_DEMO_PASSWORD", password)
    print("  secret set: APN_DEMO_PASSWORD")
    variables = {k: env[k] for k in VARIABLE_KEYS if env.get(k)}
    variables.update(APN_ENVIRONMENT="dev", APN_REQUIRE_AUTH="false", APN_LOG_JSON="true", APN_WARM_UP_OCR="true")
    for k, v in variables.items():
        api.add_space_variable(space_id, k, v)
    print(f"  variables set: {', '.join(variables)}")
    api.upload_folder(folder_path=str(bundle), repo_id=space_id, repo_type="space", delete_patterns=["**"],
                      commit_message="Deploy AP Nexus")
    print("uploaded — the Space is building (first build installs Node, Python deps and OCR models; ~10-20 min)")

    host = None
    try:
        host = api.space_info(space_id).host
    except Exception:  # noqa: BLE001
        pass
    url = f"https://{host}" if host else f"https://{space_id.replace('/', '-').replace('_', '-').replace('.', '-').lower()}.hf.space"
    t0, last = time.time(), None
    while time.time() - t0 < 45 * 60:
        stage = api.get_space_runtime(space_id).stage
        if stage != last:
            print(f"  [{int(time.time() - t0):4d}s] {stage}")
            last = stage
        if stage == "RUNNING":
            break
        if stage in ("BUILD_ERROR", "RUNTIME_ERROR", "CONFIG_ERROR", "NO_APP_FILE"):
            sys.exit(f"Space failed: {stage} — see the logs at https://huggingface.co/spaces/{space_id}?logs=build")
        time.sleep(15)
    print(f"\nLIVE: {url}\nSpace page: https://huggingface.co/spaces/{space_id}")


if __name__ == "__main__":
    main()
