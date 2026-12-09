// Admin → Accesos a PythonAnywhere (app/acceso_paw.py, app/routes/acceso_paw.py).
// La misma pantalla en PAW y en planta: en planta, el servidor pasa cada
// petición a PAW por el token de despliegue.
(function () {
  'use strict';
  var API = '/api/acceso-paw/admin';
  var duraciones = [];
  var porDefecto = '1s';

  function esc(valor) {
    return String(valor == null ? '' : valor).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function fecha(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso || '');
    return m ? m[3] + '/' + m[2] + '/' + m[1].slice(2) + ' ' + m[4] + ':' + m[5] : (iso || '—');
  }
  function opciones() {
    return duraciones.map(function (d) {
      return '<option value="' + esc(d.clave) + '"' + (d.clave === porDefecto ? ' selected' : '') + '>' + esc(d.texto) + '</option>';
    }).join('');
  }

  var temporizador = null;
  function aviso(texto, tipo) {
    var toast = document.getElementById('ap-toast');
    toast.textContent = texto;
    toast.className = 'mensaje ep-toast visible ' + (tipo || 'success');
    clearTimeout(temporizador);
    temporizador = setTimeout(function () { toast.classList.remove('visible'); }, tipo === 'error' ? 9000 : 4000);
  }

  async function accion(cuerpo) {
    var respuesta = await fetch(API, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                       body: JSON.stringify(cuerpo) });
    var datos = await respuesta.json().catch(function () { return {}; });
    if (!respuesta.ok || datos.success === false) throw new Error(datos.error || datos.message || ('Error ' + respuesta.status));
    return datos;
  }

  function pintarPendientes(lista) {
    var n = document.getElementById('ap-n');
    n.textContent = lista.length;
    n.hidden = !lista.length;
    if (!lista.length) return '<p class="ap-vacio">No hay solicitudes esperando.</p>';
    return '<table class="ap-tabla"><thead><tr><th>Quién</th><th>Para qué</th><th>Pedida</th><th></th></tr></thead><tbody>' +
      lista.map(function (s) {
        return '<tr data-id="' + esc(s.id) + '"><td>' + esc(s.nombre) + '</td><td>' + esc(s.motivo) + '</td><td>' + fecha(s.creada_at) + '</td>' +
          '<td><div class="ap-acciones"><select data-duracion aria-label="Duración del acceso">' + opciones() + '</select>' +
          '<button type="button" class="btn-primary" data-accion="aprobar">&#10003; Aprobar</button>' +
          '<button type="button" class="btn-danger" data-accion="rechazar">&#10007; Rechazar</button></div></td></tr>';
      }).join('') + '</tbody></table>';
  }

  function pintarAccesos(lista) {
    if (!lista.length) return '<p class="ap-vacio">Nadie tiene acceso ahora mismo.</p>';
    return '<table class="ap-tabla"><thead><tr><th>Quién</th><th>Cómo</th><th>Caduca</th><th>Última vez</th><th></th></tr></thead><tbody>' +
      lista.map(function (a) {
        return '<tr data-id="' + esc(a.id) + '"><td>' + esc(a.nombre) + '<small>dado por ' + esc(a.creado_por) + ' · ' + fecha(a.creado_at) + '</small></td>' +
          '<td>' + (a.origen === 'codigo' ? 'Código' : 'Solicitud') + '</td><td>' + fecha(a.caduca_at) + '</td><td>' + fecha(a.ultimo_uso) + '</td>' +
          '<td><div class="ap-acciones"><button type="button" class="btn-secondary" data-accion="revocar">Retirar</button></div></td></tr>';
      }).join('') + '</tbody></table>';
  }

  function pintarResueltas(lista) {
    if (!lista.length) return '<p class="ap-vacio">Ninguna todavía.</p>';
    return '<table class="ap-tabla"><thead><tr><th>Quién</th><th>Para qué</th><th>Respuesta</th></tr></thead><tbody>' +
      lista.map(function (s) {
        return '<tr><td>' + esc(s.nombre) + '<small>' + fecha(s.creada_at) + '</small></td><td>' + esc(s.motivo) + '</td>' +
          '<td>' + (s.estado === 'aprobada' ? 'Aprobada' : 'Rechazada') + '<small>' + esc(s.resuelta_por) + ' · ' + fecha(s.resuelta_at) + '</small></td></tr>';
      }).join('') + '</tbody></table>';
  }

  async function cargar() {
    var estado = document.getElementById('ap-status');
    try {
      var respuesta = await fetch(API, { cache: 'no-store' });
      var datos = await respuesta.json();
      if (!respuesta.ok || datos.success === false) throw new Error(datos.error || datos.message || 'No se pudo cargar.');
      duraciones = datos.duraciones || [];
      porDefecto = datos.duracion_por_defecto || porDefecto;
      document.querySelectorAll('[data-duraciones]').forEach(function (s) {
        if (!s.options.length) s.innerHTML = opciones();
      });
      document.getElementById('ap-pendientes').innerHTML = pintarPendientes(datos.pendientes || []);
      document.getElementById('ap-accesos').innerHTML = pintarAccesos(datos.accesos || []);
      document.getElementById('ap-resueltas').innerHTML = pintarResueltas(datos.resueltas || []);
      estado.classList.add('hidden');
    } catch (error) {
      estado.textContent = error.message;
      estado.classList.remove('hidden');
    }
  }

  document.querySelector('.admin-content').addEventListener('click', async function (evento) {
    var boton = evento.target.closest('[data-accion]');
    if (!boton) return;
    var fila = boton.closest('tr[data-id]');
    var tipo = boton.dataset.accion;
    if (tipo === 'revocar' && !window.confirm('¿Retirar este acceso? Dejará de poder entrar ahora mismo.')) return;
    var cuerpo = { tipo: tipo, id: fila.dataset.id };
    var selector = fila.querySelector('[data-duracion]');
    if (tipo === 'aprobar' && selector) cuerpo.duracion = selector.value;
    boton.disabled = true;
    try {
      var datos = await accion(cuerpo);
      aviso(tipo === 'aprobar' ? 'Aprobada: entra hasta el ' + fecha(datos.caduca_at) + '.'
        : tipo === 'rechazar' ? 'Solicitud rechazada.' : 'Acceso retirado.');
    } catch (error) {
      aviso(error.message, 'error');
    }
    await cargar();
  });

  document.getElementById('ap-form-codigo').addEventListener('submit', async function (evento) {
    evento.preventDefault();
    var boton = evento.target.querySelector('button');
    boton.disabled = true;
    try {
      var datos = await accion({ tipo: 'codigo', nombre: document.getElementById('ap-codigo-nombre').value,
                                 duracion: document.getElementById('ap-codigo-duracion').value });
      document.getElementById('ap-codigo-texto').textContent = datos.codigo;
      document.getElementById('ap-codigo-caduca').textContent = 'Vale hasta el ' + fecha(datos.caduca_at) +
        '. Se escribe en la pantalla de acceso de PythonAnywhere.';
      document.getElementById('ap-codigo-nuevo').hidden = false;
      document.getElementById('ap-codigo-nombre').value = '';
      await cargar();
    } catch (error) {
      aviso(error.message, 'error');
    }
    boton.disabled = false;
  });

  cargar();
  setInterval(function () { if (document.visibilityState === 'visible') cargar(); }, 60000);
})();
