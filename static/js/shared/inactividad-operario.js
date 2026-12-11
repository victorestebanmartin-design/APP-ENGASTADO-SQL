/**
 * inactividad-operario.js -- Avisa al operario de un puesto que lleva rato sin tocar nada.
 *
 * Solo AVISA: no cierra la sesion ni cambia de pantalla. Cerrar el puesto a
 * mitad de una preparacion perdia la contabilizacion del trabajo en marcha.
 * Tras TIEMPO_INACTIVO sin actividad real (clic, tecla, raton, tactil) sale un
 * aviso que se queda hasta que alguien pulse el boton o una tecla.
 */
(function () {
  'use strict';

  var TIEMPO_INACTIVO = 5 * 60 * 1000;

  window.inactividadOperario = {
    iniciar: function (opciones) {
      var ultimaActividad = Date.now();
      var aviso = null;

      function ocultarAviso() {
        if (aviso) { aviso.remove(); aviso = null; }
      }

      function mostrarAviso() {
        aviso = document.createElement('div');
        aviso.setAttribute('role', 'alertdialog');
        aviso.style.cssText = 'position:fixed;inset:0;z-index:100000;display:flex;align-items:center;justify-content:center;' +
          'background:rgba(0,0,0,.65);padding:16px;';
        aviso.innerHTML =
          '<div style="background:#fff;color:#1f2937;border-radius:14px;max-width:420px;width:100%;padding:28px;text-align:center;' +
          'box-shadow:0 20px 50px rgba(0,0,0,.4);font-family:system-ui,sans-serif;">' +
          '<div style="font-size:42px;line-height:1;">⏳</div>' +
          '<h2 style="margin:10px 0 6px;font-size:20px;">¿Sigues ahí?</h2>' +
          '<p style="margin:0 0 18px;font-size:15px;color:#4b5563;">Llevas un rato sin tocar la pantalla. ' +
          'Tu trabajo sigue abierto y contando; pulsa si continúas.</p>' +
          '<button type="button" id="inact-seguir" style="background:#0891b2;color:#fff;border:none;border-radius:8px;' +
          'padding:12px 26px;font-size:16px;font-weight:700;cursor:pointer;">Seguir trabajando</button></div>';
        document.body.appendChild(aviso);
        aviso.querySelector('#inact-seguir').addEventListener('click', actividad);
        aviso.querySelector('#inact-seguir').focus();
      }

      // Con el aviso en pantalla un roce del ratón no basta: hay que pulsar el
      // botón o una tecla.
      function actividad(evento) {
        if (aviso && evento && evento.type === 'mousemove') return;
        ultimaActividad = Date.now();
        ocultarAviso();
      }

      ['mousemove', 'mousedown', 'keydown', 'touchstart', 'wheel', 'scroll'].forEach(function (nombre) {
        document.addEventListener(nombre, actividad, { passive: true, capture: true });
      });

      setInterval(function () {
        if (!aviso && Date.now() - ultimaActividad >= TIEMPO_INACTIVO) mostrarAviso();
      }, 5000);
    }
  };
})();
