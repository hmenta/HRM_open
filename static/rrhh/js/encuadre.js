/* Encuadre de la foto del legajo: arrastrar para mover, deslizador (o +/-) para acercar, botón «Volver al automático» (sin librerías). */
// Pantalla: employees/employee_form.html. Espera un .encuadre[data-encuadre][data-src] (y data-x, data-y, data-lado con el encuadre guardado) con la .encuadre-vista (cuadrado), las imágenes .encuadre-fondo y .encuadre-foto, [data-encuadre-controles], #encuadre-zoom, [data-encuadre-auto], [data-encuadre-estado], [data-encuadre-ayuda], [data-encuadre-nueva], [data-encuadre-editor] y los campos ocultos #id_encuadre_x, #id_encuadre_y, #id_encuadre_lado e #id_encuadre_auto. Si falta algo, no hace nada (queda la miniatura de siempre).
// El encuadre es el mismo que guarda el servidor (employees/fotos.py): x e y son el centro del cuadrado como fracción de la foto, lado es la fracción del lado menor (0,25 a 2). La función region() repite las cuentas del servidor, así lo que se ve es lo que se guarda.
(function () {
  'use strict';
  var raiz = document.querySelector('[data-encuadre]');
  if (!raiz) return;
  var vista = raiz.querySelector('.encuadre-vista');
  var fondo = raiz.querySelector('.encuadre-fondo');
  var foto = raiz.querySelector('.encuadre-foto');
  var controles = raiz.querySelector('[data-encuadre-controles]');
  var zoom = document.getElementById('encuadre-zoom');
  var botonAuto = raiz.querySelector('[data-encuadre-auto]');
  var estado = raiz.querySelector('[data-encuadre-estado]');
  var ayuda = raiz.querySelector('[data-encuadre-ayuda]');
  var aviso = raiz.querySelector('[data-encuadre-nueva]');
  var editor = raiz.querySelector('[data-encuadre-editor]');
  var campoX = document.getElementById('id_encuadre_x');
  var campoY = document.getElementById('id_encuadre_y');
  var campoLado = document.getElementById('id_encuadre_lado');
  var campoAuto = document.getElementById('id_encuadre_auto');
  var origen = raiz.getAttribute('data-src');
  if (!vista || !fondo || !foto || !controles || !zoom || !botonAuto || !estado || !editor || !origen ||
      !campoX || !campoY || !campoLado || !campoAuto) return;

  var LADO_MIN = 0.25, LADO_MAX = 2.0;     // mismos límites que employees/fotos.py
  var PASO_TECLA = 0.02;                   // las flechas mueven el 2 % del cuadrado
  var FACTOR_ZOOM = 0.92;                  // cada + o - cambia el lado un 8 %
  var textoInicial = estado.textContent;
  var ancho = 0, alto = 0;                 // tamaño natural de la foto original (ya rotada según EXIF por el navegador)
  var enc = { x: 0.5, y: 0.5, lado: 1 };

  function numero(texto, defecto) {
    var n = parseFloat(String(texto).replace(',', '.'));
    return isFinite(n) ? n : defecto;
  }
  function limitar(v, minimo, maximo) { return Math.min(Math.max(v, minimo), maximo); }

  // Igual que region() del servidor: cuadrado de lado*min(W, H) centrado en (x, y); en cada eje, si entra en la foto no se sale
  // y si no entra la foto no se corta (el borde que falta se rellena).
  function region() {
    var ladoPx = enc.lado * Math.min(ancho, alto);
    var izq = enc.x * ancho - ladoPx / 2;
    var arr = enc.y * alto - ladoPx / 2;
    izq = limitar(izq, Math.min(0, ancho - ladoPx), Math.max(0, ancho - ladoPx));
    arr = limitar(arr, Math.min(0, alto - ladoPx), Math.max(0, alto - ladoPx));
    return { izq: izq, arr: arr, ladoPx: ladoPx };
  }

  // Deja x, y dentro de lo que region() permite (así lo que se guarda es lo que se ve) y lado dentro de su rango.
  function normalizar() {
    enc.lado = limitar(enc.lado, LADO_MIN, LADO_MAX);
    var r = region();
    enc.x = limitar((r.izq + r.ladoPx / 2) / ancho, 0, 1);
    enc.y = limitar((r.arr + r.ladoPx / 2) / alto, 0, 1);
    return r;
  }

  // El deslizador es logarítmico: a la derecha (100) el lado es el mínimo, o sea más cerca.
  function ladoDeDeslizador(v) { return LADO_MAX * Math.pow(LADO_MIN / LADO_MAX, v / 100); }
  function deslizadorDeLado(lado) { return 100 * Math.log(lado / LADO_MAX) / Math.log(LADO_MIN / LADO_MAX); }

  function dibujar() {
    var r = normalizar();
    var lado = vista.clientWidth || 200;
    var escala = lado / r.ladoPx;          // píxeles de pantalla por píxel de la foto
    foto.style.width = (ancho * escala) + 'px';
    foto.style.height = (alto * escala) + 'px';
    foto.style.left = (-r.izq * escala) + 'px';
    foto.style.top = (-r.arr * escala) + 'px';
    zoom.value = String(Math.round(deslizadorDeLado(enc.lado)));
  }

  // Cualquier ajuste manual anula el «volver al automático» y deja los valores en los campos ocultos.
  function guardar() {
    campoX.value = enc.x.toFixed(4);
    campoY.value = enc.y.toFixed(4);
    campoLado.value = enc.lado.toFixed(4);
    campoAuto.value = '';
    estado.textContent = 'Encuadre ajustado a mano.';
  }

  function ajustar() { dibujar(); guardar(); }

  // Arrastre con mouse o dedo: se mide siempre contra el punto de partida (no se acumula), así al chocar con un borde no se pierde el hilo.
  var arrastre = null;
  vista.addEventListener('pointerdown', function (e) {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    arrastre = { id: e.pointerId, px: e.clientX, py: e.clientY, x: enc.x, y: enc.y, r: region() };
    try { vista.setPointerCapture(e.pointerId); } catch (err) { /* sin captura igual funciona dentro del cuadro */ }
    vista.classList.add('arrastrando');
    vista.focus();
    e.preventDefault();
  });
  vista.addEventListener('pointermove', function (e) {
    if (!arrastre || e.pointerId !== arrastre.id) return;
    var escala = (vista.clientWidth || 200) / arrastre.r.ladoPx;
    // Mover la foto hacia la derecha corre el cuadrado hacia la izquierda.
    enc.x = arrastre.x - ((e.clientX - arrastre.px) / escala) / ancho;
    enc.y = arrastre.y - ((e.clientY - arrastre.py) / escala) / alto;
    ajustar();
  });
  function soltar(e) {
    if (!arrastre || e.pointerId !== arrastre.id) return;
    arrastre = null;
    vista.classList.remove('arrastrando');
  }
  vista.addEventListener('pointerup', soltar);
  vista.addEventListener('pointercancel', soltar);

  // Teclado: las flechas mueven la foto (igual que arrastrarla) y + / - acercan y alejan.
  vista.addEventListener('keydown', function (e) {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    var paso = PASO_TECLA * enc.lado * Math.min(ancho, alto);
    var dx = 0, dy = 0;
    if (e.key === 'ArrowLeft') dx = -1;
    else if (e.key === 'ArrowRight') dx = 1;
    else if (e.key === 'ArrowUp') dy = -1;
    else if (e.key === 'ArrowDown') dy = 1;
    else if (e.key === '+' || e.key === '=') { enc.lado *= FACTOR_ZOOM; e.preventDefault(); ajustar(); return; }
    else if (e.key === '-' || e.key === '_') { enc.lado /= FACTOR_ZOOM; e.preventDefault(); ajustar(); return; }
    else return;
    e.preventDefault();
    enc.x -= dx * paso / ancho;
    enc.y -= dy * paso / alto;
    ajustar();
  });

  // Deslizador: acerca o aleja manteniendo el centro.
  zoom.addEventListener('input', function () {
    enc.lado = ladoDeDeslizador(numero(zoom.value, 0));
    ajustar();
  });

  botonAuto.addEventListener('click', function () {
    campoAuto.value = '1';
    estado.textContent = 'Se va a recalcular al guardar.';
  });

  // Foto nueva elegida: el servidor la encuadra solo, así que se esconde el editor hasta guardar.
  var campoFoto = document.getElementById('id_photo');
  if (campoFoto) {
    campoFoto.addEventListener('change', function () {
      var hay = !!(campoFoto.files && campoFoto.files.length);
      editor.hidden = hay;
      if (aviso) aviso.hidden = !hay;
    });
  }

  // Se carga la foto original; si no se puede, queda la miniatura y los campos ocultos no se tocan.
  var original = new Image();
  original.onload = function () {
    if (!original.naturalWidth || !original.naturalHeight) return;
    ancho = original.naturalWidth;
    alto = original.naturalHeight;
    // Valores que vienen del servidor (o de un envío anterior con errores).
    enc.x = limitar(numero(campoX.value, 0.5), 0, 1);
    enc.y = limitar(numero(campoY.value, 0.5), 0, 1);
    enc.lado = limitar(numero(campoLado.value, 1), LADO_MIN, LADO_MAX);
    // El encuadre guardado va en data-x/y/lado: si los campos traen otro (el formulario volvió con errores) es un ajuste sin guardar.
    var guardadoX = numero(raiz.getAttribute('data-x'), null);
    var guardadoY = numero(raiz.getAttribute('data-y'), null);
    var guardadoLado = numero(raiz.getAttribute('data-lado'), null);
    var distinto = guardadoX !== null && guardadoY !== null && guardadoLado !== null &&
      (Math.abs(numero(campoX.value, guardadoX) - guardadoX) > 0.0005 ||
       Math.abs(numero(campoY.value, guardadoY) - guardadoY) > 0.0005 ||
       Math.abs(numero(campoLado.value, guardadoLado) - guardadoLado) > 0.0005);
    if (/^(1|true|on)$/i.test(campoAuto.value)) estado.textContent = 'Se va a recalcular al guardar.';
    else if (distinto) estado.textContent = 'Ajuste sin guardar.';
    else estado.textContent = textoInicial;
    // La original se baja una sola vez: el mismo <img> que la midió pasa a ser la foto del editor. El fondo difuminado (que
    // imita el relleno de la miniatura) usa la miniatura, que ya está cargada y pesa poco.
    var miniatura = foto.getAttribute('src');
    original.className = foto.className;
    original.alt = foto.alt;
    original.draggable = false;
    foto.parentNode.replaceChild(original, foto);
    foto = original;
    if (miniatura) fondo.src = miniatura;
    raiz.classList.add('activo');
    controles.hidden = false;
    if (ayuda) ayuda.hidden = false;
    dibujar();
  };
  original.src = origen;
  // La vista puede cambiar de tamaño (pantalla angosta, girar el teléfono).
  window.addEventListener('resize', function () { if (ancho) dibujar(); });
})();
