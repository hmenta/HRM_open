/* Recursos Humanos · carga rápida de novedades y certificados (planilla de filas). Sin librerías.
   Cada fila se envía sola (una petición por fila): así cada comprobante sube por separado, una fila con problemas
   no frena a las demás y lo ya guardado no se repite. */
(function () {
  'use strict';
  var raiz = document.getElementById('carga');
  if (!raiz) return;

  var url = raiz.getAttribute('data-url');
  var maxMb = parseInt(raiz.getAttribute('data-max-mb'), 10) || 10;
  var maxArchivos = parseInt(raiz.getAttribute('data-max-archivos'), 10) || 10;
  var cuerpo = document.getElementById('filas');
  var molde = document.getElementById('molde-fila');
  var token = raiz.querySelector('input[name=csrfmiddlewaretoken]').value;
  var resumen = document.getElementById('resumen');
  var bGuardar = document.getElementById('b-guardar');
  var ocupado = false;

  function $(fila, selector) { return fila.querySelector(selector); }

  function renumerar() {
    Array.prototype.forEach.call(cuerpo.children, function (tr, i) { $(tr, '.n').textContent = i + 1; });
  }

  function estado(tr, clase, html) {
    var celda = $(tr, '.estado');
    celda.className = 'estado' + (clase ? ' ' + clase : '');
    celda.textContent = '';
    if (typeof html === 'string') { celda.textContent = html; } else if (html) { celda.appendChild(html); }
  }

  function filaVacia(tr) {
    // la fecha y el tipo no cuentan: las filas nuevas los heredan de la anterior y no son una carga por sí solas
    return !$(tr, '.f-persona').value.trim() && !$(tr, '.f-archivos').files.length && !$(tr, '.f-comentario').value.trim();
  }

  function pintarArchivos(tr) {
    var input = $(tr, '.f-archivos');
    var n = input.files.length;
    $(tr, '.t-arch').textContent = n === 0 ? 'Adjuntar' : (n === 1 ? input.files[0].name : n + ' archivos');
    var pesados = Array.prototype.filter.call(input.files, function (f) { return f.size > maxMb * 1024 * 1024; });
    if (n > maxArchivos) {
      estado(tr, 'err', 'Son demasiados archivos (máximo ' + maxArchivos + ').');
    } else if (pesados.length) {
      estado(tr, 'err', '«' + pesados[0].name + '» pesa más de ' + maxMb + ' MB.');
    } else if ($(tr, '.estado').classList.contains('err')) {
      estado(tr, '', '');
    }
  }

  function nuevaFila(valores) {
    var tr = molde.content.firstElementChild.cloneNode(true);
    valores = valores || {};
    $(tr, '.f-persona').value = valores.persona || '';
    $(tr, '.f-tipo').value = valores.tipo || '';
    $(tr, '.f-desde').value = valores.desde || '';
    $(tr, '.f-hasta').value = valores.hasta || '';
    $(tr, '.f-comentario').value = valores.comentario || '';
    $(tr, '.f-archivos').addEventListener('change', function () { pintarArchivos(tr); });
    $(tr, '.b-quitar').addEventListener('click', function () {
      if (cuerpo.children.length === 1) { cuerpo.removeChild(tr); agregar(); } else { cuerpo.removeChild(tr); }
      renumerar(); contar();
    });
    // Enter en el comentario: pasa a la fila de abajo (si no hay, la crea) con el mismo tipo y la misma fecha
    $(tr, '.f-comentario').addEventListener('keydown', function (e) {
      if (e.key !== 'Enter') return;
      e.preventDefault();
      var sig = tr.nextElementSibling;
      if (!sig) {
        sig = agregar({ tipo: $(tr, '.f-tipo').value, desde: $(tr, '.f-desde').value });
      } else if (!sig.classList.contains('hecha') && !$(sig, '.f-tipo').value && !$(sig, '.f-desde').value) {
        $(sig, '.f-tipo').value = $(tr, '.f-tipo').value;        // la fila vacía de abajo toma el tipo y la fecha de esta
        $(sig, '.f-desde').value = $(tr, '.f-desde').value;
      }
      $(sig, '.f-persona').focus();
    });
    // arrastrar el escaneo sobre la fila
    tr.addEventListener('dragover', function (e) { e.preventDefault(); tr.classList.add('sobre'); });
    tr.addEventListener('dragleave', function () { tr.classList.remove('sobre'); });
    tr.addEventListener('drop', function (e) {
      e.preventDefault();
      tr.classList.remove('sobre');
      if (e.dataTransfer && e.dataTransfer.files.length && !tr.classList.contains('hecha')) {
        $(tr, '.f-archivos').files = e.dataTransfer.files;
        pintarArchivos(tr);
      }
    });
    cuerpo.appendChild(tr);
    renumerar();
    return tr;
  }

  function agregar(valores) {
    if (!valores && cuerpo.lastElementChild) {      // una fila nueva hereda el tipo y la fecha de la anterior
      var ult = cuerpo.lastElementChild;
      valores = { tipo: $(ult, '.f-tipo').value, desde: $(ult, '.f-desde').value };
    }
    return nuevaFila(valores);
  }

  function contar() {
    var hechas = cuerpo.querySelectorAll('tr.hecha').length;
    var malas = cuerpo.querySelectorAll('.estado.err').length;
    var partes = [];
    if (hechas) partes.push(hechas + ' guardada' + (hechas === 1 ? '' : 's'));
    if (malas) partes.push(malas + ' con problemas');
    resumen.textContent = partes.join(' · ');
  }

  function respuestaFila(tr, d) {
    if (d.ok) {
      tr.classList.add('hecha');
      Array.prototype.forEach.call(tr.querySelectorAll('input,select,button.b-quitar'), function (el) { el.disabled = true; });
      var span = document.createElement('span');
      span.appendChild(document.createTextNode('✓ ' + d.mensaje + ' '));
      var a = document.createElement('a');
      a.href = d.url; a.target = '_blank'; a.rel = 'noopener'; a.textContent = d.persona;
      span.appendChild(a);
      estado(tr, 'ok', span);
      return;
    }
    var caja = document.createElement('span');
    caja.appendChild(document.createTextNode(d.error));
    if (d.conflicto) {
      var etiqueta = document.createElement('label');
      etiqueta.className = 'row small reemplazar';
      var chk = document.createElement('input');
      chk.type = 'checkbox'; chk.className = 'f-reemplazar';
      etiqueta.appendChild(chk);
      etiqueta.appendChild(document.createTextNode(' Reemplazar'));
      caja.appendChild(document.createElement('br'));
      caja.appendChild(etiqueta);
    }
    estado(tr, 'err', caja);
  }

  function guardarFila(tr) {
    var persona = $(tr, '.f-persona').value.trim();
    var tipo = $(tr, '.f-tipo').value;
    var desde = $(tr, '.f-desde').value;
    if (!persona || !tipo || !desde) {
      estado(tr, 'err', 'Falta ' + (!persona ? 'la persona' : (!tipo ? 'el tipo de novedad' : 'la fecha «desde»')) + '.');
      return Promise.resolve();
    }
    var archivos = $(tr, '.f-archivos').files;
    if (archivos.length > maxArchivos) { estado(tr, 'err', 'Son demasiados archivos (máximo ' + maxArchivos + ').'); return Promise.resolve(); }
    var fd = new FormData();
    fd.append('persona', persona);
    fd.append('tipo', tipo);
    fd.append('desde', desde);
    fd.append('hasta', $(tr, '.f-hasta').value);
    fd.append('comentario', $(tr, '.f-comentario').value);
    var reemplazar = $(tr, '.f-reemplazar');
    if (reemplazar && reemplazar.checked) fd.append('reemplazar', '1');
    Array.prototype.forEach.call(archivos, function (f) { fd.append('archivos', f); });
    estado(tr, 'esperando', 'Guardando…');
    return fetch(url, {
      method: 'POST', body: fd, credentials: 'same-origin',
      headers: { 'X-CSRFToken': token, 'X-Requested-With': 'XMLHttpRequest' }
    }).then(function (r) {
      if (r.status === 413) throw new Error('Los archivos de la fila pesan demasiado juntos (máximo 12 MB en total por fila).');
      if ((r.headers.get('content-type') || '').indexOf('json') < 0) {
        throw new Error('Se cerró la sesión o el servidor no respondió: volvé a entrar y reintentá (lo ya guardado queda).');
      }
      return r.json();
    }).then(function (d) { respuestaFila(tr, d); })
      .catch(function (e) { estado(tr, 'err', e.message || 'No se pudo guardar la fila.'); });
  }

  function guardarTodo() {
    if (ocupado) return;
    var pendientes = Array.prototype.filter.call(cuerpo.children, function (tr) {
      return !tr.classList.contains('hecha') && !filaVacia(tr);
    });
    if (!pendientes.length) { resumen.textContent = 'No hay filas para guardar.'; return; }
    ocupado = true;
    bGuardar.disabled = true;
    bGuardar.setAttribute('aria-busy', 'true');
    pendientes.reduce(function (cadena, tr) {
      return cadena.then(function () { return guardarFila(tr); });
    }, Promise.resolve()).then(function () {
      ocupado = false;
      bGuardar.disabled = false;
      bGuardar.removeAttribute('aria-busy');
      contar();
      var mala = cuerpo.querySelector('.estado.err');
      if (mala) mala.scrollIntoView({ block: 'center', behavior: 'smooth' });
    });
  }

  // ---------- pegar desde Excel ----------
  function sinTildes(t) { return (t || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim(); }

  function aIso(texto) {
    var t = (texto || '').trim();
    if (/^\d{4}-\d{2}-\d{2}$/.test(t)) return t;
    var m = t.match(/^(\d{1,2})[\/\-.](\d{1,2})[\/\-.](\d{2,4})$/);
    if (!m) return '';
    var anio = m[3].length === 2 ? '20' + m[3] : m[3];
    return anio + '-' + ('0' + m[2]).slice(-2) + '-' + ('0' + m[1]).slice(-2);
  }

  function buscarTipo(texto) {
    var buscado = sinTildes(texto);
    if (!buscado) return '';
    var opciones = Array.prototype.slice.call(molde.content.querySelectorAll('option[value]:not([value=""])'));
    var exacta = opciones.filter(function (o) { return sinTildes(o.textContent) === buscado; });
    if (exacta.length) return exacta[0].value;
    var parecidas = opciones.filter(function (o) { return sinTildes(o.textContent).indexOf(buscado) === 0; });
    return parecidas.length === 1 ? parecidas[0].value : '';
  }

  document.getElementById('b-pegar').addEventListener('click', function () {
    var texto = document.getElementById('pegado').value;
    var aviso = document.getElementById('aviso-pegado');
    var lineas = texto.split(/\r?\n/).filter(function (l) { return l.trim() !== ''; }).slice(0, 300);
    var dudosas = 0;
    // si la única fila es la vacía de partida, se reemplaza
    if (cuerpo.children.length && Array.prototype.every.call(cuerpo.children, filaVacia)) cuerpo.textContent = '';
    lineas.forEach(function (linea) {
      var c = linea.split('\t');
      var tipo = buscarTipo(c[1]);
      var desde = aIso(c[2]);
      var hasta = aIso(c[3]);
      if ((c[1] && !tipo) || (c[2] && !desde) || (c[3] && !hasta)) dudosas++;
      nuevaFila({ persona: (c[0] || '').trim(), tipo: tipo, desde: desde, hasta: hasta, comentario: (c[4] || '').trim() });
    });
    aviso.textContent = lineas.length + ' fila' + (lineas.length === 1 ? '' : 's') + ' armada' + (lineas.length === 1 ? '' : 's') +
      (dudosas ? '. En ' + dudosas + ' no reconocí el tipo o una fecha: revisalas antes de guardar.' : '.');
    document.getElementById('pegado').value = '';
    contar();
  });

  document.getElementById('b-agregar').addEventListener('click', function () { var f = agregar(); $(f, '.f-persona').focus(); });
  document.getElementById('b-agregar5').addEventListener('click', function () { for (var i = 0; i < 5; i++) agregar(); });
  bGuardar.addEventListener('click', guardarTodo);
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !(e.target && e.target.id === 'pegado')) guardarTodo();
  });
  window.addEventListener('beforeunload', function (e) {
    var sinGuardar = Array.prototype.some.call(cuerpo.children, function (tr) { return !tr.classList.contains('hecha') && !filaVacia(tr); });
    if (sinGuardar) { e.preventDefault(); e.returnValue = ''; }
  });

  for (var i = 0; i < 5; i++) agregar();
  $(cuerpo.firstElementChild, '.f-persona').focus();
})();
