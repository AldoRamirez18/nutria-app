const messageBox = document.querySelector("#app-message");
let messageTimer;
let selectedFood = null;
let currentUser = null;

function showMessage(message, success = false) {
  messageBox.textContent = message;
  messageBox.classList.toggle("success", success);
  messageBox.classList.add("visible");
  window.clearTimeout(messageTimer);
  messageTimer = window.setTimeout(() => messageBox.classList.remove("visible"), 4200);
}

async function api(path, options = {}) {
  const response = await fetch(`/api${path}`, {
    ...options,
    headers: {
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...options.headers,
    },
  });
  if (response.status === 204) return null;
  const data = await response.json();
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "Ocurrió un error.";
    const error = new Error(detail);
    error.status = response.status;
    throw error;
  }
  return data;
}

function formatNumber(value, decimals = 0) {
  return Number(value || 0).toLocaleString("es-MX", {
    maximumFractionDigits: decimals,
    minimumFractionDigits: 0,
  });
}

function formatQuantity(grams) {
  const amount = Number(grams);
  return amount >= 1000
    ? `${formatNumber(amount / 1000, 2)} kg`
    : `${formatNumber(amount, 0)} g`;
}

function localDateString(date = new Date()) {
  const offsetDate = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
  return offsetDate.toISOString().slice(0, 10);
}

function localDayQuery() {
  return `day=${localDateString()}&utc_offset_minutes=${new Date().getTimezoneOffset()}`;
}

