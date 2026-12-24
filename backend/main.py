import hashlib
import logging
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import errors
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from . import database
from .auth import (
    SESSION_COOKIE,
    create_session,
    ensure_admin,
    get_current_user,
    hash_password,
    record_account_event,
    require_admin,
    set_session_cookie,
    verify_password,
)
from .models import (
    AccountEvent,
    FoodInventory,
    MealEntry,
    Profile,
    User,
    UserSession,
    WeightLog,
    utc_now,
)
from .schemas import (
    AccountCredentials,
    AdminUsersResponse,
    AuthResponse,
    MealCreate,
    MealResponse,
    PantryCreate,
    PantryResponse,
    ProfileResponse,
    ProfileUpdate,
    WeightCreate,
    WeightResponse,
)

logger = logging.getLogger(__name__)
FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"
FDC_API_URL = "https://api.nal.usda.gov/fdc/v1"
FDC_NUTRIENTS = {
    "calories": {"208", "1008"},
    "protein_g": {"203", "1003"},
    "carbs_g": {"205", "1005"},
    "fat_g": {"204", "1004"},
}
BMI_CATEGORIES = (
    (18.5, "Bajo peso"),
    (25, "Peso saludable"),
    (30, "Sobrepeso"),
    (float("inf"), "Obesidad"),
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    database.init_db()
    if database.SessionLocal is None:
        raise RuntimeError("La base de datos no pudo inicializarse.")
    with database.SessionLocal() as db:
        admin = ensure_admin(db)
    if admin is not None:
        database.migrate_legacy_data_for_admin(admin)
    yield


app = FastAPI(
    title="NutrIA API",
    description="API para registrar comidas, despensa y progreso nutricional.",
    version="2.0.0",
    lifespan=lifespan,
)


def get_profile(db: Session, user_id: int) -> Profile:
    profile = db.scalar(select(Profile).where(Profile.user_id == user_id))
    if profile is None:
        profile = Profile(user_id=user_id)
        db.add(profile)
        db.commit()
        db.refresh(profile)
    return profile


def serialize_datetime(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def serialize_meal(meal: MealEntry) -> dict[str, Any]:
    return {
        "id": meal.id,
        "fdc_id": meal.fdc_id,
        "data_source": meal.data_source,
        "name": meal.name,
        "calories": meal.calories,
        "protein_g": meal.protein_g,
        "carbs_g": meal.carbs_g,
        "fat_g": meal.fat_g,
        "portion_grams": meal.portion_grams,
        "eaten_at": serialize_datetime(meal.eaten_at),
    }


def serialize_pantry_item(item: FoodInventory) -> dict[str, Any]:
    return {
        "id": item.id,
        "name": item.name,
        "quantity_grams": item.quantity_grams,
        "added_at": serialize_datetime(item.added_at),
    }


def get_day_bounds(
    day: date, utc_offset_minutes: int = 0
) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=timezone.utc) + timedelta(
        minutes=utc_offset_minutes
    )
    return start, start + timedelta(days=1)


def get_bmi_category(bmi: float) -> str:
    for upper_bound, category in BMI_CATEGORIES:
        if bmi < upper_bound:
            return category
    return "Sin datos"


def request_food_data(
    path: str,
    api_key: str,
    *,
    method: str = "GET",
    params: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    request_params = {"api_key": api_key, **(params or {})}
    try:
        if method == "POST":
            response = httpx.post(
                f"{FDC_API_URL}{path}",
                params=request_params,
                json=body,
                timeout=10,
            )
        else:
            response = httpx.get(
                f"{FDC_API_URL}{path}", params=request_params, timeout=10
            )
        response.raise_for_status()
    except httpx.TimeoutException as exc:
        logger.warning("USDA FoodData Central request timed out")
        raise HTTPException(
            status_code=504,
            detail="La búsqueda de alimentos tardó demasiado. Inténtalo de nuevo.",
        ) from exc
    except httpx.HTTPStatusError as exc:
        response_status = exc.response.status_code
        logger.warning("USDA FoodData Central returned HTTP %s", response_status)
        if response_status == 429:
            raise HTTPException(
                status_code=503,
                detail="Se alcanzó el límite de consultas de USDA. Inténtalo más tarde.",
            ) from exc
        if response_status in (401, 403):
            raise HTTPException(
                status_code=502,
                detail="USDA rechazó la clave de API. Revisa USDA_FDC_API_KEY en .env.",
            ) from exc
        if response_status == 404:
            raise HTTPException(
                status_code=404,
                detail="USDA ya no encuentra ese alimento. Búscalo otra vez.",
            ) from exc
        raise HTTPException(
            status_code=502,
            detail="USDA no pudo completar la consulta. Inténtalo más tarde.",
        ) from exc
    except httpx.RequestError as exc:
        logger.warning("USDA FoodData Central request failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail="No se pudo conectar con la base de alimentos de USDA.",
        ) from exc

    try:
        data = response.json()
    except ValueError as exc:
        logger.warning("USDA FoodData Central returned invalid JSON")
        raise HTTPException(
            status_code=502,
            detail="USDA devolvió una respuesta que NutrIA no pudo leer.",
        ) from exc
    if not isinstance(data, dict):
        raise HTTPException(
            status_code=502,
            detail="USDA devolvió datos con un formato inesperado.",
        )
    return data


def extract_nutrients_per_100g(food: dict[str, Any]) -> dict[str, float]:
    nutrients: dict[str, float] = {}
    food_nutrients = food.get("foodNutrients")
    if not isinstance(food_nutrients, list):
        return nutrients
    for item in food_nutrients:
        if not isinstance(item, dict):
            continue
        nutrient = item.get("nutrient")
        nutrient = nutrient if isinstance(nutrient, dict) else {}
        identifier = str(
            nutrient.get("number")
            or item.get("nutrientNumber")
            or nutrient.get("id")
            or item.get("nutrientId")
            or ""
        )
        for key, identifiers in FDC_NUTRIENTS.items():
            if identifier not in identifiers or key in nutrients:
                continue
            amount = item.get("amount", item.get("value"))
            if amount is None:
                continue
            try:
                nutrients[key] = float(amount)
            except (TypeError, ValueError):
                continue
    return nutrients


def get_food_data_api_key() -> str:
    api_key = os.environ.get("USDA_FDC_API_KEY")
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="Configura USDA_FDC_API_KEY en .env para buscar información nutricional.",
        )
    return api_key


def build_dashboard(
    db: Session, user: User, day: date, utc_offset_minutes: int
) -> dict[str, Any]:
    profile = get_profile(db, user.id)
    day_start, day_end = get_day_bounds(day, utc_offset_minutes)
    thirty_days_ago = day - timedelta(days=30)

    latest_weight = db.scalar(
        select(WeightLog)
        .where(WeightLog.user_id == user.id)
        .order_by(WeightLog.logged_at.desc(), WeightLog.id.desc())
        .limit(1)
    )
    trend = list(
        db.scalars(
            select(WeightLog)
            .where(
                WeightLog.user_id == user.id,
                WeightLog.logged_at >= thirty_days_ago,
            )
            .order_by(WeightLog.logged_at.asc(), WeightLog.id.asc())
        )
    )
    nutrition = db.execute(
        select(
            func.coalesce(func.sum(MealEntry.calories), 0).label("calories"),
            func.coalesce(func.sum(MealEntry.protein_g), 0).label("protein_g"),
            func.coalesce(func.sum(MealEntry.carbs_g), 0).label("carbs_g"),
            func.coalesce(func.sum(MealEntry.fat_g), 0).label("fat_g"),
            func.count(MealEntry.id).label("meal_count"),
        ).where(
            MealEntry.user_id == user.id,
            MealEntry.eaten_at >= day_start,
            MealEntry.eaten_at < day_end,
        )
    ).mappings().one()
    meals = list(
        db.scalars(
            select(MealEntry)
            .where(
                MealEntry.user_id == user.id,
                MealEntry.eaten_at >= day_start,
                MealEntry.eaten_at < day_end,
            )
            .order_by(MealEntry.eaten_at.desc(), MealEntry.id.desc())
            .limit(5)
        )
    )
    pantry = list(
        db.scalars(
            select(FoodInventory)
            .where(FoodInventory.user_id == user.id)
            .order_by(FoodInventory.added_at.desc(), FoodInventory.id.desc())
            .limit(5)
        )
    )
    pantry_count = db.scalar(
        select(func.count(FoodInventory.id)).where(FoodInventory.user_id == user.id)
    )

    weight = (
        {"weight_kg": latest_weight.weight_kg, "logged_at": latest_weight.logged_at}
        if latest_weight
        else None
    )
    bmi = None
    if weight and profile.height_cm:
        height_m = profile.height_cm / 100
        bmi = round(weight["weight_kg"] / (height_m * height_m), 1)

    weight_change = None
    if len(trend) >= 2:
        weight_change = round(trend[-1].weight_kg - trend[0].weight_kg, 1)

    return {
        "profile": {"name": profile.name, "height_cm": profile.height_cm},
        "weight": weight,
        "bmi": bmi,
        "bmi_category": get_bmi_category(bmi) if bmi is not None else None,
        "weight_change_30d": weight_change,
        "nutrition_today": dict(nutrition),
        "recent_meals": [serialize_meal(meal) for meal in meals],
        "pantry_preview": [serialize_pantry_item(item) for item in pantry],
        "pantry_count": pantry_count or 0,
    }


@app.get("/api/health")
def health_check() -> dict[str, str]:
    try:
        if database.SessionLocal is None:
            raise RuntimeError("La base de datos no se ha inicializado.")
        with database.SessionLocal() as db:
            db.execute(select(1))
    except SQLAlchemyError as exc:
        logger.exception("Database health check failed")
        raise HTTPException(
            status_code=503, detail="La base de datos no está disponible."
        ) from exc
    return {"status": "ok"}


@app.post(
    "/api/auth/register",
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
)
def register(
    payload: AccountCredentials,
    response: Response,
    db: Session = Depends(database.get_db),
) -> dict[str, str]:
    if db.scalar(select(User.id).where(User.username == payload.username)) is not None:
        raise HTTPException(status_code=409, detail="Ese nombre de usuario no está disponible.")

    user = User(username=payload.username, password_hash=hash_password(payload.password))
    db.add(user)
    try:
        db.flush()
        db.add(Profile(user_id=user.id, name=payload.username))
        record_account_event(db, user, "registered")
        token = create_session(db, user)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Ese nombre de usuario no está disponible."
        ) from exc
    set_session_cookie(response, token)
    return {"username": user.username, "role": user.role}


