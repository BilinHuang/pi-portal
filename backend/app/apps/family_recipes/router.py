"""Family Recipes & Grocery List API router and page renderer."""
from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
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
            "title": "番茄炒蛋",
            "category": "家常菜",
            "prep_minutes": 15,
            "ingredients": ["番茄 2 个", "鸡蛋 3 个", "小葱 1 根", "盐与白糖适量"],
            "steps": "1. 鸡蛋打散加少许盐炒至定型盛出。\n2. 番茄去皮切块翻炒出汁，加少许糖调味。\n3. 倒回鸡蛋翻匀，撒葱花出锅。",
        },
        {
            "id": "rec2",
            "title": "香煎三文鱼配芦笋",
            "category": "快手简餐",
            "prep_minutes": 20,
            "ingredients": ["三文鱼排 2 块", "芦笋 1 把", "海盐与黑胡椒", "橄榄油与黄油", "柠檬半个"],
            "steps": "1. 三文鱼吸干水分，双面撒海盐和黑胡椒。\n2. 中小火皮朝下煎 4 分钟至酥脆，翻面加黄油煎 2 分钟。\n3. 同锅余油煎熟芦笋，挤柠檬汁装盘。",
        },
    ],
    "shopping": [
        {"id": "shop1", "name": "番茄 4 个", "done": False},
        {"id": "shop2", "name": "鲜鸡蛋 1 盒", "done": False},
        {"id": "shop3", "name": "芦笋 1 把", "done": True},
    ],
}


def _require_access(identity: CurrentIdentity, db: Session) -> None:
    svc = db.query(Service).filter(Service.slug == "family-recipes").first()
    if svc and not can_launch_service(identity, svc):
        raise HTTPException(status_code=404, detail="Not Found")


def _load_store() -> Dict[str, Any]:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    if STORE_FILE.exists():
        try:
            return json.loads(STORE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    initial = json.loads(json.dumps(DEFAULT_STORE))
    STORE_FILE.write_text(json.dumps(initial, ensure_ascii=False, indent=2), encoding="utf-8")
    return initial


def _save_store(data: Dict[str, Any]) -> Dict[str, Any]:
    APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
    STORE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


class RecipePayload(BaseModel):
    title: str = Field(..., min_length=1, max_length=80)
    category: str = Field(default="家常菜", max_length=24)
    prep_minutes: int = Field(default=20, ge=1, le=600)
    ingredients: List[str] = Field(default_factory=list)
    steps: str = Field(default="")


class ShoppingItemCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)


class ShoppingItemPatch(BaseModel):
    done: bool


@router.get("/data")
def get_recipes_data(
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    return _load_store()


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
        "category": body.category.strip() or "家常菜",
        "prep_minutes": body.prep_minutes,
        "ingredients": [x.strip() for x in body.ingredients if x.strip()],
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
                category=body.category.strip() or "家常菜",
                prep_minutes=body.prep_minutes,
                ingredients=[x.strip() for x in body.ingredients if x.strip()],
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


@router.post("/{recipe_id}/to-shopping")
def add_recipe_to_shopping(
    recipe_id: str,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    store = _load_store()
    target = next((r for r in store["recipes"] if r["id"] == recipe_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Recipe not found")
    existing = {x["name"] for x in store["shopping"] if not x.get("done")}
    added = 0
    for ing in target.get("ingredients", []):
        if ing not in existing:
            store["shopping"].insert(0, {"id": uuid.uuid4().hex[:8], "name": ing, "done": False})
            existing.add(ing)
            added += 1
    _save_store(store)
    return {"added": added}


@router.post("/shopping")
def add_shopping_item(
    body: ShoppingItemCreate,
    identity: CurrentIdentity = Depends(get_current_identity),
    db: Session = Depends(get_db),
):
    _require_access(identity, db)
    store = _load_store()
    item = {"id": uuid.uuid4().hex[:8], "name": body.name.strip(), "done": False}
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