function setView(viewName) {
  if (viewName === "admin" && currentUser?.role !== "admin") return;
  document.querySelectorAll(".page-view").forEach((view) => {
    const active = view.id === `view-${viewName}`;
    view.hidden = !active;
    view.classList.toggle("active", active);
  });
  document.querySelectorAll("[data-view-link]").forEach((link) => {
    link.classList.toggle("active", link.dataset.viewLink === viewName);
    if (link.matches("button")) {
      link.setAttribute("aria-current", link.dataset.viewLink === viewName ? "page" : "false");
    }
  });
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function makeElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function mealRow(meal) {
  const row = makeElement("div", "list-row");
  row.append(makeElement("span", "item-avatar", "♧"));
  const info = makeElement("span", "item-info");
  info.append(makeElement("strong", "", meal.name));
  info.append(
    makeElement(
      "small",
      "",
      `${meal.portion_grams ? `${formatNumber(meal.portion_grams)} g · ` : ""}${formatNumber(meal.protein_g, 1)} g proteína · ${meal.data_source || "Registro"}`,
    ),
  );
  row.append(info, makeElement("span", "item-trailing", `${formatNumber(meal.calories)} kcal`));
  return row;
}

function renderFoodResult(food) {
  const button = makeElement("button", "food-search-result");
  button.type = "button";
  button.append(
    makeElement("strong", "", food.description),
    makeElement(
      "small",
      "",
      [food.brand_owner, food.data_type].filter(Boolean).join(" · ") || "Alimento USDA",
    ),
  );
  button.addEventListener("click", () => selectFood(food));
  return button;
}

function selectFood(food) {
  selectedFood = food;
  const selected = document.querySelector("#selected-food");
  selected.classList.remove("empty-state");
  selected.replaceChildren(
    makeElement("strong", "selected-food-name", food.description),
    makeElement(
      "small",
      "selected-food-detail",
      [food.brand_owner, food.data_type, "Fuente: USDA FoodData Central"].filter(Boolean).join(" · "),
    ),
  );

  const nutrition = food.nutrition_per_100g;
  document.querySelector("#food-calories-100").textContent = `${formatNumber(nutrition.calories)} kcal`;
  document.querySelector("#food-protein-100").textContent = `${formatNumber(nutrition.protein_g, 1)} g`;
  document.querySelector("#food-carbs-100").textContent = `${formatNumber(nutrition.carbs_g, 1)} g`;
  document.querySelector("#food-fat-100").textContent = `${formatNumber(nutrition.fat_g, 1)} g`;
  document.querySelector("#nutrition-preview").hidden = false;
  document.querySelector("#save-meal-button").disabled = false;
  updatePortionPreview();
}

function updatePortionPreview() {
  const preview = document.querySelector("#portion-preview");
  const grams = Number(document.querySelector("#portion-grams").value);
  if (!selectedFood || !Number.isFinite(grams) || grams <= 0) {
    preview.textContent = "Selecciona un alimento y una porción en gramos.";
    return;
  }

  const factor = grams / 100;
  const nutrition = selectedFood.nutrition_per_100g;
  preview.replaceChildren(
    makeElement("strong", "", `Estimación para ${formatNumber(grams)} g`),
    makeElement(
      "span",
      "",
      `${formatNumber(nutrition.calories * factor)} kcal · ${formatNumber(nutrition.protein_g * factor, 1)} g proteína · ${formatNumber(nutrition.carbs_g * factor, 1)} g carbohidratos · ${formatNumber(nutrition.fat_g * factor, 1)} g grasas`,
    ),
  );
}

function pantryRow(item, deletable = false) {
  const row = makeElement("div", "list-row");
  row.append(makeElement("span", "item-avatar", "♧"));
  const info = makeElement("span", "item-info");
  info.append(makeElement("strong", "", item.name));
  info.append(makeElement("small", "", "Disponible en tu cocina"));
  row.append(info, makeElement("span", "item-trailing", formatQuantity(item.quantity_grams)));
  if (deletable) {
    const remove = makeElement("button", "delete-button", "×");
    remove.type = "button";
    remove.setAttribute("aria-label", `Eliminar ${item.name} de la despensa`);
    remove.addEventListener("click", async () => {
      if (!window.confirm(`¿Eliminar ${item.name} de tu despensa?`)) return;
      try {
        await api(`/pantry/${item.id}`, { method: "DELETE" });
        await Promise.all([loadPantry(), loadDashboard()]);
        showMessage("Ingrediente eliminado.", true);
      } catch (error) {
        showMessage(error.message);
      }
    });
    row.append(remove);
  }
  return row;
}

function fillList(container, items, emptyText, createRow) {
  container.replaceChildren();
  if (!items.length) {
    container.classList.add("empty-state");
    container.textContent = emptyText;
    return;
  }
  container.classList.remove("empty-state");
  items.forEach((item) => container.append(createRow(item)));
}

function drawWeightChart(svg, weights) {
  const namespace = "http://www.w3.org/2000/svg";
  svg.replaceChildren();
  const width = 700;
  const height = 210;
  const padding = { top: 18, right: 25, bottom: 29, left: 48 };
  if (!weights.length) {
    const empty = document.createElementNS(namespace, "text");
    empty.setAttribute("x", "350");
    empty.setAttribute("y", "105");
    empty.setAttribute("text-anchor", "middle");
    empty.setAttribute("class", "chart-empty");
    empty.textContent = "Registra tu peso para ver tu progreso";
    svg.append(empty);
    return;
  }

  const values = weights.map((entry) => Number(entry.weight_kg));
  const min = Math.min(...values);
  const max = Math.max(...values);
  const range = Math.max(max - min, 1);
  const points = weights.map((entry, index) => ({
    x: padding.left + (weights.length === 1 ? (width - padding.left - padding.right) / 2 : (index * (width - padding.left - padding.right)) / (weights.length - 1)),
    y: padding.top + ((max - Number(entry.weight_kg) + range * 0.12) / (range * 1.24)) * (height - padding.top - padding.bottom),
    weight: Number(entry.weight_kg),
    date: entry.logged_at,
  }));

  for (let index = 0; index < 3; index += 1) {
    const y = padding.top + (index * (height - padding.top - padding.bottom)) / 2;
    const line = document.createElementNS(namespace, "line");
    line.setAttribute("x1", String(padding.left));
    line.setAttribute("x2", String(width - padding.right));
    line.setAttribute("y1", String(y));
    line.setAttribute("y2", String(y));
    line.setAttribute("class", "chart-gridline");
    svg.append(line);
  }

  const path = document.createElementNS(namespace, "polyline");
  path.setAttribute("points", points.map(({ x, y }) => `${x},${y}`).join(" "));
  path.setAttribute("class", "chart-line");
  svg.append(path);

  points.forEach((point, index) => {
    const circle = document.createElementNS(namespace, "circle");
    circle.setAttribute("cx", String(point.x));
    circle.setAttribute("cy", String(point.y));
    circle.setAttribute("r", index === points.length - 1 ? "5.5" : "4");
    circle.setAttribute("class", "chart-point");
    const title = document.createElementNS(namespace, "title");
    title.textContent = `${point.date}: ${formatNumber(point.weight, 1)} kg`;
    circle.append(title);
    svg.append(circle);
  });

  const first = points[0];
  const last = points[points.length - 1];
  [first, last].forEach((point, index) => {
    const label = document.createElementNS(namespace, "text");
    label.setAttribute("x", String(point.x));
    label.setAttribute("y", String(height - 5));
    label.setAttribute("text-anchor", index === 0 ? "start" : "end");
    label.setAttribute("class", "chart-label");
    label.textContent = point.date;
    svg.append(label);
  });
}

function renderDashboard(data) {
  const profileName = data.profile.name || "Mi perfil";
  document.querySelector("#welcome-name").textContent = profileName;
  document.querySelector("#top-name").textContent = profileName;
  document.querySelector("#sidebar-name").textContent = profileName;

  const weight = data.weight ? Number(data.weight.weight_kg) : null;
  document.querySelector("#metric-weight").replaceChildren(
    document.createTextNode(weight === null ? "—" : formatNumber(weight, 1)),
    Object.assign(document.createElement("span"), { textContent: " kg" }),
  );
  document.querySelector("#metric-weight-note").textContent = data.weight
    ? `Último registro · ${data.weight.logged_at}`
    : "Agrega tu primer registro";
  document.querySelector("#metric-bmi").textContent = data.bmi === null ? "—" : formatNumber(data.bmi, 1);
  document.querySelector("#metric-bmi-note").textContent = data.bmi_category || "Completa tu estatura y peso";
  document.querySelector("#metric-meals").textContent = formatNumber(data.nutrition_today.meal_count);
  document.querySelector("#metric-pantry").replaceChildren(
    document.createTextNode(formatNumber(data.pantry_count)),
    Object.assign(document.createElement("span"), { textContent: " alimentos" }),
  );

  const nutrition = data.nutrition_today;
  document.querySelector("#total-calories").textContent = formatNumber(nutrition.calories);
  document.querySelector("#total-protein").textContent = `${formatNumber(nutrition.protein_g, 1)} g`;
  document.querySelector("#total-carbs").textContent = `${formatNumber(nutrition.carbs_g, 1)} g`;
  document.querySelector("#total-fat").textContent = `${formatNumber(nutrition.fat_g, 1)} g`;
  const macros = [nutrition.protein_g, nutrition.carbs_g, nutrition.fat_g].map(Number);
  const maxMacro = Math.max(...macros, 1);
  ["protein", "carbs", "fat"].forEach((name, index) => {
    document.querySelector(`#bar-${name}`).style.width = `${Math.max(3, (macros[index] / maxMacro) * 100)}%`;
  });

  const weightsPromise = loadWeights();
  fillList(document.querySelector("#dashboard-meals"), data.recent_meals, "Aún no has registrado comidas hoy.", mealRow);
  fillList(document.querySelector("#dashboard-pantry"), data.pantry_preview, "Agrega alimentos para tenerlos a mano.", pantryRow);
  return weightsPromise;
}

async function loadDashboard() {
  const data = await api(`/dashboard?${localDayQuery()}`);
  renderDashboard(data);
}

async function loadMeals() {
  const meals = await api(`/meals?${localDayQuery()}`);
  fillList(document.querySelector("#meal-list"), meals, "Todavía no hay comidas registradas.", mealRow);
}

async function loadPantry() {
  const items = await api("/pantry");
  document.querySelector("#pantry-count-tag").textContent = `${items.length} ${items.length === 1 ? "ALIMENTO" : "ALIMENTOS"}`;
  fillList(document.querySelector("#pantry-list"), items, "Tu despensa está vacía por ahora.", (item) => pantryRow(item, true));
}

async function loadWeights() {
  const weights = await api("/weights?days=90");
  drawWeightChart(document.querySelector("#weight-chart"), weights);
  drawWeightChart(document.querySelector("#progress-chart"), weights);

  const latest = weights[weights.length - 1];
  document.querySelector("#chart-current").textContent = latest
    ? `${formatNumber(latest.weight_kg, 1)} kg`
    : "Aún sin registros";
  const trend = document.querySelector("#chart-change");
  const change = weights.length > 1
    ? Number(weights[weights.length - 1].weight_kg) - Number(weights[0].weight_kg)
    : null;
  trend.className = "trend-pill";
  if (change === null) {
    trend.textContent = latest ? "1 registro" : "Agrega tu peso";
  } else {
    trend.textContent = `${change > 0 ? "+" : ""}${formatNumber(change, 1)} kg en 90 días`;
    trend.classList.add(change > 0 ? "negative" : "positive");
  }
}

async function loadProfile() {
  const profile = await api("/profile");
  const form = document.querySelector("#profile-form");
  form.elements.name.value = profile.name || "";
  form.elements.height_cm.value = profile.height_cm || "";
}

function formatDateTime(value) {
  if (!value) return "Sin registros";
  return new Date(value).toLocaleString("es-MX", {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

async function loadAdminData() {
  const data = await api("/admin/users");
  const usersTable = document.querySelector("#admin-users");
  const usersEmpty = document.querySelector("#admin-users-empty");
  usersTable.replaceChildren();
  usersEmpty.hidden = data.users.length > 0;
  data.users.forEach((user) => {
    const row = document.createElement("tr");
    [
      user.username,
      formatDateTime(user.registered_at),
      formatDateTime(user.last_login_at),
      formatNumber(user.login_count),
    ].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = value;
      row.append(cell);
    });
    usersTable.append(row);
  });

  const logins = data.logins.map((entry) => {
    const row = makeElement("div", "list-row");
    row.append(makeElement("span", "item-avatar", "↗"));
    const info = makeElement("span", "item-info");
    info.append(makeElement("strong", "", entry.username));
    info.append(makeElement("small", "", formatDateTime(entry.occurred_at)));
    row.append(info);
    return row;
  });
  fillList(
    document.querySelector("#admin-logins"),
    logins,
    "Aún no hay inicios de sesión registrados.",
    (row) => row,
  );
}

function setAuthMode(register) {
  document.querySelector("#login-form").hidden = register;
  document.querySelector("#register-form").hidden = !register;
  document.querySelector("#show-register").hidden = register;
  document.querySelector("#show-login").hidden = !register;
  document.querySelector("#auth-title").textContent = register
    ? "Crea tu cuenta de NutrIA"
    : "Qué bueno tenerte aquí";
  document.querySelector("#auth-error").hidden = true;
}

function showAuthError(message) {
  const error = document.querySelector("#auth-error");
  error.textContent = message;
  error.hidden = false;
}

async function enterApp(user) {
  currentUser = user;
  document.querySelector("#auth-screen").hidden = true;
  document.querySelector(".app-shell").hidden = false;
  document.querySelector("#admin-nav-link").hidden = user.role !== "admin";
  if (user.role !== "admin") {
    document.querySelector("#admin-users").replaceChildren();
    document.querySelector("#admin-logins").replaceChildren();
  }
  setView("dashboard");
  setTodayDate();
  try {
    await Promise.all([loadDashboard(), loadMeals(), loadPantry(), loadProfile()]);
    if (user.role === "admin") await loadAdminData();
  } catch (error) {
    showMessage(`No se pudo cargar NutrIA: ${error.message}`);
  }
}

function setTodayDate() {
  const now = new Date();
  document.querySelector("#today-label").textContent = new Intl.DateTimeFormat("es-MX", {
    weekday: "long",
    day: "numeric",
    month: "long",
  }).format(now);
  document.querySelector("#weight-form").elements.logged_at.value = localDateString();
}

document.querySelectorAll("[data-view-link]").forEach((link) => {
  link.addEventListener("click", () => setView(link.dataset.viewLink));
});

document.querySelector("#show-register").addEventListener("click", () => setAuthMode(true));
document.querySelector("#show-login").addEventListener("click", () => setAuthMode(false));

async function submitAuthForm(event, path) {
  event.preventDefault();
  const form = event.currentTarget;
  const submitButton = form.querySelector('button[type="submit"]');
  const data = new FormData(form);
  submitButton.disabled = true;
  try {
    const user = await api(path, {
      method: "POST",
      body: JSON.stringify({
        username: data.get("username"),
        password: data.get("password"),
      }),
    });
    form.reset();
    await enterApp(user);
  } catch (error) {
    showAuthError(error.message);
  } finally {
    submitButton.disabled = false;
  }
}

document.querySelector("#login-form").addEventListener("submit", (event) => {
  void submitAuthForm(event, "/auth/login");
});

document.querySelector("#register-form").addEventListener("submit", (event) => {
  void submitAuthForm(event, "/auth/register");
});

document.querySelector("#logout-button").addEventListener("click", async () => {
  try {
    await api("/auth/logout", { method: "POST" });
    currentUser = null;
    document.querySelector(".app-shell").hidden = true;
    document.querySelector("#auth-screen").hidden = false;
    document.querySelector("#admin-nav-link").hidden = true;
    document.querySelector("#admin-users").replaceChildren();
    document.querySelector("#admin-logins").replaceChildren();
    setAuthMode(false);
  } catch (error) {
    showMessage(error.message);
  }
});

document.querySelector("#meal-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!selectedFood) {
    showMessage("Busca y selecciona un alimento antes de registrarlo.");
    return;
  }
  const portionGrams = Number(document.querySelector("#portion-grams").value);
  if (!Number.isFinite(portionGrams) || portionGrams <= 0) {
    showMessage("Indica una porción válida en gramos.");
    return;
  }
  const button = document.querySelector("#save-meal-button");
  button.disabled = true;
  button.textContent = "Calculando nutrientes…";
  try {
    await api("/meals", {
      method: "POST",
      body: JSON.stringify({
        fdc_id: selectedFood.fdc_id,
        portion_grams: portionGrams,
      }),
    });
    selectedFood = null;
    document.querySelector("#selected-food").className = "selected-food empty-state";
    document.querySelector("#selected-food").textContent = "Primero busca y elige un alimento.";
    document.querySelector("#nutrition-preview").hidden = true;
    document.querySelector("#portion-grams").value = "100";
    updatePortionPreview();
    await Promise.all([loadMeals(), loadDashboard()]);
    showMessage("Comida guardada. ¡Los nutrientes se calcularon desde USDA!", true);
  } catch (error) {
    showMessage(error.message);
  } finally {
    button.disabled = !selectedFood;
    button.textContent = "Agregar comida de hoy";
  }
});