@app.post("/api/auth/login", response_model=AuthResponse)
def login(
    payload: AccountCredentials,
    response: Response,
    db: Session = Depends(database.get_db),
) -> dict[str, str]:
    user = db.scalar(select(User).where(User.username == payload.username))
    if user is None or not verify_password(user.password_hash, payload.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="El nombre de usuario o la contraseña no son correctos.",
        )

    user.last_login_at = utc_now()
    record_account_event(db, user, "login")
    token = create_session(db, user)
    db.commit()
    set_session_cookie(response, token)
    return {"username": user.username, "role": user.role}


@app.get("/api/auth/me", response_model=AuthResponse)
def read_session(user: User = Depends(get_current_user)) -> dict[str, str]:
    return {"username": user.username, "role": user.role}


@app.post("/api/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
) -> Response:
    token = request.cookies[SESSION_COOKIE]
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    user_session = db.scalar(
        select(UserSession).where(
            UserSession.user_id == user.id,
            UserSession.token_hash == token_hash,
            UserSession.revoked_at.is_(None),
        )
    )
    if user_session is not None:
        user_session.revoked_at = utc_now()
        db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/", samesite="strict")
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@app.get("/api/admin/users", response_model=AdminUsersResponse)
def list_registered_users(
    _: User = Depends(require_admin),
    db: Session = Depends(database.get_db),
) -> dict[str, Any]:
    login_counts = (
        select(
            AccountEvent.user_id.label("user_id"),
            func.count(AccountEvent.id).label("login_count"),
        )
        .where(AccountEvent.event_type == "login")
        .group_by(AccountEvent.user_id)
        .subquery()
    )
    user_rows = db.execute(
        select(User, func.coalesce(login_counts.c.login_count, 0))
        .outerjoin(login_counts, login_counts.c.user_id == User.id)
        .order_by(User.created_at.desc(), User.id.desc())
    ).all()
    login_rows = db.execute(
        select(User.username, AccountEvent.occurred_at)
        .join(AccountEvent, AccountEvent.user_id == User.id)
        .where(AccountEvent.event_type == "login")
        .order_by(AccountEvent.occurred_at.desc(), AccountEvent.id.desc())
        .limit(100)
    ).all()
    return {
        "users": [
            {
                "username": user.username,
                "registered_at": serialize_datetime(user.created_at),
                "last_login_at": (
                    serialize_datetime(user.last_login_at)
                    if user.last_login_at
                    else None
                ),
                "login_count": login_count,
            }
            for user, login_count in user_rows
        ],
        "logins": [
            {"username": username, "occurred_at": serialize_datetime(occurred_at)}
            for username, occurred_at in login_rows
        ],
    }


