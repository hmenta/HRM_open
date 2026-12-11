/* Grupo familiar del legajo: botón «Agregar otro familiar» (sin librerías). Sin JavaScript quedan las filas vacías de siempre. */
// Pantalla: employees/employee_form.html. Espera #familia-agregar (botón que nace oculto), #familia-vacio (template con el molde de una fila, con __prefix__ en los nombres), #familia-filas y el campo TOTAL_FORMS del formset de familiares (prefijo family). Si falta algo, no hace nada.
(function () {
  'use strict';
  var boton = document.getElementById('familia-agregar');
  var plantilla = document.getElementById('familia-vacio');
  var filas = document.getElementById('familia-filas');
  var total = document.querySelector('input[name$="-TOTAL_FORMS"][name^="family"]');
  if (!boton || !plantilla || !filas || !total) return;
  // Con JavaScript el botón se muestra; sin él, el formulario conserva las filas vacías que arma el servidor.
  boton.hidden = false;
  boton.addEventListener('click', function () {
    var n = parseInt(total.value, 10);
    // No pasa del máximo de filas que admite el formset.
    var maximo = document.querySelector('input[name="family-MAX_NUM_FORMS"]');
    if (maximo && n >= parseInt(maximo.value, 10)) return;
    var div = document.createElement('div');
    // Copia el molde poniendo el número de fila en lugar de __prefix__ (así los campos nuevos tienen nombres válidos para Django).
    div.innerHTML = plantilla.innerHTML.replace(/__prefix__/g, String(n));
    filas.appendChild(div.firstElementChild);
    // Avisa al formset que hay una fila más.
    total.value = String(n + 1);
    var nuevo = filas.lastElementChild.querySelector('input[type=text]');
    if (nuevo) nuevo.focus();
  });
})();
