// Se corre con Node (sin navegador) desde las pruebas de Python: arma un DOM mínimo, carga carga.js y simula el botón «Pegar».
// Prueba de «Pegar desde Excel» de static/rrhh/js/carga.js con un DOM de mentira. Uso: node carga_pegar.js <carga.js> <archivo con el texto pegado>
// Imprime en JSON las filas armadas y el aviso.
var fs = require('fs');
var codigo = fs.readFileSync(process.argv[2], 'utf8');
var pegado = fs.readFileSync(process.argv[3], 'utf8');

function elemento() {
  var el = {
    value: '', files: [], hidden: false, textContent: '', className: '', disabled: false, selectedOptions: [], children: [],
    classList: { add: function () {}, remove: function () {}, contains: function () { return false; } },
    addEventListener: function () {}, setAttribute: function () {}, removeAttribute: function () {}, appendChild: function () {},
    focus: function () {}, scrollIntoView: function () {}, getAttribute: function () { return null; }
  };
  return el;
}
function fila() {
  var cache = {};
  var tr = elemento();
  tr.querySelector = function (sel) { return cache[sel] || (cache[sel] = elemento()); };
  tr.querySelectorAll = function () { return []; };
  tr.cloneNode = function () { return fila(); };
  tr.nextElementSibling = null;
  return tr;
}
var opciones = {
  '.f-tipo': [{ value: '1', textContent: 'Llegada Tarde' }, { value: '2', textContent: 'Día Completo' }],
  '.f-motivo': [{ value: '7', textContent: 'Cita Médica' }, { value: '8', textContent: 'Otro Motivo' }]
};
var cuerpo = elemento();
cuerpo.appendChild = function (tr) { cuerpo.children.push(tr); cuerpo.lastElementChild = tr; cuerpo.firstElementChild = cuerpo.children[0]; };
cuerpo.querySelectorAll = function () { return []; };
Object.defineProperty(cuerpo, 'textContent', { set: function () { cuerpo.children = []; cuerpo.lastElementChild = null; cuerpo.firstElementChild = null; }, get: function () { return ''; } });
var molde = { content: { firstElementChild: fila(), querySelectorAll: function (sel) { return opciones[sel.split(' ')[0]] || []; } } };
var raiz = elemento();
raiz.querySelector = function () { return { value: 'tok' }; };
var porId = { carga: raiz, filas: cuerpo, 'molde-fila': molde, resumen: elemento(), 'b-guardar': elemento(), 'b-pegar': elemento(),
              pegado: elemento(), 'aviso-pegado': elemento(), 'b-agregar': elemento(), 'b-agregar5': elemento() };
var document = { getElementById: function (id) { return porId[id]; }, addEventListener: function () {} };
var window = { addEventListener: function () {} };
var capturado = null;
porId['b-pegar'].addEventListener = function (_e, f) { capturado = f; };
new Function('document', 'window', 'fetch', 'FormData', codigo)(document, window, function () {}, function () {});
// las filas de partida (5 vacías) se reemplazan al pegar
porId.pegado.value = pegado;
capturado();
var filas = cuerpo.children.map(function (tr) {
  var g = function (s) { return tr.querySelector(s).value; };
  return { persona: g('.f-persona'), tipo: g('.f-tipo'), motivo: g('.f-motivo'), desde: g('.f-desde'), hasta: g('.f-hasta'),
           comentario: g('.f-comentario') };
});
console.log(JSON.stringify({ filas: filas, aviso: porId['aviso-pegado'].textContent }));
