/* Grupo familiar del legajo: botón «Agregar otro familiar» (sin librerías). Sin JavaScript quedan las filas vacías de siempre. */
(function () {
  'use strict';
  var boton = document.getElementById('familia-agregar');
  var plantilla = document.getElementById('familia-vacio');
  var filas = document.getElementById('familia-filas');
  var total = document.querySelector('input[name$="-TOTAL_FORMS"][name^="family"]');
  if (!boton || !plantilla || !filas || !total) return;
  boton.hidden = false;
  boton.addEventListener('click', function () {
    var n = parseInt(total.value, 10);
    var maximo = document.querySelector('input[name="family-MAX_NUM_FORMS"]');
    if (maximo && n >= parseInt(maximo.value, 10)) return;
    var div = document.createElement('div');
    div.innerHTML = plantilla.innerHTML.replace(/__prefix__/g, String(n));
    filas.appendChild(div.firstElementChild);
    total.value = String(n + 1);
    var nuevo = filas.lastElementChild.querySelector('input[type=text]');
    if (nuevo) nuevo.focus();
  });
})();
