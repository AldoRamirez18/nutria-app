import logging
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Response, status
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import errors

from .database import get_connection, init_db
from .schemas import (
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
    init_db()
    yield


app = FastAPI(
    title="NutrIA API",
    description="API para registrar comidas, despensa y progreso nutricional.",
    version="1.0.0",
    lifespan=lifespan,
)


def row_to_dict(row: Any) -> dict[str, Any]:
    return dict(row)


def get_profile() -> dict[str, Any]:
    with get_connection() as connection:
        row = connection.execute(
            "SELECT name, height_cm FROM user_profile WHERE id = 1"
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=500, detail="No se pudo cargar el perfil.")
    return row_to_dict(row)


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


@app.get("/api/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/profile", response_model=ProfileResponse)
def read_profile() -> dict[str, Any]:
    return get_profile()


@app.put("/api/profile", response_model=ProfileResponse)
def update_profile(payload: ProfileUpdate) -> dict[str, Any]:
    with get_connection() as connection:
        connection.execute(
            """
            UPDATE user_profile
            SET name = ?, height_cm = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = 1
            """,
            (payload.name.strip(), payload.height_cm),
        )
    return get_profile()


@app.get("/api/weights", response_model=list[WeightResponse])
def list_weights(days: int = Query(default=90, ge=1, le=3650)) -> list[dict[str, Any]]:
    since = (date.today() - timedelta(days=days)).isoformat()
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT id, weight_kg, logged_at
            FROM weight_logs
            WHERE logged_at >= ?
            ORDER BY logged_at ASC, id ASC
            """,
            (since,),
        ).fetchall()
    return [row_to_dict(row) for row in rows]


@app.post(
    "/api/weights",
    response_model=WeightResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_weight(payload: WeightCreate) -> dict[str, Any]:
    with get_connection() as connection:
        cursor = connection.execute(
            "INSERT INTO weight_logs (weight_kg, logged_at) VALUES (?, ?)",
            (payload.weight_kg, payload.logged_at.isoformat()),
        )
        row = connection.execute(
            "SELECT id, weight_kg, logged_at FROM weight_logs WHERE id = ?",
            (cursor.lastrowid,),
        ).fetchone()
    return row_to_dict(row)


@app.get("/api/pantry", response_model=list[PantryResponse])
def list_pantry() -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT id, name, quantity_grams, added_at
            FROM food_inventory
            ORDER BY added_at DESC, id DESC
            """
        ).fetchall()
    return [row_to_dict(row) for row in rows]


