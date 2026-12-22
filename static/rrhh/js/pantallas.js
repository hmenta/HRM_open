/* Recursos Humanos: ayudantes de las pantallas de legajos, novedades y viáticos (sin librerías). */
// Se carga en todas las pantallas (base.html). Reconoce: select[data-autosubmit], form[data-vivo] con su botón [data-limpiar], el contador [data-total] y la región #estado-busqueda (listado de legajos), [data-abrir-todo] y [data-cerrar-todo] (recibos), .topbar (deja su alto en --barra) y .sidenav (ficha del legajo).
(function () {
  'use strict';

  // Los filtros con data-autosubmit envían el formulario apenas se cambia la opción
  // (salvo en los formularios con buscador en vivo, que los resuelve más abajo sin recargar la página).
  document.querySelectorAll('select[data-autosubmit]').forEach(function (sel) {
    sel.addEventListener('change', function () {
      if (sel.form && !(sel.form.hasAttribute('data-vivo') && window.fetch)) sel.form.submit();
    });
  });

  // Buscador en vivo: <form data-vivo="#contenedor">. Mientras se escribe (y al cambiar un filtro) pide la misma dirección con
  // parcial=1, que devuelve solo la tabla de resultados, y la cambia en el lugar; la dirección de la barra se actualiza para
  // poder recargar, volver o compartir la búsqueda. Sin JavaScript sigue andando con el botón «Buscar».
  document.querySelectorAll('form[data-vivo]').forEach(function (form) {
    var destino = document.querySelector(form.getAttribute('data-vivo'));
    if (!destino || !window.fetch || !window.URLSearchParams || !window.FormData) return;
    var aviso = document.getElementById('estado-busqueda');
    var limpiar = form.querySelector('[data-limpiar]');
    var espera = null, pedido = null, numero = 0;

    // Pide los resultados con los datos actuales del formulario. Descarta respuestas viejas (numero) y aborta el pedido anterior; ante cualquier falla envía el formulario de la forma normal.
    function buscar() {
      var datos = new URLSearchParams();
      new FormData(form).forEach(function (valor, clave) { if (typeof valor === 'string' && valor !== '') datos.append(clave, valor); });
      var direccion = location.pathname + (datos.toString() ? '?' + datos.toString() : '');
      var parcial = new URLSearchParams(datos.toString());
      parcial.set('parcial', '1');
      var este = ++numero;
      if (pedido && pedido.abort) pedido.abort();                 // la respuesta vieja ya no importa
      pedido = window.AbortController ? new AbortController() : null;
      destino.setAttribute('aria-busy', 'true');
      fetch(location.pathname + '?' + parcial.toString(), {
        credentials: 'same-origin', headers: { 'X-Requested-With': 'fetch' }, signal: pedido ? pedido.signal : undefined
      }).then(function (r) {
        if (!r.ok || r.redirected) throw new Error('respuesta inesperada');   // p. ej. la sesión venció: que lo resuelva el envío normal
        return r.text();
      }).then(function (html) {
        if (este !== numero) return;                                // llegó otra búsqueda más nueva
        destino.innerHTML = html;
        destino.removeAttribute('aria-busy');
        history.replaceState(null, '', direccion);
        if (limpiar) {
          var hayFiltro = datos.has('q') || datos.has('estado') || (datos.has('orden') && datos.get('orden') !== 'apellido');
          limpiar.hidden = !hayFiltro;
        }
        if (aviso) { var total = destino.querySelector('[data-total]'); aviso.textContent = total ? total.textContent : 'No hay legajos para mostrar'; }
      }).catch(function (error) {
        if (error && error.name === 'AbortError') return;
        if (este === numero) form.submit();                         // cualquier problema: se hace la búsqueda de siempre
      });
    }

    // Espera un poco antes de buscar para no pedir en cada tecla.
    function programar(demora) {
      clearTimeout(espera);
      espera = setTimeout(buscar, demora);
    }

    // Se busca al escribir (con una demora de 250 ms) y apenas se cambia un filtro.
    form.querySelectorAll('input[type=search]').forEach(function (campo) {
      campo.addEventListener('input', function () { programar(250); });
    });
    form.querySelectorAll('select').forEach(function (sel) {
      sel.addEventListener('change', function () { programar(0); });
    });
  });

  // «Abrir todos / Cerrar todos» en los grupos desplegables (recibos por año).
  document.querySelectorAll('[data-abrir-todo],[data-cerrar-todo]').forEach(function (boton) {
    boton.addEventListener('click', function () {
      var abrir = boton.hasAttribute('data-abrir-todo');
      var selector = boton.getAttribute(abrir ? 'data-abrir-todo' : 'data-cerrar-todo');
      document.querySelectorAll(selector + ' details').forEach(function (d) { d.open = abrir; });
    });
  });

  // Alto real del encabezado fijo (uno o dos renglones de menú según el ancho) en la variable --barra: la usan el índice de la
  // ficha y los enlaces a una parte de la página para no quedar tapados (ver rrhh.css y pantallas.css).
  var barra = document.querySelector('.topbar');
  if (barra) {
    var medirBarra = function () { document.documentElement.style.setProperty('--barra', barra.offsetHeight + 'px'); };
    medirBarra();
    if (window.ResizeObserver) { new ResizeObserver(medirBarra).observe(barra); } else { window.addEventListener('resize', medirBarra); }
  }

  // El índice de la ficha deja a la vista la sección activa: en el celular es una fila que se desplaza y en ventanas bajas, una columna que se desplaza por dentro.
  var activa = document.querySelector('.sidenav a.act');
  var mostrarActiva = function () {
    var indice = activa.parentNode;
    if (window.matchMedia && window.matchMedia('(max-width:980px)').matches) {
      indice.scrollLeft = Math.max(0, activa.offsetLeft - 16);
    } else if (activa.offsetTop + activa.offsetHeight > indice.clientHeight) {
      indice.scrollTop = activa.offsetTop + activa.offsetHeight - indice.clientHeight + 8;
    }
  };
  if (activa) {
    mostrarActiva();
    if (document.fonts && document.fonts.ready) { document.fonts.ready.then(mostrarActiva); }   // al llegar la letra cambian las medidas (primera visita)
  }
})();
