/* Fondo dinámico de Recursos Humanos: una red viva de personas.
   - Nodos con forma de persona (y puntos de apoyo) que flotan en capas de profundidad.
   - Se conectan entre sí al acercarse, como un organigrama que se reordena solo.
   - Por los vínculos viajan pulsos de luz; al llegar a una persona «ficha»: un anillo de reloj se abre.
   - El cursor atrae a los nodos cercanos y los une con vos.
   Sin librerías. Respeta «reducir movimiento» (un cuadro quieto) y se pausa si la pestaña no se ve. */
(function () {
  'use strict';

  // El lienzo no está en las plantillas: se crea y se agrega al principio del body. La clase .fondo-vivo (rrhh.css) lo deja fijo y detrás del contenido; la clase fondo-on en el html apaga la trama estática de respaldo.
  var canvas = document.createElement('canvas');
  canvas.className = 'fondo-vivo';
  canvas.setAttribute('aria-hidden', 'true');
  document.body.insertBefore(canvas, document.body.firstChild);
  var ctx = canvas.getContext('2d');
  if (!ctx) { return; }
  document.documentElement.classList.add('fondo-on');

  var AZUL = '99,184,255', VIOLETA = '140,110,255', CIAN = '90,220,255';
  var quieto = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var w = 0, h = 0, dpr = 1, nodos = [], pulsos = [], anillos = [], ultimo = 0, corre = false, proximo = 0;
  var mouse = { x: -9999, y: -9999, on: false };

  // Número al azar entre a y b.
  function azar(a, b) { return a + Math.random() * (b - a); }

  // Ajusta el lienzo al tamaño de la ventana y crea los nodos (más grande la pantalla, más nodos: entre 28 y 90). Se repite al cambiar el tamaño.
  function armar() {
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    w = window.innerWidth; h = window.innerHeight;
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    canvas.style.width = w + 'px'; canvas.style.height = h + 'px';
    var n = Math.max(28, Math.min(90, Math.round(w * h / 15000)));
    nodos = [];
    for (var i = 0; i < n; i++) {
      var z = azar(.45, 1), a = Math.random() * 6.2832, v = azar(5, 16) * z;
      nodos.push({
        x: azar(0, w), y: azar(0, h), vx: Math.cos(a) * v, vy: Math.sin(a) * v, z: z,
        persona: Math.random() < .38, hub: Math.random() < .08,
        fase: azar(0, 6.2832), col: Math.random() < .3 ? VIOLETA : AZUL
      });
    }
    pulsos = []; anillos = [];
  }

  // Resplandor: círculo con degradé radial que se desvanece hacia afuera.
  function glow(x, y, r, rgb, a) {
    var g = ctx.createRadialGradient(x, y, 0, x, y, r);
    g.addColorStop(0, 'rgba(' + rgb + ',' + a + ')'); g.addColorStop(1, 'rgba(' + rgb + ',0)');
    ctx.fillStyle = g; ctx.fillRect(x - r, y - r, r * 2, r * 2);
  }

  // Silueta de persona: cabeza + hombros.
  function persona(x, y, s, rgb, a) {
    ctx.fillStyle = 'rgba(' + rgb + ',' + a + ')';
    ctx.beginPath(); ctx.arc(x, y - s * .55, s * .42, 0, 6.2832); ctx.fill();
    ctx.beginPath(); ctx.arc(x, y + s * .95, s * .95, 3.6, 5.82); ctx.closePath(); ctx.fill();
  }

  // Mueve los nodos, decide qué pares se vinculan por cercanía y maneja los pulsos y anillos. Devuelve los vínculos para dibujarlos. dt: segundos desde el cuadro anterior; t: milisegundos.
  function actualizar(dt, t) {
    // Distancia máxima para vincular dos nodos (crece con el ancho de la pantalla).
    var D = Math.min(190, Math.max(130, w / 9));
    nodos.forEach(function (n) {
      n.x += n.vx * dt; n.y += n.vy * dt;
      n.x += Math.sin(t / 3000 + n.fase) * 4 * dt; // respiración suave
      // El cursor atrae a los nodos que están a menos de 230 px.
      if (mouse.on) {
        var dx = mouse.x - n.x, dy = mouse.y - n.y, d = Math.hypot(dx, dy);
        if (d < 230 && d > 1) { var f = (1 - d / 230) * 38 * n.z * dt; n.x += dx / d * f; n.y += dy / d * f; }
      }
      // Al salir por un borde, el nodo reaparece por el opuesto.
      if (n.x < -30) { n.x = w + 30; } else if (n.x > w + 30) { n.x = -30; }
      if (n.y < -30) { n.y = h + 30; } else if (n.y > h + 30) { n.y = -30; }
    });
    // vínculos activos
    var links = [];
    for (var i = 0; i < nodos.length; i++) {
      for (var j = i + 1; j < nodos.length; j++) {
        var a = nodos[i], b = nodos[j], d = Math.hypot(a.x - b.x, a.y - b.y);
        var lim = D * (a.hub || b.hub ? 1.35 : 1);
        if (d < lim) { links.push({ a: a, b: b, k: 1 - d / lim }); }
      }
    }
    // pulsos nuevos
    proximo -= dt;
    if (proximo <= 0 && links.length) {
      var l = links[Math.floor(Math.random() * links.length)];
      var inv = Math.random() < .5;
      pulsos.push({ de: inv ? l.b : l.a, a: inv ? l.a : l.b, p: 0, v: azar(.35, .7), col: Math.random() < .25 ? VIOLETA : CIAN });
      proximo = azar(.12, .35);
    }
    pulsos = pulsos.filter(function (u) {
      u.p += u.v * dt;
      if (u.p >= 1) {
        if (u.a.persona || u.a.hub) { anillos.push({ x: u.a.x, y: u.a.y, r: 6, z: u.a.z, col: u.col }); }
        return false;
      }
      return true;
    });
    anillos = anillos.filter(function (r) { r.r += 46 * dt; return r.r < 70; });
    return links;
  }

  // Dibuja un cuadro completo: brillos de fondo, vínculos, cursor, anillos, nodos y pulsos.
  function dibujar(t, dt) {
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    var R = Math.max(w, h) * .55, k = t / 1000;
    glow(w * (.82 + .1 * Math.sin(k * .11)), h * (.05 + .12 * Math.cos(k * .09)), R, '28,139,220', .22);
    glow(w * (.1 + .1 * Math.cos(k * .08)), h * (.95 - .12 * Math.sin(k * .1)), R, '91,60,245', .2);

    var links = actualizar(dt, t);

    ctx.lineCap = 'round';
    links.forEach(function (l) {
      ctx.strokeStyle = 'rgba(' + AZUL + ',' + (l.k * .22 * Math.min(l.a.z, l.b.z) + .02).toFixed(3) + ')';
      ctx.lineWidth = .8 + l.k * .7;
      ctx.beginPath(); ctx.moveTo(l.a.x, l.a.y); ctx.lineTo(l.b.x, l.b.y); ctx.stroke();
    });
    // vínculos con el cursor
    if (mouse.on) {
      nodos.forEach(function (n) {
        var d = Math.hypot(mouse.x - n.x, mouse.y - n.y);
        if (d < 200) {
          ctx.strokeStyle = 'rgba(' + CIAN + ',' + ((1 - d / 200) * .5).toFixed(3) + ')';
          ctx.lineWidth = 1.1;
          ctx.beginPath(); ctx.moveTo(mouse.x, mouse.y); ctx.lineTo(n.x, n.y); ctx.stroke();
        }
      });
      glow(mouse.x, mouse.y, 90, CIAN, .16);
    }

    // anillos de «fichaje»
    anillos.forEach(function (r) {
      var a = (1 - r.r / 70) * .45 * r.z;
      ctx.strokeStyle = 'rgba(' + r.col + ',' + a.toFixed(3) + ')'; ctx.lineWidth = 1.3;
      ctx.beginPath(); ctx.arc(r.x, r.y, r.r, 0, 6.2832); ctx.stroke();
      ctx.beginPath(); // aguja de reloj
      ctx.moveTo(r.x, r.y); ctx.lineTo(r.x + Math.sin(r.r * .35) * 7, r.y - Math.cos(r.r * .35) * 7); ctx.stroke();
    });

    // nodos
    nodos.forEach(function (n) {
      var s = (n.hub ? 11 : n.persona ? 7.5 : 2.6) * n.z, a = (.35 + .5 * n.z);
      if (n.hub) {
        ctx.strokeStyle = 'rgba(' + n.col + ',' + (a * .5).toFixed(3) + ')'; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.arc(n.x, n.y, s * 1.9 + Math.sin(t / 900 + n.fase) * 1.5, 0, 6.2832); ctx.stroke();
        glow(n.x, n.y, s * 4, n.col, .25);
      }
      if (n.persona || n.hub) { persona(n.x, n.y, s, n.col, a); }
      else { ctx.fillStyle = 'rgba(' + n.col + ',' + (a * .8).toFixed(3) + ')'; ctx.beginPath(); ctx.arc(n.x, n.y, s, 0, 6.2832); ctx.fill(); }
    });

    // pulsos de luz sobre los vínculos
    pulsos.forEach(function (u) {
      var x = u.de.x + (u.a.x - u.de.x) * u.p, y = u.de.y + (u.a.y - u.de.y) * u.p;
      var x0 = u.de.x + (u.a.x - u.de.x) * Math.max(0, u.p - .12), y0 = u.de.y + (u.a.y - u.de.y) * Math.max(0, u.p - .12);
      var g = ctx.createLinearGradient(x0, y0, x, y);
      g.addColorStop(0, 'rgba(' + u.col + ',0)'); g.addColorStop(1, 'rgba(' + u.col + ',.9)');
      ctx.strokeStyle = g; ctx.lineWidth = 2;
      ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x, y); ctx.stroke();
      glow(x, y, 13, u.col, .5);
    });
  }

  // Bucle de animación. pedido es el cuadro ya encargado al navegador: al ocultar la pestaña se cancela, porque si quedara en espera se sumaría al bucle
  // nuevo cada vez que se vuelve (y el fondo iría cada vez más rápido). dt tiene un tope de 0,1 s para que no haya saltos después de una pausa.
  var pedido = 0;
  function cuadro(ahora) {
    if (!corre) { return; }
    var dt = Math.min((ahora - ultimo) / 1000, .1);
    ultimo = ahora;
    dibujar(ahora, dt);
    pedido = requestAnimationFrame(cuadro);
  }

  // Con "reducir movimiento" se dibuja un solo cuadro quieto; si no, arranca el bucle.
  function arrancar() {
    if (quieto) { dibujar(0, 0); return; }
    if (!corre) { corre = true; ultimo = performance.now(); cancelAnimationFrame(pedido); pedido = requestAnimationFrame(cuadro); }
  }

  window.addEventListener('mousemove', function (e) { mouse.x = e.clientX; mouse.y = e.clientY; mouse.on = true; });
  document.addEventListener('mouseleave', function () { mouse.on = false; });
  var espera;
  window.addEventListener('resize', function () {
    clearTimeout(espera);
    espera = setTimeout(function () { armar(); if (quieto) { dibujar(0, 0); } }, 200);
  });
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) { corre = false; cancelAnimationFrame(pedido); } else { arrancar(); }
  });

  armar();
  arrancar();
})();
