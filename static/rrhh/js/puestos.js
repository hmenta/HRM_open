/* Puestos y Compensaciones: ayudantes de pantalla (sin librerías).
   Reconoce: [data-imprimir] (botón que imprime), input[type=file][data-max-mb] (avisa si un archivo pesa de más). */
(function () {
  'use strict';

  // Imprimir: abre todos los desplegables (definiciones de competencias) mientras se imprime y los deja como estaban.
  var abiertos = [];
  window.addEventListener('beforeprint', function () {
    abiertos = [];
    document.querySelectorAll('details').forEach(function (d) { if (!d.open) { abiertos.push(d); d.open = true; } });
  });
  window.addEventListener('afterprint', function () {
    abiertos.forEach(function (d) { d.open = false; });
    abiertos = [];
  });
  document.querySelectorAll('[data-imprimir]').forEach(function (b) {
    b.addEventListener('click', function () { window.print(); });
  });

  // Subida de planillas: controla el tamaño antes de enviar (el servidor lo vuelve a controlar).
  document.querySelectorAll('input[type=file][data-max-mb]').forEach(function (input) {
    var max = parseFloat(input.getAttribute('data-max-mb')) * 1024 * 1024;
    var aviso = document.getElementById(input.id + '-error');
    input.addEventListener('change', function () {
      var grandes = Array.prototype.filter.call(input.files, function (f) { return f.size > max; });
      if (grandes.length) {
        input.value = '';
        if (aviso) { aviso.textContent = 'Pesa más de ' + input.getAttribute('data-max-mb') + ' MB: ' + grandes.map(function (f) { return f.name; }).join(', '); aviso.hidden = false; }
      } else if (aviso) { aviso.hidden = true; }
    });
  });
})();
