"""Family Recipes & Meal-Prep Calculator (9+) — cookware/time filters, raw-weight scaling, merged grocery list."""
from __future__ import annotations

import json
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...config import DATA_DIR
from ...database import get_db
from ...dependencies import CurrentIdentity, can_launch_service, get_current_identity
from ...models import Service

router = APIRouter(prefix="/api/recipes", tags=["family-recipes"])

APP_DATA_DIR = DATA_DIR / "family_recipes"
STORE_FILE = APP_DATA_DIR / "store.json"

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
    svc = db.query(Service).filter(Service.slug == "family-recipes").first()
    if svc and not can_launch_service(identity, svc):
        raise HTTPException(status_code=404, detail="Not Found")


def _normalize_store(data: Dict[str, Any]) -> Dict[str, Any]:
    for r in data.get("recipes", []):
        r.setdefault("cookware", r.get("category", "平底锅"))
        r.setdefault("base_servings", 1)
        r.setdefault("calories_per_serving", 0)
        r.setdefault("protein_per_serving", 0)
        norm_ings = []
        for ing in r.get("ingredients", []):
            if isinstance(ing, dict):
                norm_ings.append({
                    "name": str(ing.get("name", "")).strip(),
                    "amount": float(ing.get("amount") or 0),
                    "unit": str(ing.get("unit", "g")).strip() or "g",
                })
            elif isinstance(ing, str) and ing.strip():
                norm_ings.append({"name": ing.strip(), "amount": 1, "unit": "份"})
        r["ingredients"] = [x for x in norm_ings if x["name"]]
    for s in data.get("shopping", []):
        s.setdefault("amount", 0)
        s.setdefault("unit", "")
    return data


def _load_store() -> Dict[str, Any]:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    if STORE_FILE.exists():
        try:
            return _normalize_store(json.loads(STORE_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    initial = json.loads(json.dumps(DEFAULT_STORE))
    STORE_FILE.write_text(json.dumps(initial, ensure_ascii=False, indent=2), encoding="utf-8")
    return initial


def _save_store(data: Dict[str, Any]) -> Dict[str, Any]:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    STORE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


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
    store = _load_store()
    ql = q.strip().lower()
    cookwares = sorted({r.get("cookware", "平底锅") for r in store["recipes"]})
    filtered = []
    for r in store["recipes"]:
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
        "shopping": store["shopping"],
    }


@router.post("")
def create_recipe(
    body: RecipePayload,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    store = _load_store()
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
    store["recipes"].insert(0, item)
    _save_store(store)
    return item


@router.put("/{recipe_id}")
def update_recipe(
    recipe_id: str,
    body: RecipePayload,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    store = _load_store()
    for r in store["recipes"]:
        if r["id"] == recipe_id:
            r.update(
                title=body.title.strip(),
                cookware=body.cookware.strip() or "平底锅",
                prep_minutes=body.prep_minutes,
                base_servings=body.base_servings,
                calories_per_serving=body.calories_per_serving,
                protein_per_serving=body.protein_per_serving,
                ingredients=[i.model_dump() for i in body.ingredients if i.name.strip()],
                steps=body.steps.strip(),
            )
            _save_store(store)
            return r
    raise HTTPException(status_code=404, detail="Recipe not found")


@router.delete("/{recipe_id}")
def delete_recipe(
    recipe_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    store = _load_store()
    store["recipes"] = [r for r in store["recipes"] if r["id"] != recipe_id]
    _save_store(store)
    return {"ok": True}


@router.post("/merge-shopping")
def merge_recipes_to_shopping(
    body: MergeShoppingRequest,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    """Merge ingredients from multiple selected recipes (scaled by servings) into the shopping list."""
    _require_access(identity, db)
    store = _load_store()
    recipe_map = {r["id"]: r for r in store["recipes"]}
    merged: Dict[tuple, float] = defaultdict(float)

    for sel in body.selections:
        r = recipe_map.get(sel.recipe_id)
        if not r:
            continue
        base = max(1, float(r.get("base_servings") or 1))
        ratio = sel.servings / base
        for ing in r.get("ingredients", []):
            key = (ing["name"].strip(), ing.get("unit", "").strip())
            merged[key] += float(ing.get("amount") or 0) * ratio

    if not merged:
        return {"merged_count": 0}

    # Merge into existing undone shopping items when (name, unit) matches
    existing_undone = {
        (it["name"].strip(), (it.get("unit") or "").strip()): it
        for it in store["shopping"]
        if not it.get("done")
    }
    for (name, unit), total_amt in merged.items():
        rounded = round(total_amt, 1)
        if (name, unit) in existing_undone:
            existing_undone[(name, unit)]["amount"] = round(
                float(existing_undone[(name, unit)].get("amount") or 0) + rounded, 1
            )
        else:
            store["shopping"].insert(
                0,
                {"id": uuid.uuid4().hex[:8], "name": name, "amount": rounded, "unit": unit, "done": False},
            )
    _save_store(store)
    return {"merged_count": len(merged)}


@router.post("/shopping")
def add_shopping_item(
    body: ShoppingItemCreate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    store = _load_store()
    item = {
        "id": uuid.uuid4().hex[:8],
        "name": body.name.strip(),
        "amount": body.amount,
        "unit": body.unit.strip(),
        "done": False,
    }
    store["shopping"].insert(0, item)
    _save_store(store)
    return item


@router.patch("/shopping/{item_id}")
def toggle_shopping_item(
    item_id: str,
    body: ShoppingItemPatch,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    store = _load_store()
    for it in store["shopping"]:
        if it["id"] == item_id:
            it["done"] = body.done
            _save_store(store)
            return it
    raise HTTPException(status_code=404, detail="Item not found")


@router.delete("/shopping/{item_id}")
def delete_shopping_item(
    item_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    store = _load_store()
    store["shopping"] = [x for x in store["shopping"] if x["id"] != item_id]
    _save_store(store)
    return {"ok": True}


@router.post("/shopping/clear-done")
def clear_done_shopping(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    store = _load_store()
    store["shopping"] = [x for x in store["shopping"] if not x.get("done")]
    _save_store(store)
    return {"ok": True}


def render_page(service: Service, identity: CurrentIdentity) -> str:
    html = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
    return html.replace("__SERVICE_NAME__", service.name)
