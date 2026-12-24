import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend import database
from backend.main import app


SEARCH_FOOD = {
    "fdcId": 12345,
    "description": "Apple, raw",
    "dataType": "SR Legacy",
    "foodNutrients": [
        {"nutrientNumber": "208", "value": 52},
        {"nutrientNumber": "203", "value": 2},
        {"nutrientNumber": "205", "value": 14},
        {"nutrientNumber": "204", "value": 0.4},
    ],
}

FOOD_DETAIL = {
    "fdcId": 12345,
    "description": "Apple, raw",
    "foodNutrients": [
        {"nutrient": {"number": "208"}, "amount": 52},
        {"nutrient": {"number": "203"}, "amount": 2},
        {"nutrient": {"number": "205"}, "amount": 14},
        {"nutrient": {"number": "204"}, "amount": 0.4},
    ],
}


def api_response(method: str, url: str, data: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json=data,
        request=httpx.Request(method, url),
    )


class NutritionApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_database_path = database.DATABASE_PATH
        database.DATABASE_PATH = Path(self.temp_dir.name) / "nutria-test.db"
        self.original_api_key = os.environ.get("USDA_FDC_API_KEY")
        os.environ["USDA_FDC_API_KEY"] = "test-key"

    def tearDown(self) -> None:
        database.DATABASE_PATH = self.original_database_path
        if self.original_api_key is None:
            os.environ.pop("USDA_FDC_API_KEY", None)
        else:
            os.environ["USDA_FDC_API_KEY"] = self.original_api_key
        self.temp_dir.cleanup()

    def test_food_search_returns_nutrition_per_100_grams(self) -> None:
        response = api_response(
            "POST", "https://api.nal.usda.gov/fdc/v1/foods/search", {"foods": [SEARCH_FOOD]}
        )
        with patch("backend.main.httpx.post", return_value=response) as request:
            with TestClient(app) as client:
                result = client.get("/api/foods/search?q=apple")

        self.assertEqual(result.status_code, 200)
        food = result.json()["items"][0]
        self.assertEqual(food["fdc_id"], 12345)
        self.assertEqual(food["nutrition_per_100g"]["calories"], 52)
        self.assertEqual(food["nutrition_per_100g"]["protein_g"], 2)
        self.assertEqual(request.call_args.kwargs["json"]["query"], "apple")

    def test_meal_nutrients_are_scaled_from_usda_by_portion_weight(self) -> None:
        response = api_response(
            "GET", "https://api.nal.usda.gov/fdc/v1/food/12345", FOOD_DETAIL
        )
        with patch("backend.main.httpx.get", return_value=response):
            with TestClient(app) as client:
                result = client.post(
                    "/api/meals",
                    json={"fdc_id": 12345, "portion_grams": 150},
                )
                meals = client.get("/api/meals")

        self.assertEqual(result.status_code, 201, result.text)
        saved = result.json()
        self.assertEqual(saved["calories"], 78)
        self.assertEqual(saved["protein_g"], 3)
        self.assertEqual(saved["carbs_g"], 21)
        self.assertEqual(saved["fat_g"], 0.6)
        self.assertEqual(saved["data_source"], "USDA FoodData Central")
        self.assertEqual(meals.json()[0]["fdc_id"], 12345)

    def test_search_requires_an_api_key(self) -> None:
        os.environ.pop("USDA_FDC_API_KEY", None)
        with TestClient(app) as client:
            response = client.get("/api/foods/search?q=apple")
        self.assertEqual(response.status_code, 503)
        self.assertIn("USDA_FDC_API_KEY", response.json()["detail"])

    def test_database_migrates_existing_meals_as_manual_entries(self) -> None:
        eaten_at = datetime.now().astimezone().isoformat(timespec="seconds")
        with closing(sqlite3.connect(database.DATABASE_PATH)) as connection:
            connection.execute(
                """
                CREATE TABLE meal_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    calories INTEGER NOT NULL,
                    protein_g REAL NOT NULL,
                    carbs_g REAL NOT NULL,
                    fat_g REAL NOT NULL,
                    portion_grams REAL,
                    eaten_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                INSERT INTO meal_entries
                    (name, calories, protein_g, carbs_g, fat_g, portion_grams, eaten_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                ("Old entry", 100, 5, 10, 2, 100, eaten_at),
            )
            connection.commit()

        with TestClient(app) as client:
            response = client.get("/api/meals")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()[0]["fdc_id"])
        self.assertEqual(response.json()[0]["data_source"], "Manual")


if __name__ == "__main__":
    unittest.main()
