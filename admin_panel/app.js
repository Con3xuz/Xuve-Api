(() => {
  const TOKEN_KEY = "xuve_admin_token";
  const USER_KEY = "xuve_admin_user";

  const state = {
    token: sessionStorage.getItem(TOKEN_KEY) || "",
    user: JSON.parse(sessionStorage.getItem(USER_KEY) || "null"),
    section: "overview",
    vehicleFilter: "pending",
    vehicleSearch: "",
    userSearch: "",
    serviceFilter: "all",
    disputeFilter: "all",
    walletFilter: "pendiente",
    kycFilter: "all",
    blobUrls: [],
  };

  const $ = (sel) => document.querySelector(sel);
  const esc = (v) =>
    String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  function fmtDate(iso) {
    if (!iso) return "—";
    try {
      return new Date(iso).toLocaleString("es-VE", {
        dateStyle: "short",
        timeStyle: "short",
      });
    } catch {
      return iso;
    }
  }

  function showToast(msg, type = "info") {
    const box = $("#toast-container");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => el.remove(), 4000);
  }

  function clearBlobUrls() {
    for (const u of state.blobUrls) URL.revokeObjectURL(u);
    state.blobUrls = [];
  }

  function getMfaHeader() {
    const otp = ($("#mfa-otp-input")?.value || "").trim();
    return otp ? { "X-MFA-Token": otp } : {};
  }

  async function apiFetch(path, options = {}) {
    const headers = {
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}),
      ...getMfaHeader(),
      ...(options.headers || {}),
    };
    const res = await fetch(path, {
      ...options,
      headers,
    });
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { detail: text };
    }
    if (!res.ok) {
      if (res.status === 401) {
        logout(false);
      }
      const msg =
        typeof data.detail === "string"
          ? data.detail
          : data.message || `Error HTTP ${res.status}`;
      throw new Error(msg);
    }
    return data;
  }

  async function loadProtectedImage(url, imgEl, fallbackEl) {
    if (!url) return;
    try {
      const res = await fetch(url, {
        headers: state.token ? { Authorization: `Bearer ${state.token}` } : {},
      });
      if (!res.ok) throw new Error("No disponible");
      const blob = await res.blob();
      const objUrl = URL.createObjectURL(blob);
      state.blobUrls.push(objUrl);
      imgEl.src = objUrl;
      imgEl.classList.remove("hidden");
      if (fallbackEl) fallbackEl.classList.add("hidden");
    } catch {
      if (fallbackEl) fallbackEl.textContent = "No se pudo cargar la foto";
    }
  }

  // Modal helpers
  function openModal({ title, bodyHtml, footerHtml = "" }) {
    $("#modal-title").textContent = title;
    $("#modal-body").innerHTML = bodyHtml;
    $("#modal-footer").innerHTML = footerHtml;
    $("#modal-backdrop").classList.remove("hidden");
  }

  function closeModal() {
    $("#modal-backdrop").classList.add("hidden");
    $("#modal-body").innerHTML = "";
    $("#modal-footer").innerHTML = "";
  }

  function logout(notify = true) {
    state.token = "";
    state.user = null;
    sessionStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem(USER_KEY);
    clearBlobUrls();
    $("#app-view").classList.add("hidden");
    $("#login-view").classList.remove("hidden");
    if (notify) showToast("Sesión cerrada", "info");
  }

  function showApp() {
    $("#login-view").classList.add("hidden");
    $("#app-view").classList.remove("hidden");
    $("#admin-user-label").textContent = state.user?.email || state.user?.name || "Admin";
    renderCurrentSection();
  }

  function setBadge(id, count) {
    const el = $(id);
    if (!el) return;
    if (count > 0) {
      el.textContent = String(count);
      el.classList.remove("hidden");
    } else {
      el.classList.add("hidden");
    }
  }

  const SECTION_META = {
    overview: ["Resumen General", "Estado en tiempo real de la plataforma Xuve"],
    vehicles: ["Validación de Vehículos", "Aprueba o rechaza placas y fotos de conductores"],
    users: ["Gestión de Usuarios", "Directorio, roles, strikes y suspensiones"],
    services: ["Viajes y Servicios", "Monitoreo de viajes activos e historial"],
    disputes: ["Disputas", "Resolución de conflictos de viajes y pedidos"],
    wallet: ["Finanzas y Billetera", "Recargas Pago Móvil y solicitudes de retiro"],
    stores: ["Comercios", "Tiendas registradas en Xuve Market"],
    kyc: ["Solicitudes KYC", "Verificación de documentos de socios"],
    audit: ["Registro de Auditoría", "Historial inmutable de acciones administrativas"],
  };

  function selectSection(section) {
    state.section = section;
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.section === section);
    });
    const [title, sub] = SECTION_META[section] || ["Panel", ""];
    $("#page-title").textContent = title;
    $("#page-subtitle").textContent = sub;
    renderCurrentSection();
  }

  async function renderCurrentSection() {
    clearBlobUrls();
    const root = $("#content-root");
    root.innerHTML = `<div class="empty-state">Cargando...</div>`;
    try {
      if (state.section === "overview") await renderOverview(root);
      else if (state.section === "vehicles") await renderVehicles(root);
      else if (state.section === "users") await renderUsers(root);
      else if (state.section === "services") await renderServices(root);
      else if (state.section === "disputes") await renderDisputes(root);
      else if (state.section === "wallet") await renderWallet(root);
      else if (state.section === "stores") await renderStores(root);
      else if (state.section === "kyc") await renderKyc(root);
      else if (state.section === "audit") await renderAudit(root);
    } catch (err) {
      root.innerHTML = `<div class="alert-error">${esc(err.message)}</div>`;
    }
  }

  // ── 1. OVERVIEW ──────────────────────────────────────────────────────────
  async function renderOverview(root) {
    const { kpis } = await apiFetch("/api/admin/overview");
    setBadge("#badge-pending-vehicles", kpis.pending_vehicles);
    setBadge("#badge-open-disputes", kpis.open_disputes);
    setBadge("#badge-pending-wallet", kpis.pending_recharges + kpis.pending_withdrawals);

    root.innerHTML = `
      <div class="kpi-grid">
        <div class="kpi-card highlight">
          <div class="kpi-label">Vehículos pendientes</div>
          <div class="kpi-value">${kpis.pending_vehicles}</div>
          <div class="kpi-sub">${kpis.approved_vehicles} aprobados / ${kpis.total_vehicles} totales</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Conductores en línea</div>
          <div class="kpi-value">${kpis.online_drivers}</div>
          <div class="kpi-sub">Disponibles ahora</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Usuarios totales</div>
          <div class="kpi-value">${kpis.total_users}</div>
          <div class="kpi-sub">${kpis.banned_users} suspendidos</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Viajes activos</div>
          <div class="kpi-value">${kpis.active_services}</div>
          <div class="kpi-sub">${kpis.completed_services} finalizados</div>
        </div>
        <div class="kpi-card ${kpis.open_disputes > 0 ? "highlight" : ""}">
          <div class="kpi-label">Disputas abiertas</div>
          <div class="kpi-value">${kpis.open_disputes}</div>
          <div class="kpi-sub">${kpis.open_service_disputes} viajes · ${kpis.open_order_disputes} pedidos</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Finanzas pendientes</div>
          <div class="kpi-value">${kpis.pending_recharges + kpis.pending_withdrawals}</div>
          <div class="kpi-sub">${kpis.pending_recharges} recargas · ${kpis.pending_withdrawals} retiros</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Comercios</div>
          <div class="kpi-value">${kpis.total_stores}</div>
          <div class="kpi-sub">Registrados en Market</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">KYC pendientes</div>
          <div class="kpi-value">${kpis.pending_kyc}</div>
          <div class="kpi-sub">Solicitudes por revisar</div>
        </div>
      </div>

      <div class="toolbar">
        <div class="row-actions">
          <button class="btn btn-primary" data-jump="vehicles">Revisar vehículos pendientes (${kpis.pending_vehicles})</button>
          <button class="btn btn-secondary" data-jump="wallet">Revisar finanzas</button>
          <button class="btn btn-secondary" data-jump="disputes">Ver disputas</button>
          <button class="btn btn-secondary" data-jump="users">Gestionar usuarios</button>
        </div>
      </div>
    `;

    root.querySelectorAll("[data-jump]").forEach((btn) => {
      btn.addEventListener("click", () => selectSection(btn.dataset.jump));
    });
  }

  // ── 2. VEHICLES VERIFICATION ─────────────────────────────────────────────
  async function renderVehicles(root) {
    const qs = new URLSearchParams({
      status: state.vehicleFilter,
      q: state.vehicleSearch,
    });
    const { vehicles } = await apiFetch(`/api/admin/vehicles?${qs.toString()}`);

    const statusBadge = (s) => {
      if (s === "approved") return `<span class="badge badge-approved">Aprobado</span>`;
      if (s === "rejected") return `<span class="badge badge-rejected">Rechazado</span>`;
      if (s === "pending") return `<span class="badge badge-pending">Pendiente</span>`;
      return `<span class="badge badge-muted">Sin enviar</span>`;
    };

    root.innerHTML = `
      <div class="toolbar">
        <div class="tabs">
          ${[
            ["pending", "Pendientes"],
            ["approved", "Aprobados"],
            ["rejected", "Rechazados"],
            ["unsubmitted", "Sin enviar"],
            ["all", "Todos"],
          ]
            .map(
              ([val, lbl]) =>
                `<button class="tab-btn ${state.vehicleFilter === val ? "active" : ""}" data-vfilter="${val}">${lbl}</button>`
            )
            .join("")}
        </div>
        <input id="vehicle-search" class="search-input" placeholder="Buscar placa, nombre o correo..." value="${esc(state.vehicleSearch)}" />
      </div>

      ${
        vehicles.length === 0
          ? `<div class="empty-state">No hay vehículos en esta categoría.</div>`
          : `<div class="vehicle-grid">
              ${vehicles
                .map(
                  (v, idx) => `
                <article class="vehicle-card">
                  <div class="vehicle-photo-box" data-photo-idx="${idx}">
                    <img id="vimg-${idx}" class="hidden" alt="Foto del vehículo" />
                    <span id="vfallback-${idx}">${v.vehicle_photo_url ? "Cargando foto..." : "Sin foto cargada"}</span>
                    ${v.plate_number ? `<span class="plate-badge">${esc(v.plate_number)}</span>` : ""}
                  </div>
                  <div class="vehicle-body">
                    <div class="vehicle-top">
                      <div>
                        <strong>${esc(v.driver_name || "Sin nombre")}</strong>
                        <div class="muted">${esc(v.driver_email)}</div>
                        ${v.driver_phone ? `<div class="muted">${esc(v.driver_phone)}</div>` : ""}
                      </div>
                      ${statusBadge(v.verification_status)}
                    </div>
                    <div class="muted">
                      Tipo: <strong>${esc(v.vehicle_type || "—")}</strong>
                      ${v.vehicle_brand ? ` · ${esc(v.vehicle_brand)} ${esc(v.vehicle_model || "")}` : ""}
                    </div>
                    ${
                      v.verification_rejection_reason
                        ? `<div class="alert-error">Motivo rechazo: ${esc(v.verification_rejection_reason)}</div>`
                        : ""
                    }
                    <div class="muted">Actualizado: ${fmtDate(v.updated_at)}</div>
                    <div class="vehicle-actions">
                      ${
                        v.verification_status !== "approved"
                          ? `<button class="btn btn-success btn-sm" data-approve-vehicle="${esc(v.user_id)}">Aprobar</button>`
                          : ""
                      }
                      ${
                        v.verification_status !== "rejected"
                          ? `<button class="btn btn-danger-outline btn-sm" data-reject-vehicle="${esc(v.user_id)}" data-plate="${esc(v.plate_number || "")}">Rechazar</button>`
                          : ""
                      }
                    </div>
                  </div>
                </article>`
                )
                .join("")}
            </div>`
      }
    `;

    // Bind filter tabs & search
    root.querySelectorAll("[data-vfilter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.vehicleFilter = btn.dataset.vfilter;
        renderVehicles(root);
      });
    });

    const searchInput = $("#vehicle-search");
    let timer = null;
    searchInput?.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        state.vehicleSearch = searchInput.value;
        renderVehicles(root);
      }, 300);
    });

    // Load authenticated images + lightbox
    vehicles.forEach((v, idx) => {
      const imgEl = $(`#vimg-${idx}`);
      const fbEl = $(`#vfallback-${idx}`);
      if (v.vehicle_photo_url && imgEl) {
        loadProtectedImage(v.vehicle_photo_url, imgEl, fbEl);
        imgEl.parentElement.addEventListener("click", () => {
          if (!imgEl.src || imgEl.classList.contains("hidden")) return;
          openModal({
            title: `Vehículo · Placa ${v.plate_number || "S/P"} (${v.driver_name})`,
            bodyHtml: `<img class="lightbox-img" src="${imgEl.src}" alt="Vehículo" />`,
            footerHtml: `<button class="btn btn-secondary btn-sm" id="modal-ok-btn">Cerrar</button>`,
          });
          $("#modal-ok-btn")?.addEventListener("click", closeModal);
        });
      }
    });

    // Approve button
    root.querySelectorAll("[data-approve-vehicle]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await apiFetch(`/api/admin/vehicles/${btn.dataset.approveVehicle}/approve`, {
            method: "POST",
          });
          showToast("Vehículo aprobado correctamente", "success");
          await renderVehicles(root);
        } catch (err) {
          showToast(err.message, "error");
          btn.disabled = false;
        }
      });
    });

    // Reject button -> opens clean modal
    root.querySelectorAll("[data-reject-vehicle]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const uid = btn.dataset.rejectVehicle;
        const plate = btn.dataset.plate;
        openModal({
          title: `Rechazar vehículo ${plate ? `(${plate})` : ""}`,
          bodyHtml: `
            <label class="field">
              <span>Motivo del rechazo (lo verá el conductor en la app)</span>
              <textarea id="reject-reason-input" rows="3" placeholder="Ej: La placa no es legible en la foto, por favor sube una imagen más clara."></textarea>
            </label>
          `,
          footerHtml: `
            <button class="btn btn-secondary btn-sm" id="modal-cancel-btn">Cancelar</button>
            <button class="btn btn-danger btn-sm" id="modal-confirm-reject">Confirmar rechazo</button>
          `,
        });
        $("#modal-cancel-btn")?.addEventListener("click", closeModal);
        $("#modal-confirm-reject")?.addEventListener("click", async () => {
          const reason = ($("#reject-reason-input")?.value || "").trim();
          try {
            await apiFetch(`/api/admin/vehicles/${uid}/reject`, {
              method: "POST",
              body: JSON.stringify({ reason }),
            });
            closeModal();
            showToast("Vehículo rechazado", "info");
            await renderVehicles(root);
          } catch (err) {
            showToast(err.message, "error");
          }
        });
      });
    });
  }

  // ── 3. USERS ─────────────────────────────────────────────────────────────
  async function renderUsers(root) {
    const qs = new URLSearchParams({ q: state.userSearch });
    const { users } = await apiFetch(`/api/admin/users?${qs.toString()}`);

    const roleOpts = ["cliente", "conductor", "repartidor", "comercio", "medico", "rent_owner", "admin", "admin_ops"];

    root.innerHTML = `
      <div class="toolbar">
        <input id="user-search" class="search-input" placeholder="Buscar usuario por nombre, correo o teléfono..." value="${esc(state.userSearch)}" />
        <span class="muted">${users.length} usuarios</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Usuario</th>
              <th>Rol activo</th>
              <th>Vehículo</th>
              <th>Balance</th>
              <th>Estado</th>
              <th>Acciones</th>
            </tr>
          </thead>
          <tbody>
            ${users
              .map(
                (u) => `
              <tr>
                <td>
                  <strong>${esc(u.name || "—")}</strong>
                  <div class="muted">${esc(u.email)}</div>
                  ${u.phone ? `<div class="muted">${esc(u.phone)}</div>` : ""}
                </td>
                <td>
                  <select class="search-input" data-role-user="${esc(u.user_id)}">
                    ${roleOpts
                      .map((r) => `<option value="${r}" ${u.active_role === r ? "selected" : ""}>${r}</option>`)
                      .join("")}
                  </select>
                </td>
                <td>
                  ${
                    u.vehicle
                      ? `<span class="mono">${esc(u.vehicle.plate_number || "S/P")}</span>
                         <div><span class="badge badge-${u.vehicle.is_verified ? "approved" : u.vehicle.verification_status === "rejected" ? "rejected" : "pending"}">${esc(u.vehicle.verification_status)}</span></div>`
                      : `<span class="muted">—</span>`
                  }
                </td>
                <td>$${Number(u.wallet_balance || 0).toFixed(2)}</td>
                <td>
                  ${
                    u.is_banned
                      ? `<span class="badge badge-danger">Suspendido</span>`
                      : `<span class="badge badge-success">Activo</span>`
                  }
                  <div class="muted">Strikes: ${u.strikes}</div>
                </td>
                <td>
                  <div class="row-actions">
                    ${
                      u.is_banned
                        ? `<button class="btn btn-success btn-sm" data-unban="${esc(u.user_id)}">Reactivar</button>`
                        : `<button class="btn btn-danger-outline btn-sm" data-ban="${esc(u.user_id)}">Suspender</button>`
                    }
                  </div>
                </td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
    `;

    const inp = $("#user-search");
    let t = null;
    inp?.addEventListener("input", () => {
      clearTimeout(t);
      t = setTimeout(() => {
        state.userSearch = inp.value;
        renderUsers(root);
      }, 300);
    });

    root.querySelectorAll("[data-role-user]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        try {
          await apiFetch(`/api/admin/users/${sel.dataset.roleUser}/role`, {
            method: "POST",
            body: JSON.stringify({ role: sel.value }),
          });
          showToast(`Rol actualizado a ${sel.value}`, "success");
        } catch (err) {
          showToast(err.message, "error");
          renderUsers(root);
        }
      });
    });

    root.querySelectorAll("[data-ban]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/admin/users/${btn.dataset.ban}/ban`, {
            method: "POST",
            body: JSON.stringify({ reason: "Suspendido desde panel admin" }),
          });
          showToast("Usuario suspendido", "info");
          renderUsers(root);
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });

    root.querySelectorAll("[data-unban]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/admin/users/${btn.dataset.unban}/unban`, { method: "POST" });
          showToast("Usuario reactivado", "success");
          renderUsers(root);
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  }

  // ── 4. SERVICES ──────────────────────────────────────────────────────────
  async function renderServices(root) {
    const { services } = await apiFetch(`/api/admin/services?status=${encodeURIComponent(state.serviceFilter)}`);
    const filters = ["all", "solicitado", "asignado", "en_curso", "pending_release", "finalizado", "cancelado"];

    root.innerHTML = `
      <div class="toolbar">
        <div class="tabs">
          ${filters
            .map(
              (f) =>
                `<button class="tab-btn ${state.serviceFilter === f ? "active" : ""}" data-sfilter="${f}">${f === "all" ? "Todos" : f}</button>`
            )
            .join("")}
        </div>
        <span class="muted">${services.length} viajes</span>
      </div>
      ${
        services.length === 0
          ? `<div class="empty-state">No hay servicios con este filtro.</div>`
          : `<div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>ID / Fecha</th>
                    <th>Cliente / Conductor</th>
                    <th>Ruta</th>
                    <th>Tarifa</th>
                    <th>Estado</th>
                    <th>Acciones</th>
                  </tr>
                </thead>
                <tbody>
                  ${services
                    .map(
                      (s) => `
                    <tr>
                      <td>
                        <div class="mono">${esc(s.service_id.slice(0, 8))}</div>
                        <div class="muted">${fmtDate(s.created_at)}</div>
                      </td>
                      <td>
                        <div><strong>C:</strong> ${esc(s.client?.name || "—")}</div>
                        <div class="muted"><strong>D:</strong> ${esc(s.assigned_driver?.name || "Sin asignar")}</div>
                      </td>
                      <td>
                        <div>${esc(s.pickup_address)}</div>
                        <div class="muted">→ ${esc(s.dropoff_address)}</div>
                      </td>
                      <td>$${Number(s.fare_final ?? s.fare_estimate ?? 0).toFixed(2)}</td>
                      <td><span class="badge badge-info">${esc(s.status)}</span></td>
                      <td>
                        ${
                          !["finalizado", "cancelado"].includes(s.status)
                            ? `<button class="btn btn-secondary btn-sm" data-force-complete="${esc(s.service_id)}">Forzar cierre (2FA)</button>`
                            : `<span class="muted">—</span>`
                        }
                      </td>
                    </tr>`
                    )
                    .join("")}
                </tbody>
              </table>
            </div>`
      }
    `;

    root.querySelectorAll("[data-sfilter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.serviceFilter = btn.dataset.sfilter;
        renderServices(root);
      });
    });

    root.querySelectorAll("[data-force-complete]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/services/${btn.dataset.forceComplete}/complete`, { method: "POST" });
          showToast("Servicio cerrado por admin", "success");
          renderServices(root);
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  }

  // ── 5. DISPUTES ──────────────────────────────────────────────────────────
  async function renderDisputes(root) {
    const { disputes } = await apiFetch(`/api/admin/disputes?status=${encodeURIComponent(state.disputeFilter)}`);
    root.innerHTML = `
      <div class="toolbar">
        <div class="tabs">
          ${["all", "abierta", "en_revision", "resuelta", "cerrada"]
            .map(
              (f) =>
                `<button class="tab-btn ${state.disputeFilter === f ? "active" : ""}" data-dfilter="${f}">${f === "all" ? "Todas" : f}</button>`
            )
            .join("")}
        </div>
      </div>
      ${
        disputes.length === 0
          ? `<div class="empty-state">No hay disputas registradas.</div>`
          : `<div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Tipo</th>
                    <th>Motivo</th>
                    <th>Estado</th>
                    <th>Fecha</th>
                  </tr>
                </thead>
                <tbody>
                  ${disputes
                    .map(
                      (d) => `
                    <tr>
                      <td>
                        <span class="badge badge-pending">${esc(d.kind)}</span>
                        <div class="mono muted">${esc(d.target_id.slice(0, 8))}</div>
                      </td>
                      <td>
                        <div>${esc(d.reason)}</div>
                        ${d.resolution ? `<div class="muted">Resolución: ${esc(d.resolution)}</div>` : ""}
                      </td>
                      <td><span class="badge badge-info">${esc(d.status)}</span></td>
                      <td>${fmtDate(d.created_at)}</td>
                    </tr>`
                    )
                    .join("")}
                </tbody>
              </table>
            </div>`
      }
    `;
    root.querySelectorAll("[data-dfilter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.disputeFilter = btn.dataset.dfilter;
        renderDisputes(root);
      });
    });
  }

  // ── 6. WALLET (RECHARGES & WITHDRAWALS) ──────────────────────────────────
  async function renderWallet(root) {
    const { recharges, withdrawals } = await apiFetch(
      `/api/admin/wallet/requests?status=${encodeURIComponent(state.walletFilter)}`
    );

    root.innerHTML = `
      <div class="toolbar">
        <div class="tabs">
          ${["pendiente", "aprobado", "rechazado", "all"]
            .map(
              (f) =>
                `<button class="tab-btn ${state.walletFilter === f ? "active" : ""}" data-wfilter="${f}">${f === "all" ? "Todos" : f}</button>`
            )
            .join("")}
        </div>
        <span class="muted">Las aprobaciones financieras requieren código 2FA arriba</span>
      </div>

      <h3>Recargas (${recharges.length})</h3>
      ${
        recharges.length === 0
          ? `<div class="empty-state">Sin recargas en este estado.</div>`
          : `<div class="table-wrap">
              <table>
                <thead>
                  <tr><th>Usuario</th><th>Monto</th><th>Referencia / Banco</th><th>Estado</th><th>Acciones</th></tr>
                </thead>
                <tbody>
                  ${recharges
                    .map(
                      (r) => `
                    <tr>
                      <td><strong>${esc(r.user_name)}</strong><div class="muted">${esc(r.user_email)}</div></td>
                      <td>$${r.amount_usd.toFixed(2)}<div class="muted">${r.amount_bs.toFixed(2)} Bs</div></td>
                      <td><span class="mono">${esc(r.payment_reference || "—")}</span><div class="muted">${esc(r.bank_name || "")} ${esc(r.phone || "")}</div></td>
                      <td><span class="badge badge-${r.status === "aprobado" ? "approved" : r.status === "rechazado" ? "rejected" : "pending"}">${esc(r.status)}</span></td>
                      <td>
                        ${
                          r.status === "pendiente"
                            ? `<div class="row-actions">
                                 <button class="btn btn-success btn-sm" data-approve-recharge="${esc(r.recharge_id)}">Aprobar</button>
                                 <button class="btn btn-danger-outline btn-sm" data-reject-recharge="${esc(r.recharge_id)}">Rechazar</button>
                               </div>`
                            : `<span class="muted">—</span>`
                        }
                      </td>
                    </tr>`
                    )
                    .join("")}
                </tbody>
              </table>
            </div>`
      }

      <h3>Retiros (${withdrawals.length})</h3>
      ${
        withdrawals.length === 0
          ? `<div class="empty-state">Sin retiros en este estado.</div>`
          : `<div class="table-wrap">
              <table>
                <thead>
                  <tr><th>Usuario</th><th>Monto</th><th>Destino Pago Móvil</th><th>Estado</th><th>Acciones</th></tr>
                </thead>
                <tbody>
                  ${withdrawals
                    .map(
                      (w) => `
                    <tr>
                      <td><strong>${esc(w.user_name)}</strong><div class="muted">${esc(w.user_email)}</div></td>
                      <td>$${w.amount_usd.toFixed(2)}</td>
                      <td>${esc(w.bank_name || "—")}<div class="muted">${esc(w.phone || "")} · ${esc(w.document_id || "")}</div></td>
                      <td><span class="badge badge-${w.status === "aprobado" ? "approved" : w.status === "rechazado" ? "rejected" : "pending"}">${esc(w.status)}</span></td>
                      <td>
                        ${
                          w.status === "pendiente"
                            ? `<div class="row-actions">
                                 <button class="btn btn-success btn-sm" data-approve-withdrawal="${esc(w.withdrawal_id)}">Aprobar</button>
                                 <button class="btn btn-danger-outline btn-sm" data-reject-withdrawal="${esc(w.withdrawal_id)}">Rechazar</button>
                               </div>`
                            : `<span class="muted">—</span>`
                        }
                      </td>
                    </tr>`
                    )
                    .join("")}
                </tbody>
              </table>
            </div>`
      }
    `;

    root.querySelectorAll("[data-wfilter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.walletFilter = btn.dataset.wfilter;
        renderWallet(root);
      });
    });

    root.querySelectorAll("[data-approve-recharge]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/wallet/admin/recharges/${btn.dataset.approveRecharge}/approve`, {
            method: "POST",
            body: JSON.stringify({}),
          });
          showToast("Recarga aprobada", "success");
          renderWallet(root);
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });

    root.querySelectorAll("[data-reject-recharge]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/wallet/admin/recharges/${btn.dataset.rejectRecharge}/reject`, {
            method: "POST",
            body: JSON.stringify({ reason: "Referencia no verificada" }),
          });
          showToast("Recarga rechazada", "info");
          renderWallet(root);
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });

    root.querySelectorAll("[data-approve-withdrawal]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/wallet/admin/withdrawals/${btn.dataset.approveWithdrawal}/approve`, {
            method: "POST",
            body: JSON.stringify({}),
          });
          showToast("Retiro aprobado", "success");
          renderWallet(root);
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });

    root.querySelectorAll("[data-reject-withdrawal]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/wallet/admin/withdrawals/${btn.dataset.rejectWithdrawal}/reject`, {
            method: "POST",
            body: JSON.stringify({ reason: "Rechazado por administración" }),
          });
          showToast("Retiro rechazado", "info");
          renderWallet(root);
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  }

  // ── 7. STORES ────────────────────────────────────────────────────────────
  async function renderStores(root) {
    const { stores } = await apiFetch("/api/admin/stores");
    root.innerHTML =
      stores.length === 0
        ? `<div class="empty-state">No hay comercios registrados.</div>`
        : `<div class="table-wrap">
            <table>
              <thead><tr><th>Comercio</th><th>Propietario</th><th>Categoría</th><th>Estado</th><th>Acciones</th></tr></thead>
              <tbody>
                ${stores
                  .map(
                    (s) => `
                  <tr>
                    <td><strong>${esc(s.name)}</strong><div class="muted">${esc(s.address || "")}</div></td>
                    <td>${esc(s.owner_name)}<div class="muted">${esc(s.owner_email)}</div></td>
                    <td>${esc(s.category || "—")}</td>
                    <td><span class="badge badge-${s.is_active ? "approved" : "rejected"}">${s.is_active ? "Activo" : "Inactivo"}</span></td>
                    <td><button class="btn btn-secondary btn-sm" data-toggle-store="${esc(s.store_id)}">${s.is_active ? "Desactivar" : "Activar"}</button></td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>`;

    root.querySelectorAll("[data-toggle-store]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiFetch(`/api/admin/stores/${btn.dataset.toggleStore}/toggle`, { method: "PATCH" });
          showToast("Estado de comercio actualizado", "success");
          renderStores(root);
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  }

  // ── 8. KYC ───────────────────────────────────────────────────────────────
  async function renderKyc(root) {
    const { kyc_requests } = await apiFetch(`/api/admin/kyc?status=${encodeURIComponent(state.kycFilter)}`);
    root.innerHTML =
      kyc_requests.length === 0
        ? `<div class="empty-state">No hay solicitudes KYC.</div>`
        : `<div class="table-wrap">
            <table>
              <thead><tr><th>Usuario</th><th>Documentos</th><th>Estado</th><th>Fecha</th></tr></thead>
              <tbody>
                ${kyc_requests
                  .map(
                    (k) => `
                  <tr>
                    <td><strong>${esc(k.user_name)}</strong><div class="muted">${esc(k.user_email)}</div></td>
                    <td>${k.documents.length} documento(s)</td>
                    <td><span class="badge badge-info">${esc(k.status)}</span></td>
                    <td>${fmtDate(k.submitted_at)}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>`;
  }

  // ── 9. AUDIT LOGS ────────────────────────────────────────────────────────
  async function renderAudit(root) {
    const { logs } = await apiFetch("/api/admin/audit-logs?limit=80");
    root.innerHTML =
      logs.length === 0
        ? `<div class="empty-state">Sin eventos de auditoría aún.</div>`
        : `<div class="table-wrap">
            <table>
              <thead><tr><th>Fecha</th><th>Acción</th><th>Entidad</th><th>Detalles</th></tr></thead>
              <tbody>
                ${logs
                  .map(
                    (l) => `
                  <tr>
                    <td>${fmtDate(l.created_at)}</td>
                    <td><span class="mono">${esc(l.action)}</span></td>
                    <td>${esc(l.target_entity || "—")} <span class="mono muted">${esc((l.target_id || "").slice(0, 8))}</span></td>
                    <td class="mono muted">${esc(JSON.stringify(l.details || {}))}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>`;
  }

  // ── AUTH & GLOBAL EVENTS ─────────────────────────────────────────────────
  $("#login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("#login-error");
    errEl.classList.add("hidden");
    const btn = $("#login-btn");
    btn.disabled = true;
    btn.textContent = "Verificando...";
    try {
      const email = $("#login-email").value.trim().toLowerCase();
      const password = $("#login-password").value;
      const data = await apiFetch("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      const role = data.user?.role || "";
      if (!["admin", "admin_ops", "admin_kyc"].includes(role)) {
        throw new Error("Esta cuenta no tiene permisos de administrador.");
      }
      state.token = data.token;
      state.user = data.user;
      sessionStorage.setItem(TOKEN_KEY, state.token);
      sessionStorage.setItem(USER_KEY, JSON.stringify(state.user));
      showApp();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Iniciar sesión";
    }
  });

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => selectSection(btn.dataset.section));
  });

  $("#btn-refresh").addEventListener("click", () => renderCurrentSection());
  $("#btn-logout").addEventListener("click", () => logout(true));
  $("#modal-close").addEventListener("click", closeModal);
  $("#modal-backdrop").addEventListener("click", (e) => {
    if (e.target === $("#modal-backdrop")) closeModal();
  });

  $("#btn-setup-mfa").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/auth/mfa/setup", { method: "POST" });
      openModal({
        title: "Configurar 2FA (Google Authenticator / Authy)",
        bodyHtml: `
          <div class="stack-md">
            <p class="muted">Agrega esta clave secreta en tu app autenticadora y luego introduce el código de 6 dígitos en el campo <strong>2FA OTP</strong> de la barra superior.</p>
            <div class="field">
              <span>Clave secreta (Base32)</span>
              <input type="text" readonly value="${esc(res.mfa_secret || "")}" />
            </div>
            <div class="field">
              <span>URI otpauth</span>
              <textarea readonly rows="2">${esc(res.otp_uri || "")}</textarea>
            </div>
          </div>
        `,
        footerHtml: `<button class="btn btn-primary btn-sm" id="modal-mfa-ok">Entendido</button>`,
      });
      $("#modal-mfa-ok")?.addEventListener("click", closeModal);
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  // Boot
  if (state.token && state.user) {
    showApp();
  }
})();
