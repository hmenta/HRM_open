/* Recursos Humanos: pequeños ayudantes de pantalla (sin librerías). */
(function () {
  'use strict';

  // Formularios con data-once: evitan el doble envío (doble clic) deshabilitando el botón al enviar.
  document.querySelectorAll('form[data-once]').forEach(function (form) {
    form.addEventListener('submit', function (e) {
      if (e.defaultPrevented) return;
      var texto = form.getAttribute('data-confirm');
      if (texto && !window.confirm(texto)) { e.preventDefault(); return; }
      form.querySelectorAll('button[type=submit]').forEach(function (b) {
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
  var datos = document.getElementById('muestras');
  if (datos) {
    var muestras = {};
    try { muestras = JSON.parse(datos.textContent); } catch (e) { /* sin ejemplos */ }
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
})();
