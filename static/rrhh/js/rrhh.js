/* Recursos Humanos: pequeños ayudantes de pantalla (sin librerías). */
// Se carga en todas las pantallas (base.html). Reconoce estos atributos: form[data-once], data-confirm, [data-drop], select[data-mapa] con su celda [data-ejemplo], y el JSON #muestras.
(function () {
  'use strict';

  // Formularios con data-once: evitan el doble envío (doble clic) deshabilitando el botón al enviar.
  document.querySelectorAll('form[data-once]').forEach(function (form) {
    form.addEventListener('submit', function (e) {
      if (e.defaultPrevented) return;
      // Si el formulario tiene data-confirm, pide confirmación antes de enviar.
      var texto = form.getAttribute('data-confirm');
      if (texto && !window.confirm(texto)) { e.preventDefault(); return; }
      form.querySelectorAll('button[type=submit]').forEach(function (b) {
        // El setTimeout deja que el envío salga antes de deshabilitar el botón: si se deshabilitara antes, el navegador no mandaría su name y value.
        setTimeout(function () { b.disabled = true; b.setAttribute('aria-busy', 'true'); }, 0);
      });
    });
  });

  // Botones con data-confirm fuera de un form[data-once]
  document.querySelectorAll('button[data-confirm]').forEach(function (b) {
    b.addEventListener('click', function (e) {
      if (!window.confirm(b.getAttribute('data-confirm'))) e.preventDefault();
    });
  });

  // Zona para arrastrar el archivo CSV
  document.querySelectorAll('[data-drop]').forEach(function (zona) {
    var input = zona.querySelector('input[type=file]');
    ['dragenter', 'dragover'].forEach(function (ev) {
      zona.addEventListener(ev, function (e) { e.preventDefault(); zona.classList.add('over'); });
    });
    ['dragleave', 'drop'].forEach(function (ev) {
      zona.addEventListener(ev, function (e) { e.preventDefault(); zona.classList.remove('over'); });
    });
    zona.addEventListener('drop', function (e) {
      if (input && e.dataTransfer && e.dataTransfer.files.length) input.files = e.dataTransfer.files;
    });
  });

  // Asignación de columnas: muestra un ejemplo del dato elegido
  // Ejemplos por columna que emite la vista con json_script (import/columns.html).
  var datos = document.getElementById('muestras');
  if (datos) {
    var muestras = {};
    try { muestras = JSON.parse(datos.textContent); } catch (e) { /* sin ejemplos */ }
    // Muestra hasta dos ejemplos de la columna elegida en la celda [data-ejemplo] de la misma fila.
    var pintar = function (select) {
      var celda = select.closest('tr').querySelector('[data-ejemplo]');
      var valores = muestras[select.value] || [];
      celda.textContent = valores.length ? valores.slice(0, 2).join('  ·  ') : (select.value ? '(vacío en las primeras filas)' : '');
      celda.title = celda.textContent;
    };
    document.querySelectorAll('select[data-mapa]').forEach(function (s) {
      pintar(s);
      s.addEventListener('change', function () { pintar(s); });
    });
  }

  // Tablas anchas, el gráfico de Reportes (.rep-scroll) y el tablero de Reclutamiento (.kanban): si a la derecha queda algo oculto, reciben .desborda (sombra en el borde, ver rrhh.css)
  // para que se note que se puede desplazar. Se recalcula al desplazar, al cambiar el tamaño de la ventana y si la tabla cambia.
  var marcarDesborde = function (w) {
    w.classList.toggle('desborda', w.scrollLeft + w.clientWidth < w.scrollWidth - 2);
  };
  document.querySelectorAll('.table-wrap,.rep-scroll,.kanban').forEach(function (w) {
    marcarDesborde(w);
    w.addEventListener('scroll', function () { marcarDesborde(w); }, { passive: true });
    if (window.ResizeObserver) {
      var obs = new ResizeObserver(function () { marcarDesborde(w); });
      obs.observe(w);
      if (w.firstElementChild) obs.observe(w.firstElementChild);
    }
  });
})();
