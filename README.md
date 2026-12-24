# NutrIA

Aplicación web en español para registrar comidas, llevar un inventario sencillo
de alimentos y observar el progreso de peso e IMC. Incluye cuentas individuales,
un panel administrativo y sugerencias opcionales con Google Gemini.

## Inicio local

Requisitos: Python 3.10 o posterior.

Desde la carpeta del proyecto, en PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -r backend\requirements.txt
Copy-Item .env.example .env
```

Edita `.env` y define `ADMIN_PASSWORD` con una contraseña segura de al menos 12
caracteres. El nombre de administrador predeterminado es `admin`; puedes
cambiarlo con `ADMIN_USERNAME`. No se incluye una contraseña inicial en el
código. Inicia NutrIA:

```powershell
py -m uvicorn backend.main:app --reload
```

Abre <http://127.0.0.1:8000>. En el primer inicio se crean las tablas y la
cuenta de administración. Sin `ADMIN_PASSWORD`, el modo local permite crear
cuentas normales, pero no crea un administrador. La API interactiva está en
<http://127.0.0.1:8000/docs>.

Si actualizas una instalación SQLite anterior que tenga el perfil único, define
`ADMIN_PASSWORD` antes de iniciar esta versión: los registros existentes se
asignan al administrador durante la migración.

Las contraseñas se almacenan como hashes Argon2id. Cada sesión usa una cookie
`HttpOnly`, `SameSite=Strict`, válida por siete días y revocable al cerrar
sesión. Las comidas, el perfil, los pesajes y la despensa quedan asociados a la
cuenta que inició sesión.

## Despliegue en Render

El proyecto incluye un [Dockerfile](Dockerfile) para Render u otro proveedor que
admita contenedores. Para publicarlo en Render:

1. Sube el código a un repositorio de GitHub y crea una base de datos PostgreSQL
   administrada en Render.
2. Crea un **Web Service** conectado al repositorio y selecciona el entorno
   **Docker**. Render detectará el [Dockerfile](Dockerfile) en la raíz.
3. En las variables del servicio, configura:
   - `APP_ENV=production`
   - `DATABASE_URL`: URL interna de la base de datos PostgreSQL de Render.
   - `ADMIN_USERNAME=admin` (o el nombre que prefieras).
   - `ADMIN_PASSWORD`: usa **Generate** en Render para crear un secreto largo;
     no lo pongas en GitHub ni lo compartas por chat.
   - `USDA_FDC_API_KEY`: clave gratuita de USDA, necesaria para buscar comidas.
   - `GEMINI_API_KEY`: opcional, solo para activar los consejos con IA.
4. Define `/api/health` como ruta de comprobación de salud y despliega.

La primera ejecución crea el esquema en PostgreSQL y registra el usuario
administrador. Para acceder al panel, inicia sesión con `ADMIN_USERNAME` y el
secreto `ADMIN_PASSWORD` que configuraste en Render. NutrIA nunca devuelve ni
muestra la contraseña; el panel presenta nombres de usuario, fecha de registro,
último acceso, cantidad de inicios y hasta 100 eventos recientes de inicio de
sesión.

No despliegues con SQLite: el archivo local es adecuado para desarrollo, pero
no ofrece persistencia fiable entre instancias o reinicios del contenedor.
Configura `DATABASE_URL` con PostgreSQL antes de abrir el servicio al público.
El esquema PostgreSQL de referencia está en
[database/schema.sql](database/schema.sql); la aplicación crea las tablas al
iniciarse. Recomiendo **DBeaver Community** para administrar PostgreSQL; usa la
URL externa y las credenciales de la base administrada y limita el acceso por
IP; la URL interna de Render solo es accesible desde sus servicios.

## Variables de entorno

Consulta [.env.example](.env.example). Las claves de USDA y Gemini se mantienen
en el servidor y no se envían al navegador. En producción, Render debe
proporcionar `DATABASE_URL`, `ADMIN_PASSWORD` y `APP_ENV=production`; la cookie
de sesión se marca `Secure` automáticamente.

Solicita la clave gratuita de USDA en
[FoodData Central](https://fdc.nal.usda.gov/api-key-signup.html). Para activar
los consejos, agrega `GEMINI_API_KEY` y opcionalmente `GEMINI_MODEL`.
El modelo predeterminado es `gemini-3.5-flash-lite`.

## Funciones y API

- Registro, inicio y cierre de sesión.
- Perfil, comidas, despensa y pesajes aislados por usuario.
- Búsqueda en USDA FoodData Central y cálculo de nutrientes según gramos.
- Resumen, IMC y progreso de peso por cuenta.
- Consejos opcionales de Gemini, usando únicamente los datos de la cuenta actual.
- Panel de administración protegido por rol (`GET /api/admin/users`).
- `GET /api/health`: estado de la API y de la conexión a base de datos.

La base de datos registra eventos de creación de cuenta e inicio de sesión, no
contraseñas. Las búsquedas nutricionales son estimaciones basadas en USDA; una
receta, marca o método de cocción distinto puede cambiar los valores. El IMC es
una referencia general para adultos, no un diagnóstico. Las sugerencias de IA
son informativas y no sustituyen orientación profesional.

## Pruebas

```powershell
py -m unittest backend.test_nutrition
node --check frontend\js\app.js
```