document.querySelector("#food-search-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const query = document.querySelector("#food-query").value.trim();
  const button = document.querySelector("#food-search-button");
  const results = document.querySelector("#food-search-results");
  if (query.length < 2) {
    showMessage("Escribe al menos dos letras para buscar.");
    return;
  }

  selectedFood = null;
  document.querySelector("#selected-food").className = "selected-food empty-state";
  document.querySelector("#selected-food").textContent = "Primero busca y elige un alimento.";
  document.querySelector("#nutrition-preview").hidden = true;
  document.querySelector("#save-meal-button").disabled = true;
  results.classList.add("empty-state");
  results.textContent = "Buscando en USDA FoodData Central…";
  button.disabled = true;
  button.textContent = "Buscando…";
  try {
    const data = await api(`/foods/search?q=${encodeURIComponent(query)}`);
    fillList(
      results,
      data.items,
      "No encontramos coincidencias con calorías y macronutrientes completos. Prueba con otro nombre.",
      renderFoodResult,
    );
  } catch (error) {
    results.classList.add("empty-state");
    results.textContent = "No se pudo completar la búsqueda.";
    showMessage(error.message);
  } finally {
    button.disabled = false;
    button.textContent = "⌕ Buscar en USDA";
  }
});

document.querySelector("#portion-grams").addEventListener("input", updatePortionPreview);

