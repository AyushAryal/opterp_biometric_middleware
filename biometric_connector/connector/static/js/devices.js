/* Shared device add/edit/delete controller for the #dev-modal partial.
   Depends on app.js (api, toast, esc). Used by Fleet and Settings pages. */
(function () {
  const $ = (id) => document.getElementById(id);
  let drivers = null;
  let editingId = null;

  async function ensureDrivers() {
    if (!drivers) {
      try { const r = await api("/api/drivers"); drivers = r.drivers.map((d) => d.name); }
      catch (_) { drivers = ["zkteco", "mock"]; }
    }
    return drivers;
  }
  function fillDrivers(sel) {
    $("dv-driver").innerHTML = (drivers || []).map((d) => `<option ${d === sel ? "selected" : ""}>${d}</option>`).join("");
  }
  function setForm(d) {
    fillDrivers(d.driver || "zkteco");
    $("dv-id").value = d.id || ""; $("dv-tz").value = d.timezone || "";
    const c = d.connection || {};
    $("dv-ip").value = c.ip || ""; $("dv-port").value = c.port || 4370;
    $("dv-timeout").value = c.timeout || 10; $("dv-retries").value = c.retries || 3;
    $("dv-user").value = c.username || "";
    $("dv-pass").value = ""; $("dv-pass").placeholder = c.password ? "unchanged" : "";
    if ($("dv-clearpass")) $("dv-clearpass").checked = false;
    const f = d.flows || {};
    $("dv-f-att").checked = d.id ? !!f.attendance : true;   // new devices default attendance on
    $("dv-f-prov").checked = !!f.provisioning; $("dv-f-tmpl").checked = !!f.templates;
    $("dv-enabled").checked = d.enabled !== false;
  }

  window.openDevice = async function (id) {
    if (!$("dev-modal")) return;
    await ensureDrivers();
    editingId = id || null;
    $("dev-modal-title").textContent = id ? "Edit device" : "Add device";
    $("dev-modal-warn").textContent = "";
    $("dv-delete").style.display = id ? "" : "none";
    $("dv-id").disabled = !!id;
    if (id) {
      try { const r = await api("/api/devices/" + encodeURIComponent(id) + "/config"); setForm(r.device); }
      catch (e) { toast(e.message, "error"); return; }
    } else {
      setForm({ driver: "zkteco", flows: {}, connection: {} });
    }
    $("dev-modal").classList.add("open");
  };

  window.closeDevice = function () { $("dev-modal").classList.remove("open"); };

  function payload() {
    return {
      id: $("dv-id").value.trim(), driver: $("dv-driver").value,
      enabled: $("dv-enabled").checked, timezone: $("dv-tz").value.trim(),
      connection: { ip: $("dv-ip").value.trim(), port: +$("dv-port").value,
        timeout: +$("dv-timeout").value, retries: +$("dv-retries").value,
        username: $("dv-user").value.trim(), password: $("dv-pass").value },
      flows: { attendance: $("dv-f-att").checked, provisioning: $("dv-f-prov").checked, templates: $("dv-f-tmpl").checked },
      clear_password: $("dv-clearpass") ? $("dv-clearpass").checked : false,
    };
  }

  window.saveDevice = async function (btn) {
    btn.disabled = true;
    try {
      const p = payload();
      if (editingId) await api("/api/devices/" + encodeURIComponent(editingId), { method: "PUT", body: p });
      else await api("/api/devices", { method: "POST", body: p });
      toast("Saved — restart the service to (re)schedule flows", "success");
      setTimeout(() => location.reload(), 900);
    } catch (e) {
      $("dev-modal-warn").innerHTML = `<span style="color:var(--danger)">${esc(e.message)}</span>`;
      btn.disabled = false;
    }
  };

  window.deleteDevice = async function () {
    if (!editingId || !confirm("Remove device " + editingId + "? Attendance history is kept.")) return;
    try {
      await api("/api/devices/" + encodeURIComponent(editingId), { method: "DELETE" });
      toast("Device removed", "info"); setTimeout(() => location.reload(), 700);
    } catch (e) { toast(e.message, "error"); }
  };
})();
