/* Ranking de clusters del Círculo: ordenar por columna y filtrar sin recargar. El filtro y el orden se recuerdan
   mientras la página se actualiza sola (sessionStorage). */
(function () {
  "use strict";
  var tabla = document.querySelector("[data-rk-tabla]"), caja = document.querySelector("[data-rk-filtros]");
  if (!tabla || !caja) return;
  var cuerpo = tabla.tBodies[0], vacio = cuerpo.querySelector("[data-rk-vacio]");
  var filas = Array.prototype.filter.call(cuerpo.rows, function (r) { return !r.hasAttribute("data-rk-vacio"); });
  var ctrl = {}, orden = { k: "pos", dir: 1 }, CLAVE = "circulo-rk:" + location.pathname;
  caja.querySelectorAll("[data-rk]").forEach(function (el) { ctrl[el.dataset.rk] = el; });
  var TEXTO = { titulo: 1, cuadrante: 1 };

  function filtrar() {
    var q = (ctrl.q.value || "").trim().toLowerCase(), n = 0;
    filas.forEach(function (r) {
      var d = r.dataset, ok = (!q || d.texto.indexOf(q) >= 0) &&
        (!ctrl.cuadrante.value || d.cuadrante === ctrl.cuadrante.value) &&
        (!ctrl.mci.value || d.mci === ctrl.mci.value) &&
        (!ctrl.fuente.value || +d[ctrl.fuente.value] > 0) &&
        (+d.tipos >= +ctrl.tipos.value) && (+d.clientes >= +ctrl.clientes.value);
      r.hidden = !ok; if (ok) n++;
    });
    vacio.hidden = n > 0;
    caja.querySelector("[data-rk-cuenta]").textContent = n + " de " + filas.length + " clusters";
    guardar();
  }
  function ordenar(k, dir) {
    orden = { k: k, dir: dir };
    filas.sort(function (a, b) {
      var x = a.dataset[k], y = b.dataset[k], r;
      r = TEXTO[k] ? x.localeCompare(y, "es") : (+x) - (+y);
      return (r || (+a.dataset.pos) - (+b.dataset.pos)) * (TEXTO[k] || k === "pos" ? dir : -dir);
    });
    filas.forEach(function (r) { cuerpo.insertBefore(r, vacio); });
    tabla.querySelectorAll("th[data-ord]").forEach(function (th) {
      var ef = (TEXTO[k] || k === "pos") ? dir : -dir;  // números: el primer clic muestra de mayor a menor
      th.setAttribute("aria-sort", th.dataset.ord === k ? (ef === 1 ? "ascending" : "descending") : "none");
    });
    guardar();
  }
  function guardar() {
    try { sessionStorage.setItem(CLAVE, JSON.stringify({ o: orden, f: Object.keys(ctrl).reduce(function (a, k) { a[k] = ctrl[k].value; return a; }, {}) })); } catch (e) { /* sin almacenamiento */ }
  }
  tabla.querySelectorAll("th[data-ord]").forEach(function (th) {
    th.tabIndex = 0; th.title = (th.title ? th.title + " · " : "") + "Clic para ordenar";
    function clic() { ordenar(th.dataset.ord, orden.k === th.dataset.ord ? -orden.dir : 1); }
    th.addEventListener("click", clic);
    th.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); clic(); } });
  });
  Object.keys(ctrl).forEach(function (k) { ctrl[k].addEventListener(k === "q" ? "input" : "change", filtrar); });
  caja.querySelector("[data-rk-limpiar]").addEventListener("click", function () {
    ctrl.q.value = ""; ["cuadrante", "mci", "fuente"].forEach(function (k) { ctrl[k].value = ""; });
    ctrl.tipos.value = "0"; ctrl.clientes.value = "0"; ordenar("pos", 1); filtrar();
  });
  try {
    var g = JSON.parse(sessionStorage.getItem(CLAVE) || "null");
    if (g) { Object.keys(g.f || {}).forEach(function (k) { if (ctrl[k]) ctrl[k].value = g.f[k]; }); if (g.o) ordenar(g.o.k, g.o.dir); }
  } catch (e) { /* sin almacenamiento */ }
  filtrar();
})();