@app.post(
    "/api/pantry",
    response_model=PantryResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_pantry_item(payload: PantryCreate) -> dict[str, Any]:
    quantity_grams = payload.quantity * (1000 if payload.unit == "kg" else 1)
    with get_connection() as connection:
        cursor = connection.execute(
            "INSERT INTO food_inventory (name, quantity_grams) VALUES (?, ?)",
            (payload.name.strip(), quantity_grams),
        )
        row = connection.execute(
            """
            SELECT id, name, quantity_grams, added_at
            FROM food_inventory WHERE id = ?
            """,
            (cursor.lastrowid,),
        ).fetchone()
    return row_to_dict(row)


@app.delete("/api/pantry/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_pantry_item(item_id: int) -> Response:
    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM food_inventory WHERE id = ?", (item_id,)
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="No se encontró el alimento.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/foods/search")
def search_foods(q: str = Query(min_length=2, max_length=100)) -> dict[str, Any]:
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
def list_meals(day: date = Query(default_factory=date.today)) -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT id, fdc_id, data_source, name, calories, protein_g, carbs_g, fat_g, portion_grams, eaten_at
            FROM meal_entries
            WHERE date(eaten_at) = ?
            ORDER BY eaten_at DESC, id DESC
            """,
            (day.isoformat(),),
        ).fetchall()
    return [row_to_dict(row) for row in rows]


@app.post(
    "/api/meals",
    response_model=MealResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_meal(payload: MealCreate) -> dict[str, Any]:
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
    eaten_at = datetime.now().astimezone().isoformat(timespec="seconds")
    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO meal_entries
                (fdc_id, data_source, name, calories, protein_g, carbs_g, fat_g, portion_grams, eaten_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.fdc_id,
                "USDA FoodData Central",
                name,
                round(nutrition["calories"] * portion_factor),
                round(nutrition["protein_g"] * portion_factor, 1),
                round(nutrition["carbs_g"] * portion_factor, 1),
                round(nutrition["fat_g"] * portion_factor, 1),
                payload.portion_grams,
                eaten_at,
            ),
        )
        row = connection.execute(
            """
            SELECT id, fdc_id, data_source, name, calories, protein_g, carbs_g, fat_g, portion_grams, eaten_at
            FROM meal_entries WHERE id = ?
            """,
            (cursor.lastrowid,),
        ).fetchone()
    return row_to_dict(row)


@app.get("/api/dashboard")
def read_dashboard() -> dict[str, Any]:
    profile = get_profile()
    today = date.today().isoformat()
    thirty_days_ago = (date.today() - timedelta(days=30)).isoformat()

    with get_connection() as connection:
        latest_weight = connection.execute(
            """
            SELECT weight_kg, logged_at FROM weight_logs
            ORDER BY logged_at DESC, id DESC LIMIT 1
            """
        ).fetchone()
        trend = connection.execute(
            """
            SELECT weight_kg FROM weight_logs
            WHERE logged_at >= ?
            ORDER BY logged_at ASC, id ASC
            """,
            (thirty_days_ago,),
        ).fetchall()
        totals = connection.execute(
            """
            SELECT
                COALESCE(SUM(calories), 0) AS calories,
                COALESCE(SUM(protein_g), 0) AS protein_g,
                COALESCE(SUM(carbs_g), 0) AS carbs_g,
                COALESCE(SUM(fat_g), 0) AS fat_g,
                COUNT(*) AS meal_count
            FROM meal_entries
            WHERE date(eaten_at) = ?
            """,
            (today,),
        ).fetchone()
        meals = connection.execute(
            """
            SELECT id, data_source, name, calories, protein_g, carbs_g, fat_g, portion_grams, eaten_at
            FROM meal_entries WHERE date(eaten_at) = ?
            ORDER BY eaten_at DESC, id DESC LIMIT 5
            """,
            (today,),
        ).fetchall()
        pantry = connection.execute(
            """
            SELECT id, name, quantity_grams, added_at
            FROM food_inventory ORDER BY added_at DESC, id DESC LIMIT 5
            """
        ).fetchall()
        pantry_count = connection.execute(
            "SELECT COUNT(*) FROM food_inventory"
        ).fetchone()[0]

    weight = row_to_dict(latest_weight) if latest_weight else None
    bmi = None
    if weight and profile["height_cm"]:
        height_m = profile["height_cm"] / 100
        bmi = round(weight["weight_kg"] / (height_m * height_m), 1)

    weight_change = None
    if len(trend) >= 2:
        weight_change = round(trend[-1]["weight_kg"] - trend[0]["weight_kg"], 1)

    return {
        "profile": profile,
        "weight": weight,
        "bmi": bmi,
        "bmi_category": get_bmi_category(bmi) if bmi is not None else None,
        "weight_change_30d": weight_change,
        "nutrition_today": row_to_dict(totals),
        "recent_meals": [row_to_dict(row) for row in meals],
        "pantry_preview": [row_to_dict(row) for row in pantry],
        "pantry_count": pantry_count,
    }


@app.post("/api/advice")
def generate_advice() -> dict[str, str]:
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="La IA no está configurada. Define GEMINI_API_KEY en el entorno del servidor.",
        )

    dashboard = read_dashboard()
    inventory = list_pantry()
    weight_history = list_weights(days=30)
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
- Historial de peso del último mes: {weight_history}
- Resumen nutricional de hoy: {dashboard["nutrition_today"]}
- Alimentos en despensa (gramos): {inventory[:25]}

Incluye una observación sobre el progreso solo si los datos lo permiten.
"""
    client = genai.Client(api_key=api_key)
    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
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