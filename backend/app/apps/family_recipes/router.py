"""Family Recipes & Meal-Prep Calculator (9+) — SQLite WAL transactional storage, cookware/time filters & merged grocery list."""
from __future__ import annotations

import json
import sqlite3
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, ensure_service_access, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/recipes", tags=["family-recipes"])

APP_DATA_DIR = DATA_DIR / "family_recipes"
LEGACY_STORE_FILE = APP_DATA_DIR / "store.json"
RECIPES_DB = APP_DATA_DIR / "recipes.db"

DEFAULT_STORE: Dict[str, Any] = {
    "recipes": [
        {
            "id": "rec1",
            "title": "香煎鸡胸配西兰花",
            "cookware": "平底锅",
            "prep_minutes": 18,
            "base_servings": 1,
            "calories_per_serving": 420,
            "protein_per_serving": 48,
            "ingredients": [
                {"name": "鸡胸肉（生重）", "amount": 200, "unit": "g"},
                {"name": "西兰花", "amount": 150, "unit": "g"},
                {"name": "橄榄油", "amount": 10, "unit": "ml"},
                {"name": "黑胡椒与海盐", "amount": 3, "unit": "g"},
            ],
            "steps": "1. 鸡胸肉片薄加海盐黑胡椒腌制 10 分钟。\n2. 平底锅刷橄榄油中小火每面煎 3 分钟。\n3. 同锅加少量水焖熟西兰花即可装盘。",
        },
        {
            "id": "rec2",
            "title": "电饭煲香菇滑鸡焖饭",
            "cookware": "电饭煲",
            "prep_minutes": 35,
            "base_servings": 2,
            "calories_per_serving": 560,
            "protein_per_serving": 38,
            "ingredients": [
                {"name": "去骨鸡腿肉（生重）", "amount": 320, "unit": "g"},
                {"name": "大米（生重）", "amount": 180, "unit": "g"},
                {"name": "鲜香菇", "amount": 120, "unit": "g"},
                {"name": "生抽", "amount": 20, "unit": "ml"},
            ],
            "steps": "1. 鸡腿肉切块加生抽拌匀，香菇切片。\n2. 大米洗净入电饭煲加平时 8 成水量，铺上鸡肉与香菇。\n3. 按标准煮饭键，跳闸后焖 5 分钟拌匀。",
        },
        {
            "id": "rec3",
            "title": "烤三文鱼配芦笋",
            "cookware": "烤箱",
            "prep_minutes": 20,
            "base_servings": 1,
            "calories_per_serving": 490,
            "protein_per_serving": 42,
            "ingredients": [
                {"name": "三文鱼排（生重）", "amount": 180, "unit": "g"},
                {"name": "芦笋", "amount": 120, "unit": "g"},
                {"name": "橄榄油", "amount": 10, "unit": "ml"},
                {"name": "柠檬", "amount": 0.5, "unit": "个"},
            ],
            "steps": "1. 烤箱预热 200°C。\n2. 三文鱼与芦笋刷橄榄油撒海盐，铺在烤盘上。\n3. 烤 14 分钟取出挤柠檬汁。",
        },
    ],
    "shopping": [
        {"id": "shop1", "name": "鸡胸肉（生重）", "amount": 600, "unit": "g", "done": False},
        {"id": "shop2", "name": "西兰花", "amount": 450, "unit": "g", "done": False},
    ],
}


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    ensure_service_access("family-recipes", identity, db)


def _normalize_ingredients(raw_ings: Any) -> List[Dict[str, Any]]:
    norm_ings = []
    for ing in raw_ings or []:
        if isinstance(ing, dict):
            name = str(ing.get("name", "")).strip()
            if name:
                norm_ings.append({
                    "name": name,
                    "amount": float(ing.get("amount") or 0),
                    "unit": str(ing.get("unit", "g")).strip() or "g",
                })
        elif isinstance(ing, str) and ing.strip():
            norm_ings.append({"name": ing.strip(), "amount": 1.0, "unit": "份"})
    return norm_ings


