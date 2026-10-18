"""Release / entity persistence, seeding from the BRD-derived seed, and service resolution."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
from pathlib import Path

import yaml

from idp_common.db import Database, dumps

from .models import KEY_FIELD, validate_entity

log = logging.getLogger("sdf.store")


def body_hash(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


STOP = {"of", "the", "and", "or", "for", "a", "an", "to", "in", "from", "by", "with", "on", "copy", "document", "certificate"}


GENERIC_TITLES = {"trade", "letter", "report", "certificate", "contract", "permit", "approval", "copy", "document", "plan"}


def doc_type_aliases(name_en: str, issuers: str = "") -> list[str]:
    """Title variants a document of this type may carry ('Trade / professional licence' -> 'Trade licence', ...).
    Parentheticals naming the issuer ('Demarcation report (Urban Planning)') are not titles."""
    out: list[str] = []
    parens = [p for p in re.findall(r"\(([^)]+)\)", name_en) if p.lower() not in issuers.lower()]
    base = re.sub(r"\s*\([^)]*\)", "", name_en).strip()
    parts = [p.strip() for p in re.split(r"\s+/\s+|/", base) if p.strip()]
    out.append(base)
    out += parts
    if len(parts) == 2:
        a, b = parts[0].split(), parts[1].split()
        out.append(" ".join(a + b[-1:]))           # 'Trade' + 'licence'
        if len(a) > 1:
            out.append(" ".join(a[:-1] + b))       # 'Surveillance camera' + 'monitoring contract'
    out += [p for p in parens if not re.fullmatch(r"[A-Z0-9 &.-]{1,6}", p) or len(p) >= 4]
    seen, res = set(), []
    for o in out:
        o = re.sub(r"\s+", " ", o).strip()
        words = o.lower().split()
        if not o or o.lower() in seen or (len(words) == 1 and (len(o) < 6 or o.lower() in GENERIC_TITLES)):
            continue
        seen.add(o.lower())
        res.append(o)
    return res


def doc_type_keywords(dt_: dict) -> list[str]:
    words = re.findall(r"[A-Za-z][A-Za-z&'-]{2,}", dt_.get("name_en", ""))
    kw = [w.lower() for w in words if w.lower() not in STOP]
    kw += [w for w in re.findall(r"[؀-ۿ]{3,}", dt_.get("name_ar", ""))]
    for m in re.findall(r"\(([^)]+)\)", dt_.get("name_en", "")):
        kw.append(m.lower())
    return sorted(set(kw))


class Store:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._resolve_cache: dict[tuple[str, str], dict] = {}

    # ------------------------------------------------------------------ releases
    async def releases(self) -> list[dict]:
        return await self.db.fetch_all(
            "SELECT r.*, (SELECT count(*) FROM entities e WHERE e.release_id=r.id AND e.kind='service') AS services "
            "FROM releases r ORDER BY r.created_at DESC")

    async def release(self, version: str) -> dict | None:
        return await self.db.fetch_one("SELECT * FROM releases WHERE version=:v", {"v": version})

    async def effective_release(self, at: dt.datetime | None = None) -> dict | None:
        at = at or dt.datetime.now(dt.timezone.utc)
        return await self.db.fetch_one(
            "SELECT * FROM releases WHERE status='approved' AND effective_from <= :t ORDER BY effective_from DESC, approved_at DESC LIMIT 1",
            {"t": at})

    async def clone(self, source_version: str, new_version: str, actor: str, notes: str = "") -> dict:
        src = await self.release(source_version)
        if not src:
            raise KeyError(source_version)
        async with self.db.begin() as c:
            row = await self.db.fetch_one(
                "INSERT INTO releases(version, status, notes, parent_id, created_by) VALUES (:v, 'draft', :n, :p, :a) RETURNING *",
                {"v": new_version, "n": notes, "p": src["id"], "a": actor}, conn=c)
            await self.db.execute(
                "INSERT INTO entities(release_id, kind, key, version, body, hash, updated_by) "
                "SELECT :new, kind, key, version, body, hash, updated_by FROM entities WHERE release_id=:old",
                {"new": row["id"], "old": src["id"]}, conn=c)
        self._resolve_cache.clear()
        return row

    async def set_status(self, version: str, status: str, actor: str, effective_from: dt.datetime | None = None) -> dict:
        rel = await self.release(version)
        if not rel:
            raise KeyError(version)
        if status == "submitted":
            if rel["status"] != "draft":
                raise ValueError("only drafts can be submitted")
            q = "UPDATE releases SET status='submitted', submitted_by=:a, submitted_at=now() WHERE id=:id RETURNING *"
        elif status == "approved":
            if rel["status"] not in ("submitted", "draft"):
                raise ValueError("release must be draft or submitted")
            content = await self.db.fetch_all("SELECT kind, key, hash FROM entities WHERE release_id=:id ORDER BY kind, key", {"id": rel["id"]})
            ch = body_hash({"e": [[r["kind"], r["key"], r["hash"]] for r in content]})
            await self.db.execute("UPDATE releases SET content_hash=:h WHERE id=:id", {"h": ch, "id": rel["id"]})
            q = ("UPDATE releases SET status='approved', approved_by=:a, approved_at=now(), "
                 "effective_from=COALESCE(:eff, now()) WHERE id=:id RETURNING *")
        elif status == "retired":
            q = "UPDATE releases SET status='retired' WHERE id=:id RETURNING *"
        elif status == "draft":
            if rel["status"] != "submitted":
                raise ValueError("only submitted releases can be sent back to draft")
            q = "UPDATE releases SET status='draft' WHERE id=:id RETURNING *"
        else:
            raise ValueError(status)
        self._resolve_cache.clear()
        return await self.db.fetch_one(q, {"a": actor, "id": rel["id"], "eff": effective_from})

    # ------------------------------------------------------------------ entities
    async def entities(self, release_id, kind: str) -> list[dict]:
        return await self.db.fetch_all(
            "SELECT key, version, body, updated_by, updated_at FROM entities WHERE release_id=:r AND kind=:k ORDER BY key",
            {"r": release_id, "k": kind})

    async def entity(self, release_id, kind: str, key: str) -> dict | None:
        return await self.db.fetch_one(
            "SELECT key, version, body, hash, updated_by, updated_at FROM entities WHERE release_id=:r AND kind=:k AND key=:key",
            {"r": release_id, "k": kind, "key": key})

    async def upsert(self, release: dict, kind: str, body: dict, actor: str, check_refs: bool = True) -> dict:
        if release["status"] != "draft":
            raise PermissionError("release is not a draft; clone it to make changes")
        clean = validate_entity(kind, body)
        key = clean[KEY_FIELD[kind]]
        if check_refs:
            await self._check_refs(release["id"], kind, clean)
        prev = await self.entity(release["id"], kind, key)
        if prev and kind == "service":
            # bump rule versions for changed rules (decisions record rule_id + version)
            old = {r["rule_id"]: r for r in prev["body"].get("rules", [])}
            for r in clean["rules"]:
                o = old.get(r["rule_id"])
                if o and any(o.get(f) != r.get(f) for f in ("expression", "condition", "on_fail", "error_code", "active", "class")):
                    r["version"] = int(o.get("version", 1)) + 1
                elif o:
                    r["version"] = int(o.get("version", 1))
        h = body_hash(clean)
        if prev and prev["hash"] == h:
            return {"key": key, "version": prev["version"], "unchanged": True, "body": clean}
        version = (prev["version"] + 1) if prev else 1
        async with self.db.begin() as c:
            await self.db.execute(
                "INSERT INTO entities(release_id, kind, key, version, body, hash, updated_by) "
                "VALUES (:r,:k,:key,:v,CAST(:b AS jsonb),:h,:a) ON CONFLICT (release_id, kind, key) DO UPDATE SET "
                "version=EXCLUDED.version, body=EXCLUDED.body, hash=EXCLUDED.hash, updated_by=EXCLUDED.updated_by, updated_at=now()",
                {"r": release["id"], "k": kind, "key": key, "v": version, "b": clean, "h": h, "a": actor}, conn=c)
            await self.db.execute(
                "INSERT INTO entity_history(release_id, kind, key, version, change_type, body, changed_by) "
                "VALUES (:r,:k,:key,:v,:t,CAST(:b AS jsonb),:a)",
                {"r": release["id"], "k": kind, "key": key, "v": version, "t": "update" if prev else "create", "b": clean, "a": actor}, conn=c)
        self._resolve_cache.clear()
        return {"key": key, "version": version, "body": clean}

    async def delete(self, release: dict, kind: str, key: str, actor: str) -> bool:
        if release["status"] != "draft":
            raise PermissionError("release is not a draft")
        n = await self.db.execute("DELETE FROM entities WHERE release_id=:r AND kind=:k AND key=:key",
                                  {"r": release["id"], "k": kind, "key": key})
        if n:
            await self.db.execute("INSERT INTO entity_history(release_id, kind, key, version, change_type, changed_by) "
                                  "VALUES (:r,:k,:key,0,'delete',:a)", {"r": release["id"], "k": kind, "key": key, "a": actor})
        self._resolve_cache.clear()
        return bool(n)

    async def _check_refs(self, release_id, kind: str, body: dict) -> None:
        if kind != "service":
            return
        dts = {r["key"] for r in await self.db.fetch_all("SELECT key FROM entities WHERE release_id=:r AND kind='doc_type'", {"r": release_id})}
        errs = {r["key"] for r in await self.db.fetch_all("SELECT key FROM entities WHERE release_id=:r AND kind='error_code'", {"r": release_id})}
        problems = []
        roles = set()
        for d in body["documents"]:
            if d["role"] in roles:
                problems.append(f"duplicate document role {d['role']}")
            roles.add(d["role"])
            for t in [d["doc_type_id"]] + d.get("accepted_doc_types", []):
                if t and t not in dts:
                    problems.append(f"document {d['role']}: unknown doc type {t}")
        for r in body["rules"]:
            if r["error_code"] and r["error_code"] not in errs:
                problems.append(f"rule {r['rule_id']}: unknown error code {r['error_code']}")
            if r.get("expression"):
                for role in re.findall(r"doc\('([A-Z0-9_]+)'\)", r["expression"]):
                    if role not in roles:
                        problems.append(f"rule {r['rule_id']}: references unknown document role {role}")
        if problems:
            raise ValueError("; ".join(problems))

    # ------------------------------------------------------------------ resolution (used by adjudication)
    async def resolve(self, service_id: str, at: dt.datetime | None, version: str | None) -> dict:
        rel = await (self.release(version) if version else self.effective_release(at))
        if not rel:
            raise LookupError("no approved SDF release effective on the submission date")
        if version and rel["status"] not in ("approved", "retired", "draft", "submitted"):
            raise LookupError(f"release {version} not usable")
        ck = (str(rel["id"]), service_id)
        if ck in self._resolve_cache and rel["status"] in ("approved", "retired"):
            return self._resolve_cache[ck]
        svc = await self.entity(rel["id"], "service", service_id)
        if not svc:
            raise KeyError(service_id)
        s = svc["body"]
        types = set()
        for d in s["documents"]:
            types.add(d["doc_type_id"])
            types.update(d.get("accepted_doc_types") or [])
        rows = await self.db.fetch_all("SELECT kind, key, version, body FROM entities WHERE release_id=:r AND kind <> 'service'",
                                       {"r": rel["id"]})
        bundle = {
            "release": {"version": rel["version"], "id": str(rel["id"]), "status": rel["status"],
                        "effective_from": rel["effective_from"].isoformat() if rel["effective_from"] else None,
                        "content_hash": rel.get("content_hash")},
            "service": {**s, "version": svc["version"]},
            "doc_types": {r["key"]: r["body"] for r in rows if r["kind"] == "doc_type" and r["key"] in types},
            "doc_type_catalog": [{"doc_type_id": r["key"], "name_en": r["body"]["name_en"], "category": r["body"].get("category")}
                                 for r in rows if r["kind"] == "doc_type"],
            "parameters": {},
            "parameter_names": {},
            "lists": {r["key"]: r["body"]["values"] for r in rows if r["kind"] == "list"},
            "global_rules": sorted([r["body"] | {"version": r["version"]} for r in rows if r["kind"] == "global_rule"], key=lambda x: x["rule_id"]),
            "error_codes": {r["key"]: r["body"] for r in rows if r["kind"] == "error_code"},
        }
        for r in rows:
            if r["kind"] == "parameter":
                b = r["body"]
                val = s.get("parameters", {}).get(b["param_id"], s.get("parameters", {}).get(b["name"], b["value"]))
                bundle["parameters"][b["param_id"]] = val
                bundle["parameters"][b["name"]] = val
                bundle["parameter_names"][b["param_id"]] = b["name"]
        if rel["status"] in ("approved", "retired"):
            self._resolve_cache[ck] = bundle
        return bundle

    # ------------------------------------------------------------------ seeding
    async def seed_if_empty(self, seed_dir: Path, expressions_dir: Path) -> str | None:
        if await self.db.fetch_val("SELECT count(*) FROM releases"):
            return None
        load = lambda n: json.loads((seed_dir / f"{n}.json").read_text(encoding="utf-8"))  # noqa: E731
        meta = load("services")["meta"]
        version = meta.get("sdf_version", "0.4.0")
        overrides = {"services": {}, "lists": {}, "global_rules": [], "error_codes": [], "doc_types": {}}
        for f in sorted(expressions_dir.glob("*.yaml")):
            y = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
            for sid, o in (y.get("services") or {}).items():
                overrides["services"].setdefault(sid, {"rules": {}})["rules"].update(o.get("rules") or {})
            overrides["lists"].update(y.get("lists") or {})
            overrides["global_rules"] += y.get("global_rules") or []
            overrides["error_codes"] += y.get("error_codes") or []
            overrides["doc_types"].update(y.get("doc_types") or {})
        rel = await self.db.fetch_one(
            "INSERT INTO releases(version, status, notes, created_by, approved_by, approved_at, effective_from) "
            "VALUES (:v, 'draft', :n, 'seed', 'seed', now(), '2026-01-01T00:00:00+04:00') RETURNING *",
            {"v": version, "n": f"Seeded from {meta.get('source')} (BRD v{meta.get('brd_version')})"})
        rows = []

        def add(kind: str, body: dict) -> None:
            clean = validate_entity(kind, body)
            rows.append({"r": rel["id"], "k": kind, "key": clean[KEY_FIELD[kind]], "b": dumps(clean), "h": body_hash(clean)})

        for d in load("doc_types")["items"]:
            d["keywords"] = doc_type_keywords(d)
            d["aliases"] = doc_type_aliases(d["name_en"], d.get("accepted_issuers", "")) + list((overrides["doc_types"].get(d["doc_type_id"]) or {}).get("aliases") or [])
            add("doc_type", d)
        for p in load("parameters")["items"]:
            add("parameter", p)
        for li in load("lists")["items"]:
            o = overrides["lists"].get(li["list_id"])
            if o:
                li["values"] = o.get("values", li["values"])
                li["status"] = o.get("status", li["status"])
            add("list", li)
        for g in load("global_rules")["items"] + overrides["global_rules"]:
            add("global_rule", g)
        for e in load("error_codes")["items"] + overrides["error_codes"]:
            add("error_code", e)
        n_dsl = 0
        for s in load("services")["items"]:
            o = overrides["services"].get(s["service_id"], {}).get("rules", {})
            for r in s["rules"]:
                if r["rule_id"] in o:
                    r["expression"] = o[r["rule_id"]]
                    n_dsl += 1
            add("service", s)
        await self.db.execute_many(
            "INSERT INTO entities(release_id, kind, key, version, body, hash, updated_by) VALUES (:r,:k,:key,1,CAST(:b AS jsonb),:h,'seed')",
            rows)
        await self.set_status(version, "approved", "seed", dt.datetime(2026, 1, 1, tzinfo=dt.timezone(dt.timedelta(hours=4))))
        log.info("seeded SDF release %s: %d entities, %d DSL expressions", version, len(rows), n_dsl)
        return version
