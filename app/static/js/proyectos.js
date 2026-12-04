/* Proyectos: arrastrar en el Kanban de proyectos (avanza solo a la etapa siguiente y el SERVIDOR valida el checklist;
   si falta algo, se muestra exactamente qué) y en el Kanban de tareas (cambia el estado de la tarea). */
(function () {
  "use strict";
  var aviso = document.getElementById("pj-aviso");
  function mostrar(html, tipo) {
    if (!aviso) { alertar(html); return; }
    aviso.innerHTML = html; aviso.className = "pj-aviso " + (tipo || "r"); aviso.hidden = false;
    clearTimeout(aviso._t); aviso._t = setTimeout(function () { aviso.hidden = true; }, 12000);
  }
  function alertar(t) { console.log(t); }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }

  function tablero(id, opciones) {
    var kan = document.getElementById(id);
    if (!kan) return;
    var arrastrada = null;
    kan.addEventListener("dragstart", function (e) {
      var c = e.target.closest("[draggable=true]"); if (!c) return;
      arrastrada = c; e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", c.dataset.id);
    });
    kan.querySelectorAll(".kcolum").forEach(function (col) {
      col.addEventListener("dragover", function (e) { if (arrastrada && opciones.puede(arrastrada, col)) { e.preventDefault(); col.classList.add("drop-on"); } });
      col.addEventListener("dragleave", function () { col.classList.remove("drop-on"); });
      col.addEventListener("drop", function (e) {
        e.preventDefault(); col.classList.remove("drop-on");
        var c = arrastrada; arrastrada = null;
        if (!c || !opciones.puede(c, col)) return;
        opciones.soltar(c, col);
      });
    });
  }
  function post(url, datos) {
    var fd = new FormData(); Object.keys(datos || {}).forEach(function (k) { fd.append(k, datos[k]); });
    return fetch(url, { method: "POST", body: fd, headers: { Accept: "application/json" } }).then(function (r) { return r.json(); });
  }

  // Kanban de proyectos: solo a la etapa siguiente; regresar es desde el detalle, con motivo
  var ORDEN = ["backlog", "planeacion", "desarrollo", "qa", "vobo", "implementacion", "cerrado"];
  tablero("pj-kan", {
    puede: function (c, col) { return ORDEN.indexOf(col.dataset.etapa) === ORDEN.indexOf(c.dataset.etapa) + 1; },
    soltar: function (c, col) {
      c.style.opacity = ".5";
      post("/proyectos/" + c.dataset.id + "/avanzar").then(function (d) {
        if (d.ok) { location.reload(); return; }
        c.style.opacity = "";
        var li = (d.faltan && d.faltan.length ? d.faltan : [d.mensaje]).map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("");
        mostrar("<b>No se movió PR-" + c.dataset.id + ". Falta:</b><ul>" + li + '</ul><a href="/proyectos/' + c.dataset.id + '#etapa">Completar en el proyecto →</a>');
      }).catch(function () { c.style.opacity = ""; mostrar("No se pudo validar. Intenta de nuevo."); });
    }
  });
  // Kanban de tareas (en el detalle y en Tareas y soporte): solo tarjetas de tarea
  ["pj-tareas", "tt-kan"].forEach(function (id) {
    tablero(id, {
      puede: function (c, col) { return c.dataset.tipo === "tarea" && col.dataset.estado && col.dataset.estado !== c.dataset.estado && (!col.dataset.carril || col.dataset.carril === "tarea"); },
      soltar: function (c, col) {
        post("/proyectos-tarea/" + c.dataset.id + "/mover", { estado: col.dataset.estado }).then(function (d) {
          if (d.ok) { c.dataset.estado = col.dataset.estado; col.appendChild(c); } else { mostrar(esc(d.mensaje || "No se pudo mover.")); }
        });
      }
    });
  });
})();