def _get_conn() -> sqlite3.Connection:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(RECIPES_DB), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS recipes (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            cookware TEXT NOT NULL DEFAULT '平底锅',
            prep_minutes INTEGER NOT NULL DEFAULT 20,
            base_servings INTEGER NOT NULL DEFAULT 1,
            calories_per_serving INTEGER NOT NULL DEFAULT 0,
            protein_per_serving INTEGER NOT NULL DEFAULT 0,
            ingredients_json TEXT NOT NULL DEFAULT '[]',
            steps TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS shopping_items (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            amount REAL NOT NULL DEFAULT 0,
            unit TEXT NOT NULL DEFAULT '',
            done INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT ''
        );
        """
    )
    _seed_or_migrate_once(conn)
    return conn


def _seed_or_migrate_once(conn: sqlite3.Connection) -> None:
    seeded = conn.execute("SELECT 1 FROM meta WHERE key = 'initialized'").fetchone()
    if seeded:
        return

    source = DEFAULT_STORE
    if LEGACY_STORE_FILE.exists():
        try:
            loaded = json.loads(LEGACY_STORE_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                source = loaded
        except Exception:
            pass

    now = datetime.now(timezone.utc).isoformat()
    with conn:
        for idx, r in enumerate(source.get("recipes", [])):
            if not isinstance(r, dict):
                continue
            rid = str(r.get("id") or uuid.uuid4().hex[:8])
            conn.execute(
                """
                INSERT OR IGNORE INTO recipes
                (id, title, cookware, prep_minutes, base_servings, calories_per_serving, protein_per_serving, ingredients_json, steps, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rid,
                    str(r.get("title") or "").strip() or "未命名菜谱",
                    str(r.get("cookware") or r.get("category") or "平底锅").strip(),
                    int(r.get("prep_minutes") or 20),
                    int(r.get("base_servings") or 1),
                    int(r.get("calories_per_serving") or 0),
                    int(r.get("protein_per_serving") or 0),
                    json.dumps(_normalize_ingredients(r.get("ingredients")), ensure_ascii=False),
                    str(r.get("steps") or ""),
                    f"{now}_{idx:04d}",
                ),
            )
        for idx, s in enumerate(source.get("shopping", [])):
            if not isinstance(s, dict):
                continue
            sid = str(s.get("id") or uuid.uuid4().hex[:8])
            conn.execute(
                """
                INSERT OR IGNORE INTO shopping_items (id, name, amount, unit, done, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    str(s.get("name") or "").strip(),
                    float(s.get("amount") or 0),
                    str(s.get("unit") or "").strip(),
                    1 if s.get("done") else 0,
                    f"{now}_{idx:04d}",
                ),
            )
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('initialized', '1')")


def _row_to_recipe(r: sqlite3.Row) -> Dict[str, Any]:
    try:
        ings = json.loads(r["ingredients_json"])
    except Exception:
        ings = []
    return {
        "id": r["id"],
        "title": r["title"],
        "cookware": r["cookware"],
        "prep_minutes": r["prep_minutes"],
        "base_servings": r["base_servings"],
        "calories_per_serving": r["calories_per_serving"],
        "protein_per_serving": r["protein_per_serving"],
        "ingredients": ings,
        "steps": r["steps"],
    }


def _row_to_shopping(r: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": r["id"],
        "name": r["name"],
        "amount": r["amount"],
        "unit": r["unit"],
        "done": bool(r["done"]),
    }


class IngredientItem(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    amount: float = Field(default=0, ge=0)
    unit: str = Field(default="g", max_length=16)


class RecipePayload(BaseModel):
    title: str = Field(..., min_length=1, max_length=80)
    cookware: str = Field(default="平底锅", max_length=24)
    prep_minutes: int = Field(default=20, ge=1, le=600)
    base_servings: int = Field(default=1, ge=1, le=20)
    calories_per_serving: int = Field(default=0, ge=0, le=5000)
    protein_per_serving: int = Field(default=0, ge=0, le=500)
    ingredients: List[IngredientItem] = Field(default_factory=list)
    steps: str = Field(default="")


class MergeSelection(BaseModel):
    recipe_id: str
    servings: float = Field(default=1, gt=0, le=30)


class MergeShoppingRequest(BaseModel):
    selections: List[MergeSelection]


class ShoppingItemCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    amount: float = Field(default=0, ge=0)
    unit: str = Field(default="", max_length=16)


class ShoppingItemPatch(BaseModel):
    done: bool


@router.get("/data")
def get_recipes_data(
    cookware: str = Query(default="all"),
    max_minutes: Optional[int] = Query(default=None),
    q: str = Query(default=""),
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    conn = _get_conn()
    try:
        all_recipes = [_row_to_recipe(r) for r in conn.execute("SELECT * FROM recipes ORDER BY created_at DESC").fetchall()]
        shopping = [_row_to_shopping(r) for r in conn.execute("SELECT * FROM shopping_items ORDER BY created_at DESC").fetchall()]
    finally:
        conn.close()

    ql = q.strip().lower()
    cookwares = sorted({r.get("cookware", "平底锅") for r in all_recipes})
    filtered = []
    for r in all_recipes:
        if cookware != "all" and r.get("cookware") != cookware:
            continue
        if max_minutes is not None and int(r.get("prep_minutes") or 0) > max_minutes:
            continue
        if ql:
            hay = (r.get("title", "") + " " + " ".join(i["name"] for i in r.get("ingredients", []))).lower()
            if ql not in hay:
                continue
        filtered.append(r)
    return {
        "cookwares": cookwares,
        "recipes": filtered,
        "shopping": shopping,
    }


@router.post("")
def create_recipe(
    body: RecipePayload,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    item = {
        "id": uuid.uuid4().hex[:8],
        "title": body.title.strip(),
        "cookware": body.cookware.strip() or "平底锅",
        "prep_minutes": body.prep_minutes,
        "base_servings": body.base_servings,
        "calories_per_serving": body.calories_per_serving,
        "protein_per_serving": body.protein_per_serving,
        "ingredients": [i.model_dump() for i in body.ingredients if i.name.strip()],
        "steps": body.steps.strip(),
    }
    now = datetime.now(timezone.utc).isoformat()
    conn = _get_conn()
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO recipes
                (id, title, cookware, prep_minutes, base_servings, calories_per_serving, protein_per_serving, ingredients_json, steps, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item["id"],
                    item["title"],
                    item["cookware"],
                    item["prep_minutes"],
                    item["base_servings"],
                    item["calories_per_serving"],
                    item["protein_per_serving"],
                    json.dumps(item["ingredients"], ensure_ascii=False),
                    item["steps"],
                    now,
                ),
            )
        return item
    finally:
        conn.close()


@router.put("/{recipe_id}")
def update_recipe(
    recipe_id: str,
    body: RecipePayload,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    ings = [i.model_dump() for i in body.ingredients if i.name.strip()]
    conn = _get_conn()
    try:
        with conn:
            cur = conn.execute(
                """
                UPDATE recipes
                SET title = ?, cookware = ?, prep_minutes = ?, base_servings = ?,
                    calories_per_serving = ?, protein_per_serving = ?, ingredients_json = ?, steps = ?
                WHERE id = ?
                """,
                (
                    body.title.strip(),
                    body.cookware.strip() or "平底锅",
                    body.prep_minutes,
                    body.base_servings,
                    body.calories_per_serving,
                    body.protein_per_serving,
                    json.dumps(ings, ensure_ascii=False),
                    body.steps.strip(),
                    recipe_id,
                ),
            )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Recipe not found")
        row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        return _row_to_recipe(row)
    finally:
        conn.close()


@router.delete("/{recipe_id}")
def delete_recipe(
    recipe_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    conn = _get_conn()
    try:
        with conn:
            conn.execute("DELETE FROM recipes WHERE id = ?", (recipe_id,))
        return {"ok": True}
    finally:
        conn.close()


@router.post("/merge-shopping")
def merge_recipes_to_shopping(
    body: MergeShoppingRequest,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Transactionally merge scaled recipe ingredients into the shared shopping list."""
    _require_access(identity, db)
    conn = _get_conn()
    try:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        try:
            recipe_rows = conn.execute("SELECT id, base_servings, ingredients_json FROM recipes").fetchall()
            recipe_map = {r["id"]: r for r in recipe_rows}
            merged: Dict[tuple, float] = defaultdict(float)

            for sel in body.selections:
                r = recipe_map.get(sel.recipe_id)
                if not r:
                    continue
                base = max(1.0, float(r["base_servings"] or 1))
                ratio = sel.servings / base
                for ing in json.loads(r["ingredients_json"] or "[]"):
                    key = (str(ing["name"]).strip(), str(ing.get("unit", "")).strip())
                    merged[key] += float(ing.get("amount") or 0) * ratio

            if not merged:
                conn.execute("COMMIT")
                return {"merged_count": 0}

            undone_rows = conn.execute(
                "SELECT id, name, amount, unit FROM shopping_items WHERE done = 0"
            ).fetchall()
            existing_undone = {
                (r["name"].strip(), (r["unit"] or "").strip()): r
                for r in undone_rows
            }
            now = datetime.now(timezone.utc).isoformat()

            for (name, unit), total_amt in merged.items():
                rounded = round(total_amt, 1)
                if (name, unit) in existing_undone:
                    existing = existing_undone[(name, unit)]
                    new_amt = round(float(existing["amount"] or 0) + rounded, 1)
                    conn.execute(
                        "UPDATE shopping_items SET amount = ? WHERE id = ?",
                        (new_amt, existing["id"]),
                    )
                else:
                    conn.execute(
                        "INSERT INTO shopping_items (id, name, amount, unit, done, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                        (uuid.uuid4().hex[:8], name, rounded, unit, now),
                    )
            conn.execute("COMMIT")
            return {"merged_count": len(merged)}
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


@router.post("/shopping")
def add_shopping_item(
    body: ShoppingItemCreate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    item = {
        "id": uuid.uuid4().hex[:8],
        "name": body.name.strip(),
        "amount": body.amount,
        "unit": body.unit.strip(),
        "done": False,
    }
    now = datetime.now(timezone.utc).isoformat()
    conn = _get_conn()
    try:
        with conn:
            conn.execute(
                "INSERT INTO shopping_items (id, name, amount, unit, done, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                (item["id"], item["name"], item["amount"], item["unit"], now),
            )
        return item
    finally:
        conn.close()


@router.patch("/shopping/{item_id}")
def toggle_shopping_item(
    item_id: str,
    body: ShoppingItemPatch,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    conn = _get_conn()
    try:
        with conn:
            cur = conn.execute(
                "UPDATE shopping_items SET done = ? WHERE id = ?",
                (1 if body.done else 0, item_id),
            )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Item not found")
        row = conn.execute("SELECT * FROM shopping_items WHERE id = ?", (item_id,)).fetchone()
        return _row_to_shopping(row)
    finally:
        conn.close()


@router.delete("/shopping/{item_id}")
def delete_shopping_item(
    item_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    conn = _get_conn()
    try:
        with conn:
            conn.execute("DELETE FROM shopping_items WHERE id = ?", (item_id,))
        return {"ok": True}
    finally:
        conn.close()


@router.post("/shopping/clear-done")
def clear_done_shopping(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    conn = _get_conn()
    try:
        with conn:
            conn.execute("DELETE FROM shopping_items WHERE done = 1")
        return {"ok": True}
    finally:
        conn.close()


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
