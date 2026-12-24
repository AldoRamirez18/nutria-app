# NutrIA

Aplicación web en español para registrar comidas, llevar un inventario sencillo
de alimentos y observar el progreso de peso e IMC. Incluye sugerencias opcionales
con Google Gemini.

## Requisitos

- Python 3.10 o posterior.
- Una clave de Google Gemini solo si quieres activar los consejos de IA.
- Una clave gratuita de USDA FoodData Central para buscar y calcular los nutrientes de las comidas.

## Inicio rápido

Desde la carpeta del proyecto, en PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -r backend\requirements.txt
Copy-Item .env.example .env
py -m uvicorn backend.main:app --reload
```

Abre <http://127.0.0.1:8000>. La API interactiva está en
<http://127.0.0.1:8000/docs>. La primera ejecución crea `database/nutria.db`
automáticamente y prepara las tablas desde [database/schema.sql](database/schema.sql).
Para usar la búsqueda nutricional, añade `USDA_FDC_API_KEY` a `.env`; la sección
siguiente explica cómo obtenerla.

## Activar sugerencias de IA

Agrega tu clave de Google AI Studio al archivo `.env`:

```dotenv
GEMINI_API_KEY=tu_clave_de_api
GEMINI_MODEL=gemini-2.5-flash
```

Reinicia el servidor después de cambiar el archivo. La clave se mantiene en el
servidor y no se envía al navegador. Al pedir sugerencias, NutrIA envía a Gemini
la estatura, historial reciente de peso, resumen nutricional del día y nombres
y cantidades de los alimentos disponibles; no envía el nombre del perfil. Sin
clave, el resto de la aplicación funciona y la sección IA explica que falta
configurarla.

## Búsqueda y cálculo nutricional de comidas

En **Mis comidas**, busca un ingrediente o producto, selecciona el resultado
correcto e indica el peso de tu porción en gramos. NutrIA consulta USDA FoodData
Central y calcula kcal, proteína, carbohidratos y grasas escalando sus valores
por 100 g. El cálculo se realiza en el servidor y guarda el alimento, su ID de
USDA y los nutrientes calculados.

Solicita una clave gratuita en
[USDA FoodData Central](https://fdc.nal.usda.gov/api-key-signup.html) y agrégala
a `.env`:

```dotenv
USDA_FDC_API_KEY=tu_clave_de_usda
```

Reinicia el servidor después de guardarla. La clave nunca se envía al navegador.
La búsqueda incluye alimentos genéricos y productos de marca cuando están
disponibles; los datos se atribuyen a
[USDA FoodData Central](https://fdc.nal.usda.gov/). Los resultados son
estimaciones: el peso en gramos debe ser correcto y una receta, marca o método
de cocción distinto puede cambiar los nutrientes. Si no hay datos completos,
NutrIA no inventa valores y pide probar otra búsqueda.

## Datos y administrador de base de datos

La versión inicial usa SQLite, que no requiere instalar un servidor y guarda sus
datos localmente en `database/nutria.db`. Recomiendo **DBeaver Community** para
administrar la base: es gratuito, multiplataforma y permite abrir ese archivo
SQLite. Crea una conexión SQLite en DBeaver y selecciona `database/nutria.db`.
Si el archivo aún no existe, inicia la aplicación una vez.

SQLite está pensado para esta versión local/de demostración. Antes de publicar
la aplicación para varios usuarios, agrega autenticación y migra a PostgreSQL
con migraciones versionadas; el esquema SQL adjunto corresponde a SQLite.

## API principal

- `GET /api/dashboard`: resumen del día, IMC, peso reciente y despensa.
- `GET|PUT /api/profile`: consulta o actualiza nombre y estatura.
- `GET|POST /api/weights`: consulta o registra peso (kg y fecha).
- `GET|POST|DELETE /api/pantry`: consulta, agrega o elimina ingredientes.
  El alta acepta gramos (`g`) o kilogramos (`kg`) y almacena gramos.
- `GET /api/foods/search?q=...`: busca alimentos en USDA.
- `GET|POST /api/meals`: consulta comidas o registra un `fdc_id` y una porción
  en gramos; el servidor obtiene y calcula los nutrientes.
- `POST /api/advice`: solicita sugerencias a Gemini.
- `GET /api/health`: comprobación básica de disponibilidad.

## Alcance y salud

Es un prototipo local de un solo perfil y todavía no tiene inicio de sesión.
Las calorías/macronutrientes son los datos que registra el usuario; NutrIA no
los verifica. El IMC es una referencia general para adultos, no un diagnóstico
ni una medida completa de salud. Las sugerencias de IA son informativas y no
sustituyen orientación profesional.