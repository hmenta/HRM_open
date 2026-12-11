/* Recursos Humanos · carga rápida de novedades y certificados (planilla de filas). Sin librerías.
   Cada fila se envía sola (una petición por fila): así cada comprobante sube por separado, una fila con problemas
   no frena a las demás y lo ya guardado no se repite. */
// Pantalla: attendance/attendance_load.html (URL attendance_load). Si no existe #carga, no hace nada.
// Elementos que espera: #carga (con data-url, data-max-mb, data-max-archivos y el token CSRF adentro), tbody#filas, template#molde-fila, #resumen, #b-guardar, #b-agregar, #b-agregar5, #b-pegar, #pegado y #aviso-pegado.
// Cada fila se envía por POST a data-url y el servidor responde JSON: {ok, mensaje, persona, url} o {ok: false, error, conflicto}.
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

  // Atajo: busca un elemento dentro de una fila.
  function $(fila, selector) { return fila.querySelector(selector); }

  // Vuelve a numerar la columna "#" de las filas.
  function renumerar() {
    Array.prototype.forEach.call(cuerpo.children, function (tr, i) { $(tr, '.n').textContent = i + 1; });
  }

  // Escribe el mensaje de la fila (celda .estado). clase: ok, err o esperando; el contenido es texto o un nodo, nunca HTML en crudo.
  function estado(tr, clase, html) {
    var celda = $(tr, '.estado');
    celda.className = 'estado' + (clase ? ' ' + clase : '');
    celda.textContent = '';
    if (typeof html === 'string') { celda.textContent = html; } else if (html) { celda.appendChild(html); }
  }

  // Una fila vacía no se envía ni cuenta como pendiente.
  function filaVacia(tr) {
    // la fecha y el tipo no cuentan: las filas nuevas los heredan de la anterior y no son una carga por sí solas
    return !$(tr, '.f-persona').value.trim() && !$(tr, '.f-archivos').files.length && !$(tr, '.f-comentario').value.trim();
  }

  // Actualiza el botón "Adjuntar" (nombre o cantidad de archivos) y avisa si hay demasiados o alguno pesa de más. Es solo una ayuda: el servidor vuelve a validar.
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

  // «Otros» (y los motivos que piden detalle) muestran el campo del detalle; con otro motivo se esconde
  function pintarMotivo(tr) {
    var opcion = $(tr, '.f-motivo').selectedOptions[0];
    var pide = !!(opcion && opcion.getAttribute('data-detalle'));
    var detalle = $(tr, '.f-detalle-motivo');
    detalle.hidden = !pide;
    if (!pide) detalle.value = '';
  }

  // Agrega una fila clonando el molde y enganchando sus eventos. valores (opcional) la prellena: persona, tipo, desde, motivo, detalle, hasta y comentario.
  function nuevaFila(valores) {
    var tr = molde.content.firstElementChild.cloneNode(true);
    valores = valores || {};
    $(tr, '.f-persona').value = valores.persona || '';
    $(tr, '.f-tipo').value = valores.tipo || '';
    $(tr, '.f-desde').value = valores.desde || '';
    $(tr, '.f-motivo').addEventListener('change', function () { pintarMotivo(tr); });
    $(tr, '.f-motivo').value = valores.motivo || '';
    pintarMotivo(tr);                                  // si el motivo pide detalle, se muestra el campo
    if (valores.detalle && !$(tr, '.f-detalle-motivo').hidden) $(tr, '.f-detalle-motivo').value = valores.detalle;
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

  // Agrega una fila; si no se indican valores, hereda el tipo y la fecha de la anterior.
  function agregar(valores) {
    if (!valores && cuerpo.lastElementChild) {      // una fila nueva hereda el tipo y la fecha de la anterior
      var ult = cuerpo.lastElementChild;
      valores = { tipo: $(ult, '.f-tipo').value, desde: $(ult, '.f-desde').value };
    }
    return nuevaFila(valores);
  }

  // Resumen al pie: cuántas filas se guardaron y cuántas tienen problemas.
  function contar() {
    var hechas = cuerpo.querySelectorAll('tr.hecha').length;
    var malas = cuerpo.querySelectorAll('.estado.err').length;
    var partes = [];
    if (hechas) partes.push(hechas + ' guardada' + (hechas === 1 ? '' : 's'));
    if (malas) partes.push(malas + ' con problemas');
    resumen.textContent = partes.join(' · ');
  }

  // Muestra el resultado del servidor en la fila. Si guardó, la bloquea y enlaza al legajo. Si falló, muestra el error y, si había novedades cargadas en esos días (conflicto), ofrece la casilla "Reemplazar", que se envía en el próximo intento.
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

  // Envía UNA fila (FormData con sus archivos). La promesa nunca se rechaza: cualquier error queda escrito en la fila, para que una mala no frene a las demás.
  function guardarFila(tr) {
    var persona = $(tr, '.f-persona').value.trim();
    var tipo = $(tr, '.f-tipo').value;
    var desde = $(tr, '.f-desde').value;
    if (!persona || !tipo || !desde) {
      estado(tr, 'err', 'Falta ' + (!persona ? 'la persona' : (!tipo ? 'el tipo de novedad' : 'la fecha «desde»')) + '.');
      return Promise.resolve();
    }
    var motivo = $(tr, '.f-motivo').value;
    var detalleMotivo = $(tr, '.f-detalle-motivo').value.trim();
    if (!$(tr, '.f-detalle-motivo').hidden && !detalleMotivo) { estado(tr, 'err', 'Escribí el detalle del motivo.'); return Promise.resolve(); }
    var archivos = $(tr, '.f-archivos').files;
    if (archivos.length > maxArchivos) { estado(tr, 'err', 'Son demasiados archivos (máximo ' + maxArchivos + ').'); return Promise.resolve(); }
    var fd = new FormData();
    fd.append('persona', persona);
    fd.append('tipo', tipo);
    fd.append('desde', desde);
    fd.append('hasta', $(tr, '.f-hasta').value);
    fd.append('motivo', motivo);
    fd.append('detalle_motivo', detalleMotivo);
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

  // Guarda las filas pendientes una atrás de otra (no en paralelo) y al terminar lleva la vista a la primera con error.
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
  // Minúsculas y sin tildes, para comparar textos.
  function sinTildes(t) { return (t || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim(); }

  // Excel copia el texto tal como se ve: d/m/aaaa, dd/mm/aa o aaaa-mm-dd (el año de dos cifras es 20aa)
  function aIso(texto) {
    var t = (texto || '').trim();
    var m = t.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    var dia, mes, anio;
    if (m) { anio = m[1]; mes = m[2]; dia = m[3]; }
    else {
      m = t.match(/^(\d{1,2})[\/\-.](\d{1,2})[\/\-.](\d{2}|\d{4})$/);
      if (!m) return '';
      dia = m[1]; mes = m[2]; anio = m[3].length === 2 ? '20' + m[3] : m[3];
    }
    var f = new Date(Date.UTC(+anio, +mes - 1, +dia));          // 31/02 no existe: no se acepta
    if (f.getUTCFullYear() !== +anio || f.getUTCMonth() !== +mes - 1 || f.getUTCDate() !== +dia) return '';
    return anio + '-' + ('0' + mes).slice(-2) + '-' + ('0' + dia).slice(-2);
  }

  // Busca el texto entre las opciones de un selector: igual sin tildes, o el único que empieza así
  function buscarOpcion(selector, texto) {
    var buscado = sinTildes(texto);
    if (!buscado) return '';
    var opciones = Array.prototype.slice.call(molde.content.querySelectorAll(selector + ' option[value]:not([value=""])'));
    var exacta = opciones.filter(function (o) { return sinTildes(o.textContent) === buscado; });
    if (exacta.length) return exacta[0].value;
    var parecidas = opciones.filter(function (o) { return sinTildes(o.textContent).indexOf(buscado) === 0; });
    return parecidas.length === 1 ? parecidas[0].value : '';
  }

  // solo las opciones del tipo: el selector de motivo también tiene opciones y no tiene que coincidir (y al revés)
  function buscarTipo(texto) { return buscarOpcion('.f-tipo', texto); }
  function buscarMotivo(texto) { return buscarOpcion('.f-motivo', texto); }

  // Algo con forma de fecha (aunque no exista, como 31/02): sirve para distinguir el orden viejo del nuevo
  function pareceFecha(texto) {
    var t = (texto || '').trim();
    return /^\d{4}-\d{2}-\d{2}$/.test(t) || /^\d{1,2}[\/\-.]\d{1,2}[\/\-.](\d{2}|\d{4})$/.test(t);
  }

  // Como lo hace el importador: una hora (00:04, 0.04, 9h05) queda H:MM; lo demás (46 min) queda como vino
  function tiempoTexto(texto) {
    var t = (texto || '').trim();
    var m = t.match(/^(\d{1,3})\s*[:.hH]\s*(\d{2})(?:\s*[:.]\s*\d{2})?\s*(?:hs?\.?)?$/);
    if (!m || +m[2] > 59) return t;
    return parseInt(m[1], 10) + ':' + m[2];
  }

  // Mismo orden que la plantilla y la exportación (la última columna, el nombre de la persona, se ignora);
  // el orden anterior (sin motivo ni tiempo) también se entiende
  var ORDEN_NUEVO = ['persona', 'tipo', 'motivo', 'desde', 'hasta', 'tiempo', 'detalle', 'comentario', null];
  var ORDEN_VIEJO = ['persona', 'tipo', 'desde', 'hasta', 'comentario'];

  // Si la primera línea trae títulos (Legajo, Tipo, Desde...), devuelve a qué campo corresponde cada columna; si no, null
  function columnasDeTitulos(celdas) {
    var campos = [], cuantos = 0;
    celdas.forEach(function (c, i) {
      var t = sinTildes(c), campo = '';
      if (/^(legajo|n[°ºo]?\.?\s*(de\s*)?legajo|nro|numero|n[°º]\.?$|persona|empleado|dni)/.test(t)) campo = 'persona';
      else if (/detalle.*motivo/.test(t)) campo = 'detalle';
      else if (/^(tipo|novedad)/.test(t)) campo = 'tipo';
      else if (/^motivo/.test(t)) campo = 'motivo';
      else if (/^(desde|fecha)/.test(t)) campo = 'desde';
      else if (/^hasta/.test(t)) campo = 'hasta';
      else if (/^(tiempo|minutos|demora)/.test(t)) campo = 'tiempo';
      else if (/^(comentario|observ|detalle|nota)/.test(t)) campo = 'comentario';
      if (campo && campos.indexOf(campo) < 0) { campos[i] = campo; cuantos++; }
    });
    // es una fila de títulos solo con dos títulos reconocibles por lo menos, entre ellos la fecha o la persona
    // (así una fila de datos con un tipo «Tipo…» no se toma por títulos)
    return cuantos >= 2 && (campos.indexOf('desde') >= 0 || campos.indexOf('persona') >= 0) ? campos : null;
  }

  // Botón "Armar las filas": convierte el texto pegado (columnas separadas por tabulación, como copia Excel) en filas, hasta 300. Cuenta como dudosas las que traen un tipo, motivo o fecha que no se reconoce.
  document.getElementById('b-pegar').addEventListener('click', function () {
    var texto = document.getElementById('pegado').value;
    var aviso = document.getElementById('aviso-pegado');
    var lineas = texto.split(/\r?\n/).filter(function (l) { return l.trim() !== ''; });
    var dudosas = 0;
    var porTitulos = lineas.length ? columnasDeTitulos(lineas[0].split('\t')) : null;
    if (porTitulos) lineas = lineas.slice(1);          // la línea de títulos no es una fila
    var recortadas = lineas.length > 300;
    lineas = lineas.slice(0, 300);
    // si la única fila es la vacía de partida, se reemplaza
    if (cuerpo.children.length && Array.prototype.every.call(cuerpo.children, filaVacia)) cuerpo.textContent = '';
    lineas.forEach(function (linea) {
      var c = linea.split('\t');
      var orden = porTitulos || (pareceFecha(c[2]) ? ORDEN_VIEJO : ORDEN_NUEVO);     // en el orden nuevo la 3ª columna es el motivo, nunca una fecha
      var v = {};
      orden.forEach(function (campo, i) { if (campo && c[i] !== undefined) v[campo] = c[i].trim(); });
      var tipo = buscarTipo(v.tipo), motivo = buscarMotivo(v.motivo);
      var desde = aIso(v.desde), hasta = aIso(v.hasta);
      if ((v.tipo && !tipo) || (v.motivo && !motivo) || (v.desde && !desde) || (v.hasta && !hasta)) dudosas++;
      // el tiempo a justificar y el comentario van juntos al comentario de la fila (igual que en el importador)
      var comentario = [v.tiempo ? tiempoTexto(v.tiempo) : '', v.comentario].filter(Boolean).join(' · ').slice(0, 200);
      nuevaFila({ persona: v.persona || '', tipo: tipo, motivo: motivo, detalle: v.detalle || '', desde: desde, hasta: hasta,
                  comentario: comentario });
    });
    aviso.textContent = lineas.length + ' fila' + (lineas.length === 1 ? '' : 's') + ' armada' + (lineas.length === 1 ? '' : 's') +
      (dudosas ? '. En ' + dudosas + ' no reconocí el tipo, el motivo o una fecha: revisalas antes de guardar.' : '.') +
      (recortadas ? ' Se armaron las primeras 300 filas: pegá el resto aparte.' : '');
    document.getElementById('pegado').value = '';
    contar();
  });

  document.getElementById('b-agregar').addEventListener('click', function () { var f = agregar(); $(f, '.f-persona').focus(); });
  document.getElementById('b-agregar5').addEventListener('click', function () { for (var i = 0; i < 5; i++) agregar(); });
  bGuardar.addEventListener('click', guardarTodo);
  // Ctrl+Enter (o Cmd+Enter) guarda todo, salvo dentro del cuadro de pegado.
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !(e.target && e.target.id === 'pegado')) guardarTodo();
  });
  // Avisa antes de salir de la página si quedan filas sin guardar.
  window.addEventListener('beforeunload', function (e) {
    var sinGuardar = Array.prototype.some.call(cuerpo.children, function (tr) { return !tr.classList.contains('hecha') && !filaVacia(tr); });
    if (sinGuardar) { e.preventDefault(); e.returnValue = ''; }
  });

  // Arranca con cinco filas vacías y el foco en la primera persona.
  for (var i = 0; i < 5; i++) agregar();
  $(cuerpo.firstElementChild, '.f-persona').focus();
})();
