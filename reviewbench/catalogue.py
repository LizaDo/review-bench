"""Catalogue context: models with dated prices, reviewers with immutable versions.

Models come from catalog/models.yaml. Syncing adds a new price row when a price changes; old rows stay,
so every trial keeps the price it was charged at.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .execution.builtin import BUILTINS, code_hash

KINDS = ("prompt", "rules", "product_api", "product_app")
KEY_ENV_RE = re.compile(r"[A-Z][A-Z0-9_]*_API_KEY")


def load_yaml(path: Path) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def sync_models(con, catalog_path: Path, today: dt.date | None = None) -> dict:
    cat = load_yaml(catalog_path)
    checked = str(cat.get("checked") or (today or dt.date.today()))
    providers = cat["providers"]
    added_models = new_prices = 0
    for m in cat["models"]:
        p = providers[m["provider"]]
        effort = m.get("effort") or {}
        row = {
            "id": m["id"], "provider": m["provider"], "tier": m["tier"],
            "adapter": m.get("adapter", p["adapter"]),
            "base_url": m.get("base_url", p.get("base_url")),
            "key_env": m.get("key_env", p.get("key_env")),
            "batch_api": int(bool(p.get("batch_api")) and "batch" in m["price"]),
            "effort_levels": json.dumps(effort.get("levels", [])),
            "default_effort": effort.get("default"),
            "effort_verified": int(effort.get("verified", True)),
            "open_weight": int(m["provider"] == "open_weight"),
            "retired_on": m.get("retired_on"),
        }
        exists = con.execute("SELECT 1 FROM catalogue_model WHERE id = ?", (m["id"],)).fetchone()
        cols = list(row)
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols if c != "id")
        con.execute(f"INSERT INTO catalogue_model ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
                    f"ON CONFLICT (id) DO UPDATE SET {updates}", tuple(row.values()))
        added_models += 0 if exists else 1
        prices = [(checked, m["price"])]
        for key, value in m.items():
            if key.startswith("price_from_"):
                prices.append((key.removeprefix("price_from_").replace("_", "-"), value))
        for valid_from, pr in prices:
            new_prices += _add_price(con, m["id"], valid_from, pr)
    con.commit()
    return {"models": len(cat["models"]), "new_models": added_models, "new_price_rows": new_prices}


def _add_price(con, model_id: str, valid_from: str, pr: dict) -> int:
    last = con.execute(
        "SELECT * FROM catalogue_model_price WHERE model_id = ? AND valid_from <= ? "
        "ORDER BY valid_from DESC LIMIT 1", (model_id, valid_from)).fetchone()
    same = last and (last["input_per_mtok"], last["output_per_mtok"], last["cached_per_mtok"],
                     last["batch_factor"]) == (pr["input"], pr["output"], pr.get("cached_input"),
                                               pr.get("batch", 1.0))
    if same:
        return 0
    con.execute(
        "INSERT OR IGNORE INTO catalogue_model_price "
        "(model_id, valid_from, input_per_mtok, cached_per_mtok, output_per_mtok, batch_factor) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (model_id, valid_from, pr["input"], pr.get("cached_input"), pr["output"], pr.get("batch", 1.0)))
    con.execute("UPDATE catalogue_model_price SET valid_to = ? WHERE model_id = ? AND valid_from < ? "
                "AND valid_to IS NULL", (valid_from, model_id, valid_from))
    return 1


def price_on(con, model_id: str, day: str):
    return con.execute(
        "SELECT * FROM catalogue_model_price WHERE model_id = ? AND valid_from <= ? "
        "AND (valid_to IS NULL OR valid_to > ?) ORDER BY valid_from DESC LIMIT 1",
        (model_id, day, day)).fetchone()


def model(con, model_id: str):
    row = con.execute("SELECT * FROM catalogue_model WHERE id = ?", (model_id,)).fetchone()
    if not row:
        raise ValueError(f"model {model_id!r} is not in the catalogue; run `catalog sync`")
    return row


def models(con):
    return con.execute("SELECT * FROM catalogue_model ORDER BY provider, id").fetchall()


def efforts_of(model_row) -> list[str]:
    return json.loads(model_row["effort_levels"])


def is_local(url: str | None) -> bool:
    return bool(url) and urlsplit(url).hostname in ("127.0.0.1", "localhost", "::1")


def destination(con, content: dict, model_id: str | None) -> str | None:
    """Who outside receives source code when this configuration runs. None = nobody."""
    if content["kind"] == "prompt":
        row = model(con, model_id)
        return None if is_local(row["base_url"]) else f"{row['provider']} ({urlsplit(row['base_url'] or '').hostname})"
    if content["kind"] == "product_api":
        return None if is_local(content["endpoint"]) else urlsplit(content["endpoint"]).hostname
    if content["kind"] == "product_app":
        return f"sandbox repository {content['sandbox_repo']}"
    return None


def register_reviewer(con, spec: dict, base_dir: Path | None = None) -> str:
    """Store a reviewer and its version. The version id is a hash of the content: a changed prompt or
    rule set is a new version, never an edit."""
    kind = spec.get("kind")
    rid = str(spec.get("id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}", rid):
        raise ValueError("give the reviewer a short name: letters, digits, spaces, dots, dashes")
    if kind == "prompt":
        text = spec.get("prompt")
        if spec.get("prompt_file") and base_dir is not None:
            text = (base_dir / spec["prompt_file"]).read_text(encoding="utf-8")
        if not text or not text.strip():
            raise ValueError(f"reviewer {rid}: a prompt reviewer needs its prompt text")
        if "{diff}" not in text:
            raise ValueError(f"reviewer {rid}: the prompt must contain {{diff}}, or the model never sees the change")
        # The same prompt typed into the page and read from a file is one version, so its results are reused.
        content = {"prompt": text.replace("\r\n", "\n").strip()}
    elif kind == "rules":
        if spec.get("builtin") not in BUILTINS:
            raise ValueError(f"unknown rule set {spec.get('builtin')!r}; known: {', '.join(BUILTINS)}")
        content = {"builtin": spec["builtin"], "code": code_hash(spec["builtin"])}
    elif kind == "product_api":
        endpoint = str(spec.get("endpoint") or "")
        if urlsplit(endpoint).scheme != "https" and not (endpoint.startswith("http://") and is_local(endpoint)):
            raise ValueError(f"reviewer {rid}: the endpoint must be an https address")
        if spec.get("key_env") and not KEY_ENV_RE.fullmatch(spec["key_env"]):
            raise ValueError(f"reviewer {rid}: name the key variable like VENDOR_API_KEY")
        per = spec.get("price_per_case_usd")
        content = {"endpoint": endpoint, "key_env": spec.get("key_env") or None,
                   "version": str(spec.get("version") or ""), "price_per_case_usd": None if per in (None, "") else float(per)}
    elif kind == "product_app":
        content = {"sandbox_repo": spec["sandbox_repo"]}
    else:
        raise ValueError(f"reviewer {rid}: kind must be one of {', '.join(KINDS)}")
    known = con.execute("SELECT kind FROM catalogue_reviewer WHERE id = ?", (rid,)).fetchone()
    if known and known["kind"] != kind:
        raise ValueError(f"the name {rid!r} already belongs to a reviewer of another kind ({known['kind']})")
    body = json.dumps({"kind": kind, **content}, sort_keys=True)
    version_id = f"{rid}@{hashlib.sha256(body.encode()).hexdigest()[:10]}"
    con.execute("INSERT OR IGNORE INTO catalogue_reviewer (id, name, kind) VALUES (?, ?, ?)", (rid, spec.get("name", rid), kind))
    con.execute("INSERT OR IGNORE INTO catalogue_reviewer_version (id, reviewer_id, content) VALUES (?, ?, ?)",
                (version_id, rid, body))
    return version_id


def version(con, version_id: str):
    row = con.execute("SELECT * FROM catalogue_reviewer_version WHERE id = ?", (version_id,)).fetchone()
    if not row:
        raise ValueError(f"no reviewer version {version_id}")
    return row
