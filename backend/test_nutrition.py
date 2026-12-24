import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import database
from backend.main import app, get_day_bounds
from backend.models import User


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

ADMIN_PASSWORD = "TestAdministratorPassword!42"
ADMIN_USERNAME = "admin"
SESSION_COOKIE = "nutria_session"


def api_response(method: str, url: str, data: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json=data,
        request=httpx.Request(method, url),
    )


class NutritionApiTests(unittest.TestCase):
    def setUp(self) -> None:
        if database.engine is not None:
            database.engine.dispose()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_database_path = database.DATABASE_PATH
        database.DATABASE_PATH = Path(self.temp_dir.name) / "nutria-test.db"
        database.engine = None
        database.SessionLocal = None
        self.environment_keys = (
            "ADMIN_PASSWORD",
            "ADMIN_USERNAME",
            "APP_ENV",
            "DATABASE_URL",
            "NUTRIA_COOKIE_SECURE",
            "USDA_FDC_API_KEY",
        )
        self.original_environment = {
            key: os.environ.get(key) for key in self.environment_keys
        }
        os.environ.pop("DATABASE_URL", None)
        os.environ["ADMIN_PASSWORD"] = ADMIN_PASSWORD
        os.environ["ADMIN_USERNAME"] = ADMIN_USERNAME
        os.environ["APP_ENV"] = "development"
        os.environ["NUTRIA_COOKIE_SECURE"] = "false"
        os.environ["USDA_FDC_API_KEY"] = "test-key"

    def tearDown(self) -> None:
        if database.engine is not None:
            database.engine.dispose()
        database.engine = None
        database.SessionLocal = None
        database.DATABASE_PATH = self.original_database_path
        for key, value in self.original_environment.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp_dir.cleanup()

    def register(self, client: TestClient, username: str, password: str) -> dict:
        response = client.post(
            "/api/auth/register",
            json={"username": username, "password": password},
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def login_admin(self, client: TestClient) -> None:
        response = client.post(
            "/api/auth/login",
            json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        )
        self.assertEqual(response.status_code, 200, response.text)

    def test_data_is_isolated_between_accounts(self) -> None:
        with TestClient(app) as client:
            alice = self.register(client, "alice", "AliceSecurePassword!42")
            self.assertEqual(alice["role"], "user")
            alice_token = client.cookies.get(SESSION_COOKIE)

            profile = client.put(
                "/api/profile",
                json={"name": "Alice", "height_cm": 168},
            )
            self.assertEqual(profile.status_code, 200)
            weight = client.post("/api/weights", json={"weight_kg": 65})
            self.assertEqual(weight.status_code, 201)
            pantry = client.post(
                "/api/pantry",
                json={"name": "Avena", "quantity": 500, "unit": "g"},
            )
            self.assertEqual(pantry.status_code, 201)
            pantry_id = pantry.json()["id"]

            detail = api_response(
                "GET", "https://api.nal.usda.gov/fdc/v1/food/12345", FOOD_DETAIL
            )
            with patch("backend.main.httpx.get", return_value=detail):
                meal = client.post(
                    "/api/meals",
                    json={"fdc_id": 12345, "portion_grams": 150},
                )
            self.assertEqual(meal.status_code, 201, meal.text)

            client.cookies.clear()
            bob = self.register(client, "bob", "BobSecurePassword!42")
            self.assertEqual(bob["role"], "user")
            dashboard = client.get("/api/dashboard")
            self.assertEqual(dashboard.status_code, 200, dashboard.text)
            self.assertEqual(dashboard.json()["profile"]["name"], "bob")
            self.assertIsNone(dashboard.json()["weight"])
            self.assertEqual(dashboard.json()["pantry_count"], 0)
            self.assertEqual(dashboard.json()["nutrition_today"]["meal_count"], 0)
            self.assertEqual(client.get("/api/pantry").json(), [])
            self.assertEqual(client.get("/api/meals").json(), [])

            forbidden_delete = client.delete(f"/api/pantry/{pantry_id}")
            self.assertEqual(forbidden_delete.status_code, 404)

            alice_dashboard = client.get(
                "/api/dashboard",
                headers={"Cookie": f"{SESSION_COOKIE}={alice_token}"},
            )
            self.assertEqual(alice_dashboard.status_code, 200)
            self.assertEqual(alice_dashboard.json()["profile"]["name"], "Alice")
            self.assertEqual(alice_dashboard.json()["weight"]["weight_kg"], 65)
            self.assertEqual(alice_dashboard.json()["pantry_count"], 1)
            self.assertEqual(alice_dashboard.json()["nutrition_today"]["meal_count"], 1)

    def test_private_api_requires_a_session(self) -> None:
        with TestClient(app) as client:
            for path in (
                "/api/profile",
                "/api/weights",
                "/api/pantry",
                "/api/meals",
                "/api/dashboard",
                "/api/foods/search?q=apple",
            ):
                with self.subTest(path=path):
                    self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(client.post("/api/advice").status_code, 401)

    def test_session_cookie_is_http_only_and_same_site_strict(self) -> None:
        with TestClient(app) as client:
            response = client.post(
                "/api/auth/register",
                json={"username": "cookie_user", "password": "CookieSecurePassword!42"},
            )
        cookie = response.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=strict", cookie)
        self.assertIn("max-age=604800", cookie)

    def test_production_session_cookie_is_secure(self) -> None:
        os.environ["APP_ENV"] = "production"
        os.environ["NUTRIA_COOKIE_SECURE"] = "false"
        with TestClient(app) as client:
            response = client.post(
                "/api/auth/register",
                json={"username": "secure_user", "password": "SecureCookiePassword!42"},
            )
        self.assertIn("secure", response.headers["set-cookie"].lower())

    def test_production_startup_requires_admin_password(self) -> None:
        os.environ.pop("ADMIN_PASSWORD", None)
        os.environ["APP_ENV"] = "production"
        with self.assertRaisesRegex(RuntimeError, "ADMIN_PASSWORD"):
            with TestClient(app):
                pass

    def test_admin_view_contains_account_activity_but_no_passwords(self) -> None:
        with TestClient(app) as client:
            self.register(client, "new_user", "NewUserSecurePassword!42")
            client.cookies.clear()
            user_login = client.post(
                "/api/auth/login",
                json={"username": "new_user", "password": "NewUserSecurePassword!42"},
            )
            self.assertEqual(user_login.status_code, 200)
            client.cookies.clear()

            admin_login = client.post(
                "/api/auth/login",
                json={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
            )
            self.assertEqual(admin_login.status_code, 200)
            result = client.get("/api/admin/users")
            self.assertEqual(result.status_code, 200, result.text)
            user = next(item for item in result.json()["users"] if item["username"] == "new_user")
            self.assertEqual(
                set(user),
                {"username", "registered_at", "last_login_at", "login_count"},
            )
            self.assertEqual(user["login_count"], 1)
            self.assertTrue(user["registered_at"])
            self.assertTrue(user["last_login_at"])
            self.assertTrue(
                any(event["username"] == "new_user" for event in result.json()["logins"])
            )
            self.assertNotIn("password", result.text.lower())
            self.assertNotIn("password_hash", result.text.lower())

            regular_client = client
            regular_client.cookies.clear()
            regular_client.post(
                "/api/auth/login",
                json={"username": "new_user", "password": "NewUserSecurePassword!42"},
            )
            denied = regular_client.get("/api/admin/users")
            self.assertEqual(denied.status_code, 403)

            with database.SessionLocal() as db:
                stored_user = db.scalar(select(User).where(User.username == "new_user"))
                self.assertIsNotNone(stored_user)
                self.assertNotEqual(stored_user.password_hash, "NewUserSecurePassword!42")

    def test_logout_revokes_the_session_token(self) -> None:
        with TestClient(app) as client:
            self.register(client, "signout", "SignOutSecurePassword!42")
            token = client.cookies.get(SESSION_COOKIE)
            response = client.post("/api/auth/logout")
            self.assertEqual(response.status_code, 204)
            session_response = client.get(
                "/api/auth/me",
                headers={"Cookie": f"{SESSION_COOKIE}={token}"},
            )
            self.assertEqual(session_response.status_code, 401)

    def test_local_day_bounds_apply_the_browser_utc_offset(self) -> None:
        start, end = get_day_bounds(date(2026, 6, 1), 360)
        self.assertEqual(start, datetime(2026, 6, 1, 6, tzinfo=timezone.utc))
        self.assertEqual(end, datetime(2026, 6, 2, 6, tzinfo=timezone.utc))

    def test_food_search_returns_nutrition_per_100_grams(self) -> None:
        response = api_response(
            "POST",
            "https://api.nal.usda.gov/fdc/v1/foods/search",
            {"foods": [SEARCH_FOOD]},
        )
        with patch("backend.main.httpx.post", return_value=response) as request:
            with TestClient(app) as client:
                self.login_admin(client)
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
                self.login_admin(client)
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
            self.login_admin(client)
            response = client.get("/api/foods/search?q=apple")
        self.assertEqual(response.status_code, 503)
        self.assertIn("USDA_FDC_API_KEY", response.json()["detail"])

    def test_legacy_single_profile_data_moves_to_bootstrap_admin(self) -> None:
        eaten_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with closing(sqlite3.connect(database.DATABASE_PATH)) as connection:
            connection.executescript(
                """
                CREATE TABLE user_profile (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    name TEXT NOT NULL DEFAULT 'Mi perfil',
                    height_cm REAL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE weight_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    weight_kg REAL NOT NULL,
                    logged_at TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE food_inventory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    quantity_grams REAL NOT NULL,
                    added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE meal_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    calories INTEGER NOT NULL,
                    protein_g REAL NOT NULL,
                    carbs_g REAL NOT NULL,
                    fat_g REAL NOT NULL,
                    portion_grams REAL,
                    eaten_at TEXT NOT NULL
                );
                INSERT INTO user_profile (id, name, height_cm) VALUES (1, 'Perfil anterior', 170);
                INSERT INTO weight_logs (weight_kg, logged_at) VALUES (70, date('now'));
                INSERT INTO food_inventory (name, quantity_grams) VALUES ('Arroz', 300);
                """
            )
            connection.execute(
                """
                INSERT INTO meal_entries
                    (name, calories, protein_g, carbs_g, fat_g, portion_grams, eaten_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                ("Comida anterior", 100, 5, 10, 2, 100, eaten_at),
            )
            connection.commit()

        with TestClient(app) as client:
            self.login_admin(client)
            dashboard = client.get("/api/dashboard")
            self.assertEqual(dashboard.status_code, 200, dashboard.text)
            self.assertEqual(dashboard.json()["profile"]["name"], "Perfil anterior")
            self.assertEqual(dashboard.json()["weight"]["weight_kg"], 70)
            self.assertEqual(dashboard.json()["pantry_count"], 1)
            meals = client.get("/api/meals")
            self.assertEqual(meals.status_code, 200, meals.text)
            self.assertEqual(meals.json()[0]["data_source"], "Manual")


if __name__ == "__main__":
    unittest.main()