@app.get("/api/profile", response_model=ProfileResponse)
def read_profile(
    user: User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
) -> dict[str, Any]:
    profile = get_profile(db, user.id)
    return {"name": profile.name, "height_cm": profile.height_cm}


@app.put("/api/profile", response_model=ProfileResponse)
def update_profile(
    payload: ProfileUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
) -> dict[str, Any]:
    profile = get_profile(db, user.id)
    profile.name = payload.name.strip()
    profile.height_cm = payload.height_cm
    db.commit()
    return {"name": profile.name, "height_cm": profile.height_cm}


@app.get("/api/weights", response_model=list[WeightResponse])
def list_weights(
    days: int = Query(default=90, ge=1, le=3650),
    user: User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
) -> list[dict[str, Any]]:
    since = date.today() - timedelta(days=days)
    rows = db.scalars(
        select(WeightLog)
        .where(WeightLog.user_id == user.id, WeightLog.logged_at >= since)
        .order_by(WeightLog.logged_at.asc(), WeightLog.id.asc())
    )
    return [
        {"id": row.id, "weight_kg": row.weight_kg, "logged_at": row.logged_at}
        for row in rows
    ]


@app.post(
    "/api/weights",
    response_model=WeightResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_weight(
    payload: WeightCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
) -> dict[str, Any]:
    weight = WeightLog(
        user_id=user.id,
        weight_kg=payload.weight_kg,
        logged_at=payload.logged_at,
    )
    db.add(weight)
    db.commit()
    db.refresh(weight)
    return {
        "id": weight.id,
        "weight_kg": weight.weight_kg,
        "logged_at": weight.logged_at,
    }


@app.get("/api/pantry", response_model=list[PantryResponse])
def list_pantry(
    user: User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
) -> list[dict[str, Any]]:
    items = db.scalars(
        select(FoodInventory)
        .where(FoodInventory.user_id == user.id)
        .order_by(FoodInventory.added_at.desc(), FoodInventory.id.desc())
    )
    return [serialize_pantry_item(item) for item in items]


@app.post(
    "/api/pantry",
    response_model=PantryResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_pantry_item(
    payload: PantryCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
) -> dict[str, Any]:
    quantity_grams = payload.quantity * (1000 if payload.unit == "kg" else 1)
    item = FoodInventory(
        user_id=user.id,
        name=payload.name.strip(),
        quantity_grams=quantity_grams,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return serialize_pantry_item(item)


@app.delete("/api/pantry/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_pantry_item(
    item_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
) -> Response:
    item = db.scalar(
        select(FoodInventory).where(
            FoodInventory.id == item_id,
            FoodInventory.user_id == user.id,
        )
    )
    if item is None:
        raise HTTPException(status_code=404, detail="No se encontró el alimento.")
    db.delete(item)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/foods/search")
def search_foods(
    q: str = Query(min_length=2, max_length=100),
    _: User = Depends(get_current_user),
) -> dict[str, Any]:
    query = q.strip()
    if len(query) < 2:
        raise HTTPException(
            status_code=422, detail="Escribe al menos dos letras para buscar."
        )
    data = request_food_data(
        "/foods/search",
        get_food_data_api_key(),
        method="POST",
        body={
            "query": query,
            "pageSize": 8,
            "dataType": ["Foundation", "SR Legacy", "FNDDS", "Branded"],
        },
    )
    foods = data.get("foods")
    if not isinstance(foods, list):
        raise HTTPException(
            status_code=502,
            detail="USDA devolvió una lista de alimentos con un formato inesperado.",
        )

    results = []
    for food in foods:
        if not isinstance(food, dict):
            continue
        fdc_id = food.get("fdcId")
        if not isinstance(fdc_id, int):
            continue
        nutrition = extract_nutrients_per_100g(food)
        if not all(key in nutrition for key in FDC_NUTRIENTS):
            continue
        results.append(
            {
                "fdc_id": fdc_id,
                "description": food.get("description", "Alimento sin nombre"),
                "data_type": food.get("dataType", ""),
                "brand_owner": food.get("brandOwner"),
                "nutrition_per_100g": nutrition,
            }
        )
    return {"items": results}


@app.get("/api/meals", response_model=list[MealResponse])
def list_meals(
    day: date = Query(default_factory=date.today),
    utc_offset_minutes: int = Query(default=0, ge=-840, le=840),
    user: User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
) -> list[dict[str, Any]]:
    day_start, day_end = get_day_bounds(day, utc_offset_minutes)
    meals = db.scalars(
        select(MealEntry)
        .where(
            MealEntry.user_id == user.id,
            MealEntry.eaten_at >= day_start,
            MealEntry.eaten_at < day_end,
        )
        .order_by(MealEntry.eaten_at.desc(), MealEntry.id.desc())
    )
    return [serialize_meal(meal) for meal in meals]


@app.post(
    "/api/meals",
    response_model=MealResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_meal(
    payload: MealCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
) -> dict[str, Any]:
    detail = request_food_data(
        f"/food/{payload.fdc_id}", get_food_data_api_key()
    )
    nutrition = extract_nutrients_per_100g(detail)
    if not all(key in nutrition for key in FDC_NUTRIENTS):
        raise HTTPException(
            status_code=422,
            detail="USDA no tiene todos los nutrientes necesarios para calcular esa porción.",
        )
    portion_factor = payload.portion_grams / 100
    name = str(detail.get("description", "Alimento USDA")).strip()
    brand_owner = detail.get("brandOwner")
    if brand_owner:
        name = f"{name} · {brand_owner}"
    meal = MealEntry(
        user_id=user.id,
        fdc_id=payload.fdc_id,
        data_source="USDA FoodData Central",
        name=name,
        calories=round(nutrition["calories"] * portion_factor),
        protein_g=round(nutrition["protein_g"] * portion_factor, 1),
        carbs_g=round(nutrition["carbs_g"] * portion_factor, 1),
        fat_g=round(nutrition["fat_g"] * portion_factor, 1),
        portion_grams=payload.portion_grams,
    )
    db.add(meal)
    db.commit()
    db.refresh(meal)
    return serialize_meal(meal)


@app.get("/api/dashboard")
def read_dashboard(
    day: date = Query(default_factory=date.today),
    utc_offset_minutes: int = Query(default=0, ge=-840, le=840),
    user: User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
) -> dict[str, Any]:
    return build_dashboard(db, user, day, utc_offset_minutes)


@app.post("/api/advice")
def generate_advice(
    day: date = Query(default_factory=date.today),
    utc_offset_minutes: int = Query(default=0, ge=-840, le=840),
    user: User = Depends(get_current_user),
    db: Session = Depends(database.get_db),
) -> dict[str, str]:
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="La IA no está configurada. Define GEMINI_API_KEY en el entorno del servidor.",
        )

    dashboard = build_dashboard(db, user, day, utc_offset_minutes)
    inventory = list(
        db.scalars(
            select(FoodInventory)
            .where(FoodInventory.user_id == user.id)
            .order_by(FoodInventory.added_at.desc())
            .limit(25)
        )
    )
    weight_history = list(
        db.scalars(
            select(WeightLog)
            .where(
                WeightLog.user_id == user.id,
                WeightLog.logged_at >= date.today() - timedelta(days=30),
            )
            .order_by(WeightLog.logged_at.asc(), WeightLog.id.asc())
        )
    )
    prompt = f"""
Eres el asistente de hábitos de NutrIA. Responde en español, con tono amable,
práctico y sin juicios. Usa viñetas breves y ofrece como máximo 3 sugerencias.
No diagnostiques enfermedades, no prescribas dietas ni suplementos y no des
objetivos de peso. Explica que tus sugerencias son informativas y no sustituyen
a un profesional de salud. Si faltan datos, dilo sin inventar.

Datos proporcionados voluntariamente por el usuario:
- Estatura: {dashboard["profile"]["height_cm"]} cm
- Último peso: {dashboard["weight"]}
- IMC calculado: {dashboard["bmi"]} ({dashboard["bmi_category"]})
- Historial de peso del último mes: {[
        {"weight_kg": entry.weight_kg, "logged_at": entry.logged_at.isoformat()}
        for entry in weight_history
    ]}
- Resumen nutricional de hoy: {dashboard["nutrition_today"]}
- Alimentos en despensa (gramos): {[
        {"name": item.name, "quantity_grams": item.quantity_grams}
        for item in inventory
    ]}

Incluye una observación sobre el progreso solo si los datos lo permiten.
"""
    client = genai.Client(api_key=api_key)
    model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
    try:
        result = client.models.generate_content(model=model, contents=prompt)
    except errors.APIError as exc:
        logger.exception("Gemini rechazó la solicitud de consejos")
        raise HTTPException(
            status_code=502,
            detail="El servicio de IA no pudo generar consejos. Inténtalo más tarde.",
        ) from exc

    advice = result.text
    if not advice:
        raise HTTPException(
            status_code=502,
            detail="El servicio de IA devolvió una respuesta vacía. Inténtalo más tarde.",
        )
    return {
        "advice": advice,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
