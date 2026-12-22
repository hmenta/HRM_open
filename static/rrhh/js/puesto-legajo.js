/* Editar legajo: al elegir otro puesto se vacía «Ocupa el puesto desde», para que no quede la fecha del anterior. Si se vuelve al
   puesto que estaba, vuelve su fecha. Reconoce: select[data-puesto-desde="id del campo de fecha"]. */
(function () {
  'use strict';
  document.querySelectorAll('select[data-puesto-desde]').forEach(function (select) {
    var fecha = document.getElementById(select.getAttribute('data-puesto-desde'));
    if (!fecha) { return; }
    // Lo guardado (campo oculto de Django), no lo que se ve: el formulario pudo volver con errores.
    var guardado = document.getElementById('initial-' + select.id);
    var guardada = document.getElementById('initial-' + fecha.id);
    var puesto = guardado ? guardado.value : select.value, desde = guardada ? guardada.value : fecha.value;
    var era = select.value;
    select.addEventListener('change', function () {
      if (select.value === puesto) { fecha.value = desde; } else if (era === puesto) { fecha.value = ''; }
      if (!select.value) { fecha.value = ''; }
      era = select.value;
    });
  });
})();