document.querySelector("#pantry-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const data = new FormData(form);
  try {
    await api("/pantry", {
      method: "POST",
      body: JSON.stringify({
        name: data.get("name"),
        quantity: Number(data.get("quantity")),
        unit: data.get("unit"),
      }),
    });
    form.reset();
    await Promise.all([loadPantry(), loadDashboard()]);
    showMessage("Ingrediente agregado a tu despensa.", true);
  } catch (error) {
    showMessage(error.message);
  }
});

document.querySelector("#profile-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const data = new FormData(form);
  try {
    await api("/profile", {
      method: "PUT",
      body: JSON.stringify({
        name: data.get("name"),
        height_cm: Number(data.get("height_cm")),
      }),
    });
    await loadDashboard();
    showMessage("Perfil actualizado.", true);
  } catch (error) {
    showMessage(error.message);
  }
});

document.querySelector("#weight-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const data = new FormData(form);
  try {
    await api("/weights", {
      method: "POST",
      body: JSON.stringify({
        weight_kg: Number(data.get("weight_kg")),
        logged_at: data.get("logged_at"),
      }),
    });
    form.elements.weight_kg.value = "";
    await loadDashboard();
    showMessage("Registro de peso guardado.", true);
  } catch (error) {
    showMessage(error.message);
  }
});

document.querySelector("#advice-button").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  button.textContent = "Preparando tus ideas…";
  try {
    const result = await api(`/advice?${localDayQuery()}`, { method: "POST" });
    document.querySelector("#advice-text").textContent = result.advice;
    document.querySelector("#advice-result").hidden = false;
  } catch (error) {
    showMessage(error.message);
  } finally {
    button.disabled = false;
    button.replaceChildren(document.createTextNode("✳ Obtener mis sugerencias"));
  }
});

(async function initializeApp() {
  try {
    const user = await api("/auth/me");
    await enterApp(user);
  } catch (error) {
    if (error.status !== 401) showAuthError(`No se pudo conectar con NutrIA: ${error.message}`);
  }
})();